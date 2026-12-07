"""
Build 2D footprints for every space (and door portal) that enters the navigation graph.

Method (spaces / furniture):
1. Prefer ifcopenshell.geom mesh → keep nearly-horizontal faces (floor/ceiling) →
   project to XY → boundary-edge stitch → exterior + holes (ifc_mesh_xy_outline).
   Full 3D meshes are not used for a single boundary stitch: floor+ceiling would
   double-count every plan edge. Spaces keep the largest ring (room slab) and
   treat inner rings as holes. Furniture stitches each horizontal Z-slab on its
   own and keeps *every* occupancy ring (desk + privacy-screen caps + chair
   seats) so a cubicle stays a concave true shape instead of one convex hull
   that fills the chair well.
2. Spaces / walls / stairs fallback: convex hull of mesh XY (ifc_mesh_xy_hull).
   Furniture does *not* take that fallback — hull is not the true occupancy.
3. Fallback: local placement origin ± OverallWidth/Depth (ifc_placement_bbox).
   Furniture requires both dimensions (no invented 1×1 m box).
4. If neither works → incomplete=True, empty polygon (spaces/walls); furniture
   returns None instead.
5. Furniture that does not intersect a person-height band above its storey
   floor (see `_WALK_BAND_*`) is dropped — ceiling fixtures must not appear
   on the plan or block routing.

Stairs stay on convex hull / bbox for plan overlay (v1), and also carry a
bottom→top `walk_path` (WalkingLine when authored, else tread-slice mesh
centreline) so the 3D route tube can follow half-turns and spirals visually.
When the flights are aggregated under a proxy instead of the IfcStair
(landing and kerb only), that proxy's centreline is copied onto the nearby
IfcStair so the tube still follows the treads.
Door portals use mesh plan hull (thin rectangle + facing normal) when possible,
else ObjectPlacement axes / OverallWidth×OverallDepth, else a point only.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Callable, Iterable, TypeVar
import logging
import math
import os

import ifcopenshell
import ifcopenshell.geom
import ifcopenshell.util.element
import ifcopenshell.util.placement
import ifcopenshell.util.unit
import numpy as np

from app.schemas.footprints import (
    DoorPortal,
    FootprintsDocument,
    FurnitureFootprint,
    OpeningPortal,
    Point2D,
    Point3D,
    SpaceFootprint,
    StairFootprint,
    StoreyFootprintMeta,
    WallFootprint,
)
from app.services.graph import _gid, _name, _storey_gid
from app.services.ifc_units import length_to_metres, storey_elevation_metres
from app.services.stair_walkline import StairHints, derive_walkline

logger = logging.getLogger(__name__)

# Quantize XY when matching mesh edges (metres).
_XY_NDIGITS = 4
# Douglas–Peucker simplify epsilon (metres) for noisy outlines.
_SIMPLIFY_EPS_M = 0.05
# Drop furniture occupancy smaller than this (m^2) — wall-mounted clocks, picture
# frames, and other near-zero-footprint items that would clutter the local
# pathfinding obstacle set without ever actually blocking a walkable route.
_MIN_FURNITURE_AREA_M2 = 0.05
# Railings are thin in plan; allow a lower area so a 3 m × 40 mm guardrail
# still becomes a nav obstacle.
_MIN_RAILING_AREA_M2 = 0.01
# Person-height band above the storey's finished-floor elevation. Only
# furniture whose mesh (or placement prism) intersects this band is kept as
# a plan/nav obstacle — ceiling lights, sprinklers, and other overhead
# IfcFurnishingElement junk are dropped even when IFC containment / nearest-
# storey Z tagged them onto the wrong floor (3D still looks right because it
# clips by real mesh height; the plan only had the label).
_WALK_BAND_MIN_M = 0.15
_WALK_BAND_MAX_M = 2.10
# No tessellated mesh: treat ObjectPlacement Z as the base of a short prism
# so floor-rooted desks with only a placement bbox still clear the band.
_PLACEMENT_ASSUMED_HEIGHT_M = 1.0


def _unique_xy(points: Iterable[tuple[float, float]], tol: float = 1e-6) -> list[tuple[float, float]]:
    """
    Drop near-duplicate points (shared vertices between adjacent mesh
    triangles, or floating-point noise from a coordinate transform), keeping
    the first occurrence of each and preserving order.

    This used to check every new point against every point already kept —
    quadratic in the number of *unique* points, not just points seen, since
    the "already kept" list itself grows. Real mesh vertex counts are
    usually small enough not to notice, but one dense element in a real
    "existing conditions" survey-style IFC export (independently modeled
    geometry per instance, not simple repeated typed furniture — see
    _build_mesh_index's docstring on that distinction) was enough to hang
    an ingest request for many minutes: confirmed live via a py-spy stack
    dump landing in this exact function while processing one
    IfcFurnishingElement, not assumed from reading the code.

    Fixed by snapping each point to a `tol`-sized grid cell and using that
    as a dict key for O(1) average-case lookup — a hash-based dedup instead
    of an all-pairs scan. tol defaults to 1e-6 (a micrometre at this app's
    metre scale), far tighter than any real distinction between two mesh
    vertices, so grid-snapping cannot merge two points a caller would
    actually consider distinct. The one behavioral difference from the old
    all-pairs version is a purely theoretical one: a *chain* of points each
    within tol of the next, spanning further than tol end-to-end, no longer
    transitively merges into one point. That chain-merging was never the
    intent here (this dedupes near-identical vertices, not a clustering
    algorithm) and duplicate mesh vertices in practice sit at identical or
    bit-noise-identical positions, not spread along such a chain.
    """
    seen: dict[tuple[float, float], tuple[float, float]] = {}
    inv_tol = 1.0 / tol
    for x, y in points:
        key = (round(x * inv_tol), round(y * inv_tol))
        if key not in seen:
            seen[key] = (x, y)
    return list(seen.values())


def _qxy(x: float, y: float) -> tuple[float, float]:
    return (round(x, _XY_NDIGITS), round(y, _XY_NDIGITS))


def _cross(o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _signed_area(ring: list[tuple[float, float]]) -> float:
    if len(ring) < 3:
        return 0.0
    acc = 0.0
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        acc += x1 * y2 - x2 * y1
    return acc * 0.5


def _point_in_ring(x: float, y: float, ring: list[tuple[float, float]]) -> bool:
    if len(ring) < 3:
        return False
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi + 1e-15) + xi:
            inside = not inside
        j = i
    return inside


def _convex_hull(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    pts = _unique_xy(points)
    if len(pts) <= 1:
        return pts
    pts = sorted(pts)
    if len(pts) == 2:
        return pts

    lower: list[tuple[float, float]] = []
    for p in pts:
        while len(lower) >= 2 and _cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)

    upper: list[tuple[float, float]] = []
    for p in reversed(pts):
        while len(upper) >= 2 and _cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)

    return lower[:-1] + upper[:-1]


def _rdp(points: list[tuple[float, float]], epsilon: float) -> list[tuple[float, float]]:
    """Ramer–Douglas–Peucker polyline simplification (open or closed ring without repeating first)."""
    if len(points) < 3:
        return points

    def _perp_dist(p, a, b) -> float:
        ax, ay = a
        bx, by = b
        px, py = p
        dx, dy = bx - ax, by - ay
        len2 = dx * dx + dy * dy
        if len2 < 1e-18:
            return ((px - ax) ** 2 + (py - ay) ** 2) ** 0.5
        t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / len2))
        qx, qy = ax + t * dx, ay + t * dy
        return ((px - qx) ** 2 + (py - qy) ** 2) ** 0.5

    def _rec(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
        if len(pts) < 3:
            return pts
        a, b = pts[0], pts[-1]
        idx = 1
        best = -1.0
        for i in range(1, len(pts) - 1):
            d = _perp_dist(pts[i], a, b)
            if d > best:
                best = d
                idx = i
        if best > epsilon:
            left = _rec(pts[: idx + 1])
            right = _rec(pts[idx:])
            return left[:-1] + right
        return [a, b]

    return _rec(points)


def _simplify_ring(ring: list[tuple[float, float]], eps: float = _SIMPLIFY_EPS_M) -> list[tuple[float, float]]:
    if len(ring) < 4:
        return ring
    # Treat as closed: drop duplicate closing vertex if present, RDP, ensure ≥3.
    pts = list(ring)
    if pts[0] == pts[-1]:
        pts = pts[:-1]
    simplified = _rdp(pts + [pts[0]], eps)
    if simplified and simplified[0] == simplified[-1]:
        simplified = simplified[:-1]
    return simplified if len(simplified) >= 3 else ring


_MeshData = tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]


def _build_mesh_index(ifc, elements: Iterable) -> dict[str, _MeshData]:
    """
    Compute world-space verts+faces for every element footprint extraction
    will need, keyed by GlobalId, tessellating each *distinct shape* only
    once no matter how many instances of it exist in the model.

    This replaces calling ifcopenshell.geom.create_shape() once per
    *element*, in a plain Python loop, for every wall/door/space/opening/
    stair/furniture item. That was the actual cause of "importing a bigger
    building hangs the tab": it's single-threaded, and — this is the part
    that matters, confirmed by profiling rather than assumed — OpenCascade's
    BRep-to-triangle-mesh tessellation is genuinely re-run from scratch for
    every single element, even when two elements share the exact same
    IfcRepresentation. A real building places the same chair/desk/cabinet
    hundreds of times via one shared, typed/mapped representation (verified
    against a real uploaded model: 14 desks, all sharing one
    IfcRepresentationMap), and furniture is exactly the element type that
    does this most, so furniture-heavy floors paid full tessellation cost
    per instance for geometry that was byte-identical every time.

    ifcopenshell does NOT dedupe this for you — per-instance
    create_shape()/iterator() calls cost the same whether or not another
    instance already tessellated the identical representation a moment ago
    (confirmed: back-to-back create_shape() calls on two elements sharing one
    representation both took ~70ms; the iterator's per-item cost stayed flat
    from 14 to 2114 instances). So the caching has to happen here:

    1. Group elements by `element.Representation`'s STEP id — elements
       sharing that id have byte-identical shape geometry, differing only in
       where their own ObjectPlacement puts them in the world.
    2. Tessellate exactly one representative per unique representation, in
       LOCAL (object-space) coordinates, via a single multithreaded
       ifcopenshell.geom.iterator() pass (a big building can still have
       hundreds of *distinct* shapes even after this dedup, so this step
       alone is still worth parallelizing).
    3. For every actual element instance, resolve its own world transform
       via ifcopenshell.util.placement.get_local_placement() and apply it to
       the cached local mesh with numpy — a 4x4 matmul over a few hundred
       verts, vs. re-running OpenCascade.

    ifcopenshell.util.placement's matrix translation comes back in the
    file's raw length unit (millimetres on the model this was profiled
    against), while ifcopenshell.geom's vertices are already in metres —
    the translation column has to be scaled by the file's unit_scale before
    it's applied, or every transformed vertex ends up off by the unit ratio
    (caught by spot-checking transformed verts against a direct
    world-coords create_shape() call — silently wrong by ~1000x before this
    scaling was added, not an exception, so it would not have failed loudly).

    On a synthetic stress model (2,114 furniture instances built from 14
    real shared-geometry desks pulled from an actual uploaded building,
    replicated 150x each) this cut the full build_footprints() call from
    339.5s to 15.75s — a ~21x wall-clock speedup — because the 14 real
    shapes get tessellated once each instead of 2,114 times. Verified
    byte-identical output against the pre-fix implementation on both that
    stress model and a real uploaded model for every wall/stair/space/
    furniture footprint; door/opening centroids differ at the ~1e-15
    (floating-point noise) level, which for two doors in the real model was
    enough to flip a pre-existing near-degenerate tie in _convex_hull's edge
    selection and shift that door's reported centre by a few cm — a latent
    sensitivity in the hull tie-break for near-collinear points, not
    something this change created (the underlying point cloud was confirmed
    identical to 1e-15 before hull processing). Where an IFC exporter
    genuinely doesn't share representations across instances, this degrades
    gracefully to one tessellation per element (no worse than before, just
    no better) rather than failing.

    `elements` scopes the whole pass to exactly what footprint extraction
    touches (walls, doors, spaces, openings, stairs + their aggregated
    parts, furniture) rather than every product in the file — a detailed
    architectural/MEP export can carry many times that many ducts, pipes,
    and structural members this module never looks at.
    """
    all_elements = [el for el in elements if el is not None]
    index: dict[str, _MeshData] = {}
    if not all_elements:
        return index

    representative_by_rep_id: dict[int, object] = {}
    elements_by_rep_id: dict[int, list] = defaultdict(list)
    for el in all_elements:
        rep = getattr(el, "Representation", None)
        if rep is None:
            continue
        rep_id = rep.id()
        representative_by_rep_id.setdefault(rep_id, el)
        elements_by_rep_id[rep_id].append(el)

    if not representative_by_rep_id:
        return index

    rep_id_by_guid = {el.GlobalId: rep_id for rep_id, el in representative_by_rep_id.items()}

    local_settings = ifcopenshell.geom.settings()
    local_settings.set(local_settings.USE_WORLD_COORDS, False)
    thread_count = max(1, os.cpu_count() or 1)
    representatives = list(representative_by_rep_id.values())
    iterator = ifcopenshell.geom.iterator(local_settings, ifc, thread_count, include=representatives)

    local_mesh_by_rep_id: dict[int, tuple[np.ndarray, list[tuple[int, int, int]]]] = {}
    if iterator.initialize():
        while True:
            elem = iterator.get()
            try:
                raw_verts = elem.geometry.verts
                local_verts = np.array(raw_verts, dtype=float).reshape(-1, 3)
                raw_faces = elem.geometry.faces
                faces = [
                    (int(raw_faces[i]), int(raw_faces[i + 1]), int(raw_faces[i + 2]))
                    for i in range(0, len(raw_faces), 3)
                ]
                local_mesh_by_rep_id[rep_id_by_guid[elem.guid]] = (local_verts, faces)
            except Exception:  # noqa: BLE001
                logger.debug("no mesh geometry for representative element %s", getattr(elem, "guid", "?"), exc_info=True)
            if not iterator.next():
                break

    if iterator.had_error_processing_elements():
        # Not fatal — every caller already falls back to a placement bbox (or
        # is dropped/marked incomplete) when an element has no mesh here,
        # same as a single create_shape() failure did before. This is purely
        # visibility: previously each failure vanished into a per-element
        # logger.debug call that nobody enables in production.
        affected = sum(len(elements_by_rep_id[rep_id]) for rep_id in representative_by_rep_id)
        logger.warning(
            "ifcopenshell geometry iterator hit errors tessellating some of %d distinct shape(s), "
            "affecting up to %d element instance(s); affected elements fall back to a placement "
            "bounding box, or are dropped entirely if that fails too: %s",
            len(representatives),
            affected,
            iterator.getLog(),
        )

    unit_scale = ifcopenshell.util.unit.calculate_unit_scale(ifc)
    for rep_id, (local_verts, faces) in local_mesh_by_rep_id.items():
        homogeneous = np.hstack([local_verts, np.ones((local_verts.shape[0], 1))])
        for el in elements_by_rep_id[rep_id]:
            placement = getattr(el, "ObjectPlacement", None)
            if placement is None:
                continue
            try:
                matrix = ifcopenshell.util.placement.get_local_placement(placement).copy()
                matrix[:3, 3] *= unit_scale
                world_verts = (matrix @ homogeneous.T).T[:, :3]
            except Exception:  # noqa: BLE001
                logger.debug("could not place element %s", _gid(el), exc_info=True)
                continue
            index[_gid(el)] = ([tuple(v) for v in world_verts.tolist()], faces)

    return index


def _mesh_verts_faces(index: dict[str, _MeshData], element) -> _MeshData:
    """World-coord verts + triangle indices from the shared mesh index, or ([], [])."""
    return index.get(_gid(element), ([], []))


def _mesh_xy_points(index: dict[str, _MeshData], element) -> list[tuple[float, float]]:
    """Return XY vertices from element mesh in world coords, or []."""
    verts, _ = _mesh_verts_faces(index, element)
    return _unique_xy((v[0], v[1]) for v in verts)


def _tri_normal(
    verts: list[tuple[float, float, float]],
    face: tuple[int, int, int],
) -> tuple[float, float, float]:
    ax, ay, az = verts[face[0]]
    bx, by, bz = verts[face[1]]
    cx, cy, cz = verts[face[2]]
    ux, uy, uz = bx - ax, by - ay, bz - az
    vx, vy, vz = cx - ax, cy - ay, cz - az
    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx
    return nx, ny, nz


def _horizontal_face_bands(
    verts: list[tuple[float, float, float]],
    faces: list[tuple[int, int, int]],
    *,
    min_nz_ratio: float = 0.85,
) -> tuple[list[tuple[int, int, int]], list[tuple[int, int, int]], float, float]:
    """Nearly-horizontal faces split by normal sign (floor vs ceiling).

    Stitching both bands in one edge-count pass cancels every plan edge of a
    closed extrusion. Callers that want a *single* outline pick the larger
    band; furniture occupancy stitches each band on its own and keeps every
    ring so sibling caps (desk + screens) are not discarded.
    """
    bands: dict[str, list[tuple[int, int, int]]] = {"up": [], "down": []}
    areas: dict[str, float] = {"up": 0.0, "down": 0.0}
    for face in faces:
        nx, ny, nz = _tri_normal(verts, face)
        mag = (nx * nx + ny * ny + nz * nz) ** 0.5
        if mag < 1e-12:
            continue
        if abs(nz) / mag < min_nz_ratio:
            continue
        i, j, k = face
        ax, ay = verts[i][0], verts[i][1]
        bx, by = verts[j][0], verts[j][1]
        cx, cy = verts[k][0], verts[k][1]
        area = abs((bx - ax) * (cy - ay) - (cx - ax) * (by - ay)) * 0.5
        key = "up" if nz > 0 else "down"
        bands[key].append(face)
        areas[key] += area
    return bands["up"], bands["down"], areas["up"], areas["down"]


def _horizontal_faces(
    verts: list[tuple[float, float, float]],
    faces: list[tuple[int, int, int]],
    *,
    min_nz_ratio: float = 0.85,
) -> list[tuple[int, int, int]]:
    """
    Faces whose normal is mostly vertical (floor/ceiling slabs in plan).

    Closed extrusions double-count every XY edge if all faces are used; restricting
    to horizontal faces yields the true plan outline (including concavities).
    Prefers the Z-band with larger total |projected area| (usually floor or ceiling).
    """
    up, down, area_up, area_down = _horizontal_face_bands(
        verts, faces, min_nz_ratio=min_nz_ratio
    )
    if area_up <= 0 and area_down <= 0:
        return []
    return up if area_up >= area_down else down


def _horizontal_z_slabs(
    verts: list[tuple[float, float, float]],
    faces: list[tuple[int, int, int]],
    *,
    min_nz_ratio: float = 0.85,
    z_ndigits: int = 1,
) -> list[list[tuple[int, int, int]]]:
    """Horizontal faces grouped by mean Z (``z_ndigits`` decimal buckets).

    Default ``z_ndigits=1`` is decimetre buckets. Furniture occupancy uses
    centimetre buckets (``z_ndigits=2``): a ~2 cm desk top and underside
    often round into the same decimetre, and a single edge-count pass then
    cancels every plan edge.

    Up vs down alone is also the wrong split: exporters often wind both the
    top and bottom of a box with the same normal sign. Separate Z slabs keep
    the desk top, the desk underside, and a privacy-screen cap as their own
    rings; duplicates are dropped later.
    """
    slabs: dict[float, list[tuple[int, int, int]]] = defaultdict(list)
    for face in faces:
        nx, ny, nz = _tri_normal(verts, face)
        mag = (nx * nx + ny * ny + nz * nz) ** 0.5
        if mag < 1e-12:
            continue
        if abs(nz) / mag < min_nz_ratio:
            continue
        i, j, k = face
        z = (verts[i][2] + verts[j][2] + verts[k][2]) / 3.0
        slabs[round(z, z_ndigits)].append(face)
    return [band for band in slabs.values() if band]


def _boundary_edges_xy(
    verts: list[tuple[float, float, float]],
    faces: list[tuple[int, int, int]],
) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """Edges that appear once among projected triangles (plan silhouette boundary)."""
    counts: dict[frozenset[tuple[float, float]], int] = defaultdict(int)
    canon: dict[frozenset[tuple[float, float]], tuple[tuple[float, float], tuple[float, float]]] = {}
    for i, j, k in faces:
        tri = (_qxy(verts[i][0], verts[i][1]), _qxy(verts[j][0], verts[j][1]), _qxy(verts[k][0], verts[k][1]))
        # Degenerate in XY
        if len({tri[0], tri[1], tri[2]}) < 3:
            continue
        for a, b in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])):
            if a == b:
                continue
            key = frozenset((a, b))
            counts[key] += 1
            canon[key] = (a, b)
    return [canon[k] for k, c in counts.items() if c == 1]


def _stitch_rings(
    edges: list[tuple[tuple[float, float], tuple[float, float]]],
) -> list[list[tuple[float, float]]]:
    adj: dict[tuple[float, float], list[tuple[float, float]]] = defaultdict(list)
    unused: set[frozenset[tuple[float, float]]] = set()
    for a, b in edges:
        if a == b:
            continue
        adj[a].append(b)
        adj[b].append(a)
        unused.add(frozenset((a, b)))

    rings: list[list[tuple[float, float]]] = []
    while unused:
        edge = next(iter(unused))
        pts = list(edge)
        start, cur = pts[0], pts[1]
        unused.discard(edge)
        ring = [start]
        prev = start
        guard = 0
        closed = False
        while guard < 200_000:
            guard += 1
            ring.append(cur)
            if cur == start and len(ring) > 2:
                ring.pop()
                closed = True
                break
            nxt = None
            for n in adj[cur]:
                if n == prev:
                    continue
                e = frozenset((cur, n))
                if e in unused:
                    nxt = n
                    break
            if nxt is None:
                # Close if start is a remaining neighbor.
                e_close = frozenset((cur, start))
                if start != prev and (e_close in unused or start in adj[cur]):
                    unused.discard(e_close)
                    cur = start
                    continue
                break
            unused.discard(frozenset((cur, nxt)))
            prev, cur = cur, nxt
        if closed and len(ring) >= 3:
            rings.append(ring)
    return rings


def _classify_exterior_and_holes(
    rings: list[list[tuple[float, float]]],
) -> tuple[list[tuple[float, float]], list[list[tuple[float, float]]]] | None:
    scored: list[tuple[float, list[tuple[float, float]]]] = []
    for ring in rings:
        area = abs(_signed_area(ring))
        if area < 1e-8 or len(ring) < 3:
            continue
        scored.append((area, ring))
    if not scored:
        return None
    scored.sort(key=lambda t: t[0], reverse=True)
    exterior = scored[0][1]
    holes: list[list[tuple[float, float]]] = []
    for area, ring in scored[1:]:
        # Representative point: average of vertices (OK for nearly convex holes).
        cx = sum(p[0] for p in ring) / len(ring)
        cy = sum(p[1] for p in ring) / len(ring)
        if _point_in_ring(cx, cy, exterior):
            holes.append(ring)
        # else: nested exterior fragment / noise — skip for POC
    return exterior, holes


def outline_from_mesh_xy(
    verts: list[tuple[float, float, float]],
    faces: list[tuple[int, int, int]],
) -> tuple[list[tuple[float, float]], list[list[tuple[float, float]]]] | None:
    """
    Build exterior + holes from a triangulated mesh projected to XY.
    Uses nearly-horizontal faces first so closed extrusions keep concave plan shapes.
    Exported for unit tests with synthetic meshes.
    """
    if len(verts) < 3 or not faces:
        return None
    use_faces = _horizontal_faces(verts, faces) or faces
    edges = _boundary_edges_xy(verts, use_faces)
    if len(edges) < 3:
        return None
    rings = _stitch_rings(edges)
    classified = _classify_exterior_and_holes(rings)
    if classified is None:
        return None
    exterior, holes = classified
    exterior = _simplify_ring(exterior)
    holes = [_simplify_ring(h) for h in holes if len(h) >= 3]
    if len(exterior) < 3:
        return None
    return exterior, holes


def _classify_occupancy_rings(
    rings: list[list[tuple[float, float]]],
    min_area: float,
    simplify_eps: float = _SIMPLIFY_EPS_M,
) -> list[tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]]:
    """Turn stitched XY rings into solid exteriors + holes, keeping siblings.

    `_classify_exterior_and_holes` keeps only the largest ring (correct for a
    room slab). A cubicle mesh is many sibling caps — desk, screens, seat —
    and discarding those is what made the convex hull look like the "true"
    obstacle. A ring whose centroid sits in a much larger solid is a hole;
    a near-duplicate (floor and ceiling of the same slab) is dropped.
    """
    scored: list[tuple[float, list[tuple[float, float]]]] = []
    for ring in rings:
        simplified = _simplify_ring(ring, eps=simplify_eps)
        area = abs(_signed_area(simplified))
        if area < min_area or len(simplified) < 3:
            continue
        scored.append((area, simplified))
    scored.sort(key=lambda t: t[0], reverse=True)

    solids: list[tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]] = []
    for area, ring in scored:
        cx = sum(p[0] for p in ring) / len(ring)
        cy = sum(p[1] for p in ring) / len(ring)
        placed = False
        for ext, holes in solids:
            if not _point_in_ring(cx, cy, ext):
                continue
            ext_a = abs(_signed_area(ext))
            if area >= ext_a * 0.9:
                placed = True
                break
            holes.append(ring)
            placed = True
            break
        if not placed:
            solids.append((ring, []))
    return solids


def _dedupe_occupancy_solids(
    solids: list[tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]],
) -> list[tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]]:
    """Drop floor+ceiling duplicates of the same slab. Do not punch a desk
    out of a privacy-screen loop just because their XY overlaps — those
    rings come from different Z and are both solids.
    """
    scored = sorted(solids, key=lambda s: abs(_signed_area(s[0])), reverse=True)
    kept: list[tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]] = []
    for ext, holes in scored:
        if len(ext) < 3:
            continue
        cx = sum(p[0] for p in ext) / len(ext)
        cy = sum(p[1] for p in ext) / len(ext)
        area = abs(_signed_area(ext))
        duplicate = False
        for kext, _kholes in kept:
            if not _point_in_ring(cx, cy, kext):
                continue
            if area >= abs(_signed_area(kext)) * 0.9:
                duplicate = True
                break
        if not duplicate:
            kept.append((ext, holes))
    return kept


def _unit_scale(ifc) -> float:
    """Project length unit as a multiplier into metres. Millimetre files are 0.001."""
    return float(ifcopenshell.util.unit.calculate_unit_scale(ifc) or 1.0)


def _file_length_m(value, unit_scale: float, default_m: float) -> float:
    """Convert an IFC length attribute into metres.

    Missing or non-positive values keep `default_m`, which is already metres
    (the 1×1 m stand-in box, a 0.9 m door). Authored OverallWidth/Depth are
    in file units and must be scaled, or a millimetre file draws a 900 m door.
    """
    if not value:
        return default_m
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default_m
    if number <= 0:
        return default_m
    return number * unit_scale


def _placement_xy(element, unit_scale: float = 1.0) -> tuple[float, float] | None:
    """Placement origin in metres.

    `get_local_placement` returns file units. The mesh path scales that
    translation before applying it; this fallback has to do the same, or a
    millimetre site coordinate (~26e6) is drawn as metres and the plan
    camera frames the wrong box.
    """
    if getattr(element, "ObjectPlacement", None) is None:
        return None
    try:
        matrix = ifcopenshell.util.placement.get_local_placement(element.ObjectPlacement)
        return float(matrix[0][3]) * unit_scale, float(matrix[1][3]) * unit_scale
    except Exception:  # noqa: BLE001
        logger.debug("no placement xy for %s", getattr(element, "GlobalId", "?"), exc_info=True)
        return None


def _placement_axes_xy(
    element,
    unit_scale: float = 1.0,
) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float]] | None:
    """
    World origin + unit local-X / local-Y projected to XY.
    For IfcDoor, local X is typically along the opening width and local Y
    through the wall (facing) — we still verify thinness when Overall* exists.
    """
    if getattr(element, "ObjectPlacement", None) is None:
        return None
    try:
        matrix = ifcopenshell.util.placement.get_local_placement(element.ObjectPlacement)
    except Exception:  # noqa: BLE001
        logger.debug("no placement axes for %s", getattr(element, "GlobalId", "?"), exc_info=True)
        return None
    ox, oy = float(matrix[0][3]) * unit_scale, float(matrix[1][3]) * unit_scale
    lx = (float(matrix[0][0]), float(matrix[1][0]))
    ly = (float(matrix[0][1]), float(matrix[1][1]))
    llx = math.hypot(lx[0], lx[1])
    lly = math.hypot(ly[0], ly[1])
    if llx < 1e-9 or lly < 1e-9:
        return None
    return (
        (ox, oy),
        (lx[0] / llx, lx[1] / llx),
        (ly[0] / lly, ly[1] / lly),
    )


def _rect_from_centre(
    cx: float,
    cy: float,
    along: tuple[float, float],
    through: tuple[float, float],
    half_along: float,
    half_through: float,
) -> list[Point2D]:
    ax, ay = along
    tx, ty = through
    corners = [
        (cx - ax * half_along - tx * half_through, cy - ay * half_along - ty * half_through),
        (cx + ax * half_along - tx * half_through, cy + ay * half_along - ty * half_through),
        (cx + ax * half_along + tx * half_through, cy + ay * half_along + ty * half_through),
        (cx - ax * half_along + tx * half_through, cy - ay * half_along + ty * half_through),
    ]
    return [Point2D(x=x, y=y) for x, y in corners]


def _orientation_from_hull(
    xy: list[tuple[float, float]],
) -> tuple[Point2D, list[Point2D], Point2D, list[Point2D]] | None:
    """
    From a plan point cloud: centroid, thin rectangle, unit through-wall normal,
    and leaf segment (long axis endpoints).
    """
    hull = _convex_hull(_unique_xy(xy))
    if len(hull) < 2:
        return None
    cx = sum(p[0] for p in hull) / len(hull)
    cy = sum(p[1] for p in hull) / len(hull)
    if len(hull) == 2:
        (x0, y0), (x1, y1) = hull[0], hull[1]
        along_len = math.hypot(x1 - x0, y1 - y0)
        if along_len < 1e-9:
            return None
        ax, ay = (x1 - x0) / along_len, (y1 - y0) / along_len
        nx, ny = -ay, ax
        half_along = along_len * 0.5
        half_through = 0.05
        poly = _rect_from_centre(cx, cy, (ax, ay), (nx, ny), half_along, half_through)
        return (
            Point2D(x=cx, y=cy),
            poly,
            Point2D(x=nx, y=ny),
            [Point2D(x=cx - ax * half_along, y=cy - ay * half_along),
             Point2D(x=cx + ax * half_along, y=cy + ay * half_along)],
        )

    # Rotating calipers on hull edges: thinnest direction = through-wall normal.
    best_thick = float("inf")
    best: tuple[float, float, float, float, float, float] | None = None
    n = len(hull)
    for i in range(n):
        x0, y0 = hull[i]
        x1, y1 = hull[(i + 1) % n]
        ex, ey = x1 - x0, y1 - y0
        el = math.hypot(ex, ey)
        if el < 1e-9:
            continue
        ax, ay = ex / el, ey / el
        nx, ny = -ay, ax
        projs_a = [p[0] * ax + p[1] * ay for p in hull]
        projs_n = [p[0] * nx + p[1] * ny for p in hull]
        thick = max(projs_n) - min(projs_n)
        along_span = max(projs_a) - min(projs_a)
        if thick < best_thick - 1e-9 or (
            abs(thick - best_thick) <= 1e-9 and along_span > (best[4] if best else 0)
        ):
            best_thick = thick
            best = (ax, ay, nx, ny, along_span, thick)
    if best is None:
        return None
    ax, ay, nx, ny, along_span, thick = best
    # Ensure "through" is the thinner axis.
    if along_span < thick:
        ax, ay, nx, ny = nx, ny, ax, ay
        along_span, thick = thick, along_span
    half_along = max(along_span * 0.5, 0.15)
    half_through = max(thick * 0.5, 0.04)
    poly = _rect_from_centre(cx, cy, (ax, ay), (nx, ny), half_along, half_through)
    segment = [
        Point2D(x=cx - ax * half_along, y=cy - ay * half_along),
        Point2D(x=cx + ax * half_along, y=cy + ay * half_along),
    ]
    return Point2D(x=cx, y=cy), poly, Point2D(x=nx, y=ny), segment


def _orientation_from_placement(
    door, unit_scale: float = 1.0
) -> tuple[Point2D, list[Point2D], Point2D, list[Point2D]] | None:
    axes = _placement_axes_xy(door, unit_scale)
    if axes is None:
        return None
    (ox, oy), lx, ly = axes
    width = getattr(door, "OverallWidth", None)
    depth = getattr(door, "OverallDepth", None)
    w = _file_length_m(width, unit_scale, 0.9)
    d = _file_length_m(depth, unit_scale, 0.12)
    # Thinner Overall* axis is through-wall; prefer local Y when equal-ish.
    if d <= w:
        along, through = lx, ly
        half_along, half_through = w * 0.5, max(d * 0.5, 0.04)
    else:
        along, through = ly, lx
        half_along, half_through = d * 0.5, max(w * 0.5, 0.04)
    poly = _rect_from_centre(ox, oy, along, through, half_along, half_through)
    segment = [
        Point2D(x=ox - along[0] * half_along, y=oy - along[1] * half_along),
        Point2D(x=ox + along[0] * half_along, y=oy + along[1] * half_along),
    ]
    return Point2D(x=ox, y=oy), poly, Point2D(x=through[0], y=through[1]), segment


def _door_operation_type(door) -> str | None:
    """
    Raw IfcDoorTypeOperationEnum / IfcDoorStyleOperationEnum value (swing vs
    sliding vs folding vs ...), when the source IFC actually sets it.

    IFC2X3 carries this directly on IfcDoor; IFC4 moved it onto the door's
    IfcDoorType (accessed via the RelatingType relationship) but many IFC4
    exporters still also populate the deprecated attribute on IfcDoor itself
    — so we check both, direct attribute first.
    """
    # ifcopenshell raises (rather than AttributeError) for a schema-valid
    # attribute the entity's own IFC-file instance was written without slots
    # for (e.g. an older/sparse IFC2X3 write) — getattr's default can't catch
    # that, so guard each read explicitly.
    try:
        value = getattr(door, "OperationType", None)
    except Exception:  # noqa: BLE001
        value = None
    if value is None:
        try:
            door_type = ifcopenshell.util.element.get_type(door)
            value = getattr(door_type, "OperationType", None) if door_type is not None else None
        except Exception:  # noqa: BLE001
            value = None
    if value is None:
        return None
    text = str(value)
    if text in ("NOTDEFINED", "USERDEFINED", ""):
        return None
    return text


def _door_portal(index: dict[str, _MeshData], ifc, door) -> DoorPortal:
    unit_scale = _unit_scale(ifc)
    gid = _gid(door)
    storey = _storey_gid(ifc, door)
    name = _name(door)
    operation_type = _door_operation_type(door)

    xy = _mesh_xy_points(index, door)
    oriented = _orientation_from_hull(xy) if xy else None
    if oriented is None:
        oriented = _orientation_from_placement(door, unit_scale)

    if oriented is not None:
        point, polygon, normal, segment = oriented
        method = "ifc_mesh_xy_centroid" if xy else "ifc_object_placement"
        return DoorPortal(
            global_id=gid,
            name=name,
            storey_global_id=storey,
            point=point,
            segment=segment,
            polygon=polygon,
            normal=normal,
            operation_type=operation_type,
            incomplete=False,
            method=method,
        )

    # Last resort: point only (legacy behaviour).
    if xy:
        cx = sum(p[0] for p in xy) / len(xy)
        cy = sum(p[1] for p in xy) / len(xy)
        return DoorPortal(
            global_id=gid,
            name=name,
            storey_global_id=storey,
            point=Point2D(x=cx, y=cy),
            operation_type=operation_type,
            incomplete=False,
            method="ifc_mesh_xy_centroid",
        )

    origin = _placement_xy(door, unit_scale)
    if origin is not None:
        return DoorPortal(
            global_id=gid,
            name=name,
            storey_global_id=storey,
            point=Point2D(x=origin[0], y=origin[1]),
            operation_type=operation_type,
            incomplete=False,
            method="ifc_object_placement",
        )

    return DoorPortal(
        global_id=gid,
        name=name,
        storey_global_id=storey,
        point=None,
        operation_type=operation_type,
        incomplete=True,
        method="unavailable",
    )


def _bbox_polygon_from_placement(
    element, unit_scale: float = 1.0
) -> list[tuple[float, float]] | None:
    origin = _placement_xy(element, unit_scale)
    if origin is None:
        return None
    ox, oy = origin
    width = getattr(element, "OverallWidth", None)
    depth = getattr(element, "OverallDepth", None)
    w = _file_length_m(width, unit_scale, 1.0)
    d = _file_length_m(depth, unit_scale, 1.0)
    hx, hy = w / 2.0, d / 2.0
    return [
        (ox - hx, oy - hy),
        (ox + hx, oy - hy),
        (ox + hx, oy + hy),
        (ox - hx, oy + hy),
    ]


def _to_points(ring: list[tuple[float, float]]) -> list[Point2D]:
    return [Point2D(x=x, y=y) for x, y in ring]


def _space_footprint(index: dict[str, _MeshData], ifc, space) -> SpaceFootprint:
    gid = _gid(space)
    storey = _storey_gid(ifc, space)
    name = _name(space)
    unit_scale = _unit_scale(ifc)

    verts, faces = _mesh_verts_faces(index, space)
    if verts and faces:
        outlined = outline_from_mesh_xy(verts, faces)
        if outlined is not None:
            exterior, holes = outlined
            return SpaceFootprint(
                global_id=gid,
                name=name,
                storey_global_id=storey,
                polygon=_to_points(exterior),
                holes=[_to_points(h) for h in holes],
                incomplete=False,
                method="ifc_mesh_xy_outline",
            )

    xy = _unique_xy((v[0], v[1]) for v in verts) if verts else _mesh_xy_points(index, space)
    if len(xy) >= 3:
        hull = _convex_hull(xy)
        if len(hull) >= 3:
            return SpaceFootprint(
                global_id=gid,
                name=name,
                storey_global_id=storey,
                polygon=_to_points(hull),
                holes=[],
                incomplete=False,
                method="ifc_mesh_xy_hull",
            )

    bbox = _bbox_polygon_from_placement(space, unit_scale)
    if bbox is not None:
        return SpaceFootprint(
            global_id=gid,
            name=name,
            storey_global_id=storey,
            polygon=_to_points(bbox),
            holes=[],
            incomplete=False,
            method="ifc_placement_bbox",
        )

    return SpaceFootprint(
        global_id=gid,
        name=name,
        storey_global_id=storey,
        polygon=[],
        holes=[],
        incomplete=True,
        method="unavailable",
    )


def _index_opening_hosts(ifc) -> dict:
    """
    Map each IfcOpeningElement to its host via IfcRelVoidsElement, built in one
    pass. Openings and their voids relationships can each number in the
    thousands on a real export, so this trades an O(openings * relationships)
    scan (one per opening) for a single O(relationships) index build.
    """
    hosts: dict = {}
    for rel in ifc.by_type("IfcRelVoidsElement"):
        opening = getattr(rel, "RelatedOpeningElement", None)
        host = getattr(rel, "RelatingBuildingElement", None)
        if opening is not None and host is not None and opening not in hosts:
            hosts[opening] = host
    return hosts


def _index_opening_fills(ifc) -> dict:
    """Map each IfcOpeningElement to (door_gid, window_gid) filling it, if any."""
    fills: dict = {}
    for rel in ifc.by_type("IfcRelFillsElement"):
        opening = getattr(rel, "RelatingOpeningElement", None)
        filling = getattr(rel, "RelatedBuildingElement", None)
        if opening is None or filling is None:
            continue
        gid = _gid(filling)
        if not gid:
            continue
        door_gid, window_gid = fills.get(opening, (None, None))
        if filling.is_a("IfcDoor"):
            door_gid = gid
        elif filling.is_a("IfcWindow"):
            window_gid = gid
        fills[opening] = (door_gid, window_gid)
    return fills


def _opening_extent(
    index: dict[str, _MeshData], opening
) -> tuple[list[Point2D], float | None, float | None]:
    """
    Plan hull and Z range of the void mesh.

    Callers use these to tell a doorway (long, thin, floor to head height) from
    a wall-profile void or a duct hole, both of which are also exported as
    ``IfcOpeningElement``.
    """
    verts, _faces = _mesh_verts_faces(index, opening)
    if not verts:
        return [], None, None
    hull_xy = _convex_hull(_unique_xy((v[0], v[1]) for v in verts))
    polygon = _to_points(hull_xy) if len(hull_xy) >= 3 else []
    zs = [v[2] for v in verts]
    return polygon, min(zs), max(zs)


def _opening_portal(
    index: dict[str, _MeshData], ifc, opening, host_by_opening: dict, fills_by_opening: dict
) -> OpeningPortal:
    unit_scale = _unit_scale(ifc)
    host = host_by_opening.get(opening)
    door_gid, window_gid = fills_by_opening.get(opening, (None, None))
    polygon, sill_z, head_z = _opening_extent(index, opening)
    common = {
        "global_id": _gid(opening),
        "name": _name(opening),
        # Openings are rarely contained in a storey; prefer the voided wall's.
        "storey_global_id": _storey_gid(ifc, opening)
        or (_storey_gid(ifc, host) if host is not None else None),
        "filled_by_door_global_id": door_gid,
        "filled_by_window_global_id": window_gid,
        "host_global_id": _gid(host) if host is not None else None,
        "host_is_wall": host is not None and host.is_a("IfcWall"),
        "polygon": polygon,
        "sill_z": sill_z,
        "head_z": head_z,
    }

    xy = _mesh_xy_points(index, opening)
    if xy:
        cx = sum(p[0] for p in xy) / len(xy)
        cy = sum(p[1] for p in xy) / len(xy)
        return OpeningPortal(
            **common,
            point=Point2D(x=cx, y=cy),
            incomplete=False,
            method="ifc_mesh_xy_centroid",
        )

    origin = _placement_xy(opening, unit_scale)
    if origin is not None:
        return OpeningPortal(
            **common,
            point=Point2D(x=origin[0], y=origin[1]),
            incomplete=False,
            method="ifc_object_placement",
        )

    return OpeningPortal(
        **common,
        point=None,
        incomplete=True,
        method="unavailable",
    )


def _index_aggregated_parts(ifc) -> dict:
    """
    Map each parent product to its aggregated children (e.g. IfcStairFlight
    under IfcStair) via IfcRelAggregates, built in one pass rather than
    rescanning every relationship per stair.
    """
    parts_by_parent: dict = defaultdict(list)
    for rel in ifc.by_type("IfcRelAggregates"):
        relating = getattr(rel, "RelatingObject", None)
        if relating is None:
            continue
        parts_by_parent[relating].extend(list(getattr(rel, "RelatedObjects", None) or ()))
    return parts_by_parent


def _stair_xy_points(index: dict[str, _MeshData], stair, aggregated_parts: dict) -> list[tuple[float, float]]:
    """Collect XY verts from the stair and its flights/parts."""
    points = list(_mesh_xy_points(index, stair))
    for part in aggregated_parts.get(stair, ()):
        points.extend(_mesh_xy_points(index, part))
    return _unique_xy(points)


def _stair_mesh_verts_faces(
    index: dict[str, _MeshData], stair, aggregated_parts: dict
) -> tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]:
    """Concatenate tessellated verts/faces for a stair and its walkable parts.

    Railings are skipped: handrail tops sit ~1 m above the treads and would
    lift the climb past the top landing.
    """
    verts: list[tuple[float, float, float]] = []
    faces: list[tuple[int, int, int]] = []
    for el in (stair, *aggregated_parts.get(stair, ())):
        if el.is_a("IfcRailing"):
            continue
        v, f = _mesh_verts_faces(index, el)
        if not v or not f:
            continue
        base = len(verts)
        verts.extend(v)
        faces.extend((a + base, b + base, c + base) for a, b, c in f)
    return verts, faces


def _upward_face_centroids(
    verts: list[tuple[float, float, float]],
    faces: list[tuple[int, int, int]],
    up_dot: float,
    min_area_m2: float = 0.0,
) -> list[tuple[float, float, float, float]]:
    """Upward triangle centroids as ``(x, y, z, area_m2)``."""
    out: list[tuple[float, float, float, float]] = []
    for a, b, c in faces:
        try:
            p0 = verts[a]
            p1 = verts[b]
            p2 = verts[c]
        except IndexError:
            continue
        ux, uy, uz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
        vx, vy, vz = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
        nx = uy * vz - uz * vy
        ny = uz * vx - ux * vz
        nz = ux * vy - uy * vx
        nn = math.sqrt(nx * nx + ny * ny + nz * nz)
        if nn < 1e-9 or (nz / nn) < up_dot:
            continue
        area = 0.5 * nn
        # Skip hairline railing/stringer caps that pull the climb off the tread.
        if min_area_m2 > 0.0 and area < min_area_m2:
            continue
        out.append(
            (
                (p0[0] + p1[0] + p2[0]) / 3.0,
                (p0[1] + p1[1] + p2[1]) / 3.0,
                (p0[2] + p1[2] + p2[2]) / 3.0,
                area,
            )
        )
    return out


def _mean_point(
    pts: list[tuple[float, float, float]],
) -> tuple[float, float, float]:
    n = len(pts)
    return (
        sum(p[0] for p in pts) / n,
        sum(p[1] for p in pts) / n,
        sum(p[2] for p in pts) / n,
    )


def _area_weighted_mean_point(
    pts: list[tuple[float, float, float, float]],
) -> tuple[float, float, float]:
    """Centroid weighted by triangle area — true tread centre, not rail-edge bias."""
    wsum = sum(max(p[3], 0.0) for p in pts)
    if wsum < 1e-12:
        return _mean_point([(p[0], p[1], p[2]) for p in pts])
    return (
        sum(p[0] * p[3] for p in pts) / wsum,
        sum(p[1] * p[3] for p in pts) / wsum,
        sum(p[2] * p[3] for p in pts) / wsum,
    )


def _xy_cluster_centroids(
    pts: list[tuple[float, float, float]],
    cell_m: float,
) -> list[tuple[float, float, float]]:
    """Grid-cluster points in XY; return each cell's 3D centroid (for one Z band)."""
    if not pts:
        return []
    buckets: dict[tuple[int, int], list[tuple[float, float, float]]] = defaultdict(list)
    inv = 1.0 / max(cell_m, 1e-6)
    for p in pts:
        buckets[(int(math.floor(p[0] * inv)), int(math.floor(p[1] * inv)))].append(p)
    cents: list[tuple[float, float, float]] = []
    for group in buckets.values():
        n = len(group)
        if n < 1:
            continue
        cents.append(
            (
                sum(p[0] for p in group) / n,
                sum(p[1] for p in group) / n,
                sum(p[2] for p in group) / n,
            )
        )
    return cents


def _densify_climb(
    path: list[tuple[float, float, float]],
    max_step_m: float = 0.35,
    max_plan_jump_m: float = 1.2,
) -> list[tuple[float, float, float]]:
    """Insert samples so consecutive 3D steps stay short (smoother tube climb).

    Skips densifying across large plan jumps (half-turn arm switches) — filling
    those would draw the tube through the void between flights.
    """
    if len(path) < 2:
        return path
    out: list[tuple[float, float, float]] = [path[0]]
    for nxt in path[1:]:
        prev = out[-1]
        dx, dy, dz = nxt[0] - prev[0], nxt[1] - prev[1], nxt[2] - prev[2]
        plan = math.hypot(dx, dy)
        dist = math.sqrt(dx * dx + dy * dy + dz * dz)
        if plan > max_plan_jump_m or dist <= max_step_m or dist < 1e-9:
            out.append(nxt)
            continue
        n = max(2, int(math.ceil(dist / max_step_m)))
        for i in range(1, n + 1):
            t = i / n
            out.append((prev[0] + dx * t, prev[1] + dy * t, prev[2] + dz * t))
    return out


def _plan_unit(
    a: tuple[float, float, float], b: tuple[float, float, float]
) -> tuple[float, float] | None:
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if length < 1e-4:
        return None
    return dx / length, dy / length


def _split_on_chord_deviation(
    path: list[tuple[float, float, float]],
    a: int,
    b: int,
    tol_m: float,
    splits: set[int],
) -> None:
    """Douglas–Peucker in plan: split [a, b] wherever a sample leaves the chord."""
    if b - a < 2:
        return
    x0, y0 = path[a][0], path[a][1]
    x1, y1 = path[b][0], path[b][1]
    worst_i: int | None = None
    worst_d = tol_m
    for i in range(a + 1, b):
        d = _dist_point_to_segment(path[i][0], path[i][1], x0, y0, x1, y1)
        if d > worst_d:
            worst_i, worst_d = i, d
    if worst_i is None:
        return
    splits.add(worst_i)
    _split_on_chord_deviation(path, a, worst_i, tol_m, splits)
    _split_on_chord_deviation(path, worst_i, b, tol_m, splits)


def _smooth_flight_centreline(
    path: list[tuple[float, float, float]],
    *,
    max_turn_rad: float = math.radians(50),
    max_plan_step_m: float = 1.0,
    max_chord_dev_m: float = 0.3,
    min_run: int = 4,
) -> list[tuple[float, float, float]]:
    """Straighten XY along each near-collinear climb run; keep Z and U-corners.

    ``mesh_tread_slices`` picks can wobble laterally between Z bins (rail
    scraps, uneven triangulation). Projecting each flight onto its endpoint
    chord — parameterized by Z on climbs, by along-run arc on flat landings —
    keeps the tube on the tread centreline without CatmullRom overshoot at
    half-turn corners.

    Runs break on sharp plan turns, large plan jumps (half-turn arm switches),
    or any sample more than ``max_chord_dev_m`` off its run chord. The last
    catches landings that turn gradually over several Z bins (each step under
    ``max_turn_rad``) — without it a three-run stair is projected straight
    across the well.
    """
    n = len(path)
    if n < min_run:
        return path

    # Split indices: start of each run. Endpoints of the path always split.
    splits = {0, n - 1}
    prev_h: tuple[float, float] | None = None
    for i in range(1, n):
        step = math.hypot(path[i][0] - path[i - 1][0], path[i][1] - path[i - 1][1])
        if step > max_plan_step_m:
            # Arm switch / landing teleport — do not bridge the gap.
            splits.add(i - 1)
            splits.add(i)
            prev_h = None
            continue
        h = _plan_unit(path[i - 1], path[i])
        if h is None:
            continue
        if prev_h is not None:
            dot = max(-1.0, min(1.0, prev_h[0] * h[0] + prev_h[1] * h[1]))
            if math.acos(dot) > max_turn_rad:
                splits.add(i - 1)
        prev_h = h

    for a, b in zip(sorted(splits), sorted(splits)[1:]):
        _split_on_chord_deviation(path, a, b, max_chord_dev_m, splits)

    marks = sorted(splits)
    out = list(path)
    for a, b in zip(marks, marks[1:]):
        if b - a + 1 < min_run:
            continue
        x0, y0, z0 = path[a]
        x1, y1, z1 = path[b]
        plan = math.hypot(x1 - x0, y1 - y0)
        if plan < 0.2:
            continue
        dz = z1 - z0
        # Cumulative plan length along the raw run (for flat landings).
        cum = [0.0]
        for i in range(a + 1, b + 1):
            cum.append(
                cum[-1]
                + math.hypot(path[i][0] - path[i - 1][0], path[i][1] - path[i - 1][1])
            )
        total = cum[-1]
        for k, i in enumerate(range(a + 1, b)):
            if abs(dz) > 0.12:
                t = (path[i][2] - z0) / dz
            elif total > 1e-6:
                t = cum[k + 1] / total
            else:
                continue
            t = max(0.0, min(1.0, t))
            out[i] = (x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, path[i][2])
    return out


# Only look for U-completion inside this band below the path's top Z. A
# mid-landing on a half-turn sits ~1–1.5 m below the upper floor — treating it
# as "done" dropped the second flight on Nordic / similar assembled stairs and
# left pinWalkTips with a vertical stub through the void.
_U_TRIM_TOP_BAND_M = 0.85


def _trim_completed_u_turn(
    path: list[tuple[float, float, float]],
) -> list[tuple[float, float, float]]:
    """Drop the suffix after a half-turn has returned to the start landing side.

    Allplan (and similar) stair meshes often span into the floor above, so
    continuity keeps climbing on railing / next-flight faces and walks back up
    the second flight. Once the path has gone far in both plan axes and then
    returned near the start on one axis while staying far on the other, the U
    is done — even when the stair footprint is nearly square.

    We keep the **closest** approach to the start side (the real landing), not
    the first touch of the near-band — otherwise the climb stops a few steps
    short of the upper floor.

    Candidates are restricted to the top ~0.85 m of the climb so a mid-landing
    (same plan pattern, still a full flight below) cannot trigger the cut.
    """
    if len(path) < 6:
        return path
    x0, y0 = path[0][0], path[0][1]
    max_dx = max(abs(p[0] - x0) for p in path)
    max_dy = max(abs(p[1] - y0) for p in path)
    if max(max_dx, max_dy) < 1.0 or min(max_dx, max_dy) < 0.6:
        return path

    z_top = max(p[2] for p in path)
    z_trim_lo = z_top - _U_TRIM_TOP_BAND_M

    reached_far_x = False
    reached_far_y = False
    best_i: int | None = None
    best_near = math.inf
    for i, p in enumerate(path):
        dx = abs(p[0] - x0)
        dy = abs(p[1] - y0)
        if dx >= 0.7 * max_dx:
            reached_far_x = True
        if dy >= 0.7 * max_dy:
            reached_far_y = True
        near_x = dx <= 0.3 * max_dx
        near_y = dy <= 0.3 * max_dy
        far_x = dx >= 0.5 * max_dx
        far_y = dy >= 0.5 * max_dy
        in_top_band = p[2] >= z_trim_lo
        if not (
            in_top_band
            and reached_far_x
            and reached_far_y
            and ((near_y and far_x) or (near_x and far_y))
        ):
            # Already found a landing approach, then left the near-band → backtrack.
            if best_i is not None and i > best_i + 1:
                return path[: best_i + 1]
            continue
        near = dy if far_x and near_y else dx
        if near < best_near - 1e-6:
            best_near = near
            best_i = i
        elif near > best_near + 0.12 and best_i is not None:
            # Moving away from the start side again (back up the flight).
            return path[: best_i + 1]
    if best_i is not None:
        return path[: best_i + 1]
    return path


def walk_path_from_tread_slices(
    verts: list[tuple[float, float, float]],
    faces: list[tuple[int, int, int]],
    *,
    up_dot: float = 0.85,
    z_bin_m: float = 0.12,
    cluster_cell_m: float = 0.4,
    smooth_window: int = 3,
    z_hi: float | None = None,
    min_face_area_m2: float = 0.02,
    local_radius_m: float = 1.1,
) -> list[tuple[float, float, float]]:
    """Build a bottom→top 3D climb centreline from the stair mesh.

    Slices the mesh by Z (≈ riser), then **walks continuity** with a local
    pick near the previous tip. The bottom tip is the area-weighted mid-mass
    of that band (not the densest mesh cluster — walls/stringers over-tessellate).
    Later bins stay local so a U-stair does not average both arms into the well.
    Each sample is then snapped to the clear-width midpoint of solid tread
    faces before flight runs are straightened in XY.

    Tiny upward faces (rail caps) are dropped. ``z_hi`` optionally caps
    samples at the next storey so a mesh that bleeds upward cannot walk back
    up the second flight.
    """
    if len(verts) < 3:
        return []

    tread_pts = (
        _upward_face_centroids(verts, faces, up_dot, min_area_m2=min_face_area_m2)
        if faces
        else []
    )
    # Fall back to unfiltered faces, then raw verts, if the area cut is too harsh.
    if len(tread_pts) < 4 and faces:
        tread_pts = _upward_face_centroids(verts, faces, up_dot, min_area_m2=0.0)
    # Weighted tread samples, or unweighted verts (area=1) as last resort.
    sample_w: list[tuple[float, float, float, float]]
    if len(tread_pts) >= 4:
        sample_w = tread_pts
    else:
        sample_w = [(v[0], v[1], v[2], 1.0) for v in verts]
    if z_hi is not None:
        sample_w = [p for p in sample_w if p[2] <= z_hi]
    if len(sample_w) < 2:
        return []

    bins: dict[float, list[tuple[float, float, float, float]]] = defaultdict(list)
    for p in sample_w:
        key = round(p[2] / z_bin_m) * z_bin_m
        bins[key].append(p)

    z_keys = sorted(bins)
    if len(z_keys) < 2:
        return []

    r2 = local_radius_m * local_radius_m
    raw: list[tuple[float, float, float]] = []
    prev: tuple[float, float, float] | None = None
    for z_key in z_keys:
        pts = bins[z_key]
        if not pts:
            continue
        xyz = [(p[0], p[1], p[2]) for p in pts]
        if prev is None:
            # Bottom tip = mid-mass of this tread band (area-weighted), not the
            # densest mesh cluster — triangulation piles up on walls/stringers
            # and a count-based seed locks the whole climb off-centre.
            seed = _area_weighted_mean_point(pts)
            near = [
                p
                for p in pts
                if (p[0] - seed[0]) ** 2 + (p[1] - seed[1]) ** 2 <= r2
            ]
            pick = (
                _area_weighted_mean_point(near)
                if len(near) >= 3
                else seed
            )
        else:
            near = [
                p for p in pts if (p[0] - prev[0]) ** 2 + (p[1] - prev[1]) ** 2 <= r2
            ]
            if len(near) >= 3:
                pick = _area_weighted_mean_point(near)
            else:
                candidates = _xy_cluster_centroids(xyz, cluster_cell_m)
                if not candidates:
                    continue
                pdx = prev[0] - raw[-2][0] if len(raw) >= 2 else 0.0
                pdy = prev[1] - raw[-2][1] if len(raw) >= 2 else 0.0
                plen = math.hypot(pdx, pdy)

                def _score(
                    c: tuple[float, float, float],
                    _prev: tuple[float, float, float] = prev,
                ) -> float:
                    d2 = (c[0] - _prev[0]) ** 2 + (c[1] - _prev[1]) ** 2
                    if plen > 0.08:
                        forward = (
                            (c[0] - _prev[0]) * pdx + (c[1] - _prev[1]) * pdy
                        ) / plen
                        if forward < -0.05:
                            d2 += 25.0
                    return d2

                pick = min(candidates, key=_score)
        raw.append(pick)
        prev = pick

    if len(raw) < 2:
        return []

    raw = _trim_completed_u_turn(raw)
    # Snap each tip to the mid-width of local tread faces before smoothing so
    # rail-dense triangulation cannot leave the climb on the outer stringer.
    raw = _centre_on_local_tread_width(raw, sample_w)

    # Light XY smooth — keep each sample's Z so the climb stays monotonic.
    # Do not average across large plan jumps (half-turn arm switches) or the
    # window collapses into the void between flights.
    w = max(1, smooth_window)
    if w > 1 and len(raw) >= 3:
        half = w // 2
        smooth: list[tuple[float, float, float]] = []
        for i, p in enumerate(raw):
            window = [p]
            for j in range(i - 1, max(-1, i - half - 1), -1):
                q = raw[j]
                if math.hypot(q[0] - window[-1][0], q[1] - window[-1][1]) > 1.0:
                    break
                window.append(q)
            for j in range(i + 1, min(len(raw), i + half + 1)):
                q = raw[j]
                if math.hypot(q[0] - window[-1][0], q[1] - window[-1][1]) > 1.0:
                    break
                window.append(q)
            sx = sum(q[0] for q in window) / len(window)
            sy = sum(q[1] for q in window) / len(window)
            smooth.append((sx, sy, p[2]))
        raw = smooth

    raw = _smooth_flight_centreline(raw)
    return _densify_climb(raw)


def _walking_line_xy_from_element(element) -> list[tuple[float, float]] | None:
    """Read an IFC WalkingLine / Axis Curve2D polyline in local XY, if present."""
    rep = getattr(element, "Representation", None)
    if rep is None:
        return None
    for sub in rep.Representations or []:
        ident = (getattr(sub, "RepresentationIdentifier", None) or "").lower()
        if ident not in ("walkingline", "axis"):
            continue
        for item in sub.Items or []:
            pts: list[tuple[float, float]] = []
            if item.is_a("IfcPolyline"):
                for p in item.Points or []:
                    c = getattr(p, "Coordinates", None)
                    if c is None or len(c) < 2:
                        continue
                    pts.append((float(c[0]), float(c[1])))
            elif item.is_a("IfcIndexedPolyCurve"):
                points = getattr(item, "Points", None)
                coord = getattr(points, "CoordList", None) if points is not None else None
                if coord:
                    for c in coord:
                        if len(c) >= 2:
                            pts.append((float(c[0]), float(c[1])))
            if len(pts) >= 2:
                return pts
    return None


def _element_world_matrix(element) -> np.ndarray | None:
    if getattr(element, "ObjectPlacement", None) is None:
        return None
    try:
        return np.array(
            ifcopenshell.util.placement.get_local_placement(element.ObjectPlacement),
            dtype=float,
        )
    except Exception:
        return None


def _walking_line_world_xy(element, unit: float) -> list[tuple[float, float]] | None:
    local = _walking_line_xy_from_element(element)
    if not local:
        return None
    matrix = _element_world_matrix(element)
    if matrix is not None:
        # Placement translation is in file units, like the Curve2D coords.
        matrix = matrix.copy()
        matrix[:3, 3] *= unit
    world: list[tuple[float, float]] = []
    for x, y in local:
        lx, ly = x * unit, y * unit
        if matrix is not None:
            v = matrix @ np.array([lx, ly, 0.0, 1.0], dtype=float)
            world.append((float(v[0]), float(v[1])))
        else:
            world.append((lx, ly))
    return world if len(world) >= 2 else None


def _lift_by_arc_length(
    xy: list[tuple[float, float]], z_lo: float, z_hi: float
) -> list[tuple[float, float, float]]:
    lengths = [0.0]
    for i in range(1, len(xy)):
        lengths.append(lengths[-1] + math.hypot(xy[i][0] - xy[i - 1][0], xy[i][1] - xy[i - 1][1]))
    total = lengths[-1] or 1.0
    return [(x, y, z_lo + (z_hi - z_lo) * (s / total)) for (x, y), s in zip(xy, lengths)]


_FLAT_PIECE_MAX_RISE_M = 0.3


def _stair_walk_path_from_walking_line(
    index: dict[str, _MeshData], ifc, stair, aggregated_parts: dict
) -> list[Point3D] | None:
    """Stitch authored WalkingLine/Axis curves of every stair part into one climb.

    Revit exports one walking line per flight and per landing (a half-turn stair
    is flight → landing → flight). Each flight climbs over its own mesh Z range;
    landings stay flat. Pieces are ordered by height and chained end-to-start.
    """
    unit = float(ifcopenshell.util.unit.calculate_unit_scale(ifc) or 1.0)
    part_pieces: list[tuple[float, float, list[tuple[float, float]]]] = []
    for el in aggregated_parts.get(stair, ()):
        xy = _walking_line_world_xy(el, unit)
        if not xy:
            continue
        verts, _ = _mesh_verts_faces(index, el)
        if not verts:
            continue
        zs = [v[2] for v in verts]
        part_pieces.append((min(zs), max(zs), xy))
    if not part_pieces:
        # Stair-level line only matters when no part carries its own.
        xy = _walking_line_world_xy(stair, unit)
        verts, _ = _stair_mesh_verts_faces(index, stair, aggregated_parts)
        if not xy or not verts:
            return None
        zs = [v[2] for v in verts]
        part_pieces.append((min(zs), max(zs), xy))
    dense = stitch_walk_pieces(part_pieces)
    if len(dense) < 2:
        return None
    return [Point3D(x=x, y=y, z=z) for x, y, z in dense]


def stitch_walk_pieces(
    pieces: list[tuple[float, float, list[tuple[float, float]]]],
) -> list[tuple[float, float, float]]:
    """Chain per-part walking lines ``(z_lo, z_hi, world_xy)`` into one 3D climb.

    Pieces rising less than ``_FLAT_PIECE_MAX_RISE_M`` are landings and stay
    flat at the current height; flights climb by arc length to their ``z_hi``.
    """
    if not pieces:
        return []
    part_pieces = sorted(pieces, key=lambda p: (p[0], p[1]))

    def _d2(a: tuple[float, ...], b: tuple[float, ...]) -> float:
        return (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2

    xy_chain = [list(p[2]) for p in part_pieces]
    for i in range(1, len(xy_chain)):
        prev_end = xy_chain[i - 1][-1]
        if _d2(prev_end, xy_chain[i][-1]) < _d2(prev_end, xy_chain[i][0]):
            xy_chain[i].reverse()
    if len(xy_chain) > 1:
        nxt = xy_chain[1][0]
        if _d2(xy_chain[0][0], nxt) < _d2(xy_chain[0][-1], nxt):
            xy_chain[0].reverse()

    out: list[tuple[float, float, float]] = []
    for (z_lo, z_hi, _), xy in zip(part_pieces, xy_chain):
        start_z = out[-1][2] if out else z_lo
        if z_hi - z_lo <= _FLAT_PIECE_MAX_RISE_M:
            seg = [(x, y, start_z) for x, y in xy]
        else:
            seg = _lift_by_arc_length(xy, max(start_z, z_lo), z_hi)
        out.extend(seg)
    if len(out) < 2:
        return []
    return _densify_climb(out, max_step_m=0.25, max_plan_jump_m=math.inf)


def _stair_walk_z_hi(ifc, stair, z0: float) -> float | None:
    """Cap climb samples at the next storey (+pad) when storey elevations exist."""
    elevs: list[float] = []
    for storey in ifc.by_type("IfcBuildingStorey"):
        metres = storey_elevation_metres(ifc, storey)
        if metres is not None:
            elevs.append(float(metres))
    elevs = sorted(set(elevs))
    for elev in elevs:
        if elev > z0 + 0.4:
            return elev + 0.35
    return None


def _dist_point_to_segment(
    px: float, py: float, ax: float, ay: float, bx: float, by: float
) -> float:
    abx, aby = bx - ax, by - ay
    denom = abx * abx + aby * aby
    if denom < 1e-18:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * abx + (py - ay) * aby) / denom))
    return math.hypot(px - (ax + t * abx), py - (ay + t * aby))


def _dist_to_ring_boundary(x: float, y: float, ring: list[tuple[float, float]]) -> float:
    if len(ring) < 2:
        return 0.0
    best = math.inf
    for i in range(len(ring)):
        a = ring[i]
        b = ring[(i + 1) % len(ring)]
        best = min(best, _dist_point_to_segment(x, y, a[0], a[1], b[0], b[1]))
    return best


def _solid_tread_faces(
    samples: list[tuple[float, float, float, float]],
) -> list[tuple[float, float, float, float]]:
    """Drop hairline rail/stringer scraps before measuring clear width."""
    if not samples:
        return []
    peak = max(p[3] for p in samples)
    min_a = max(0.02, 0.12 * peak)
    solid = [p for p in samples if p[3] >= min_a]
    return solid if len(solid) >= 2 else samples


def _centre_on_local_tread_width(
    path: list[tuple[float, float, float]],
    tread_samples: list[tuple[float, float, float, float]],
    *,
    z_tol_m: float = 0.22,
    plan_radius_m: float = 2.0,
) -> list[tuple[float, float, float]]:
    """Slide each climb sample onto the clear-width mid of the local tread.

    Z-bin / continuity picks can sit toward a wall or stringer. For each sample,
    collect same-Z tread faces in a wide plan radius (wide enough to see the
    far edge even when the tip started off-centre), drop hairline scraps, and
    move only along the cross-track axis to the midpoint of that span — the
    geometric mid of the walkable tread, not the densest mesh patch.
    """
    if len(path) < 2 or len(tread_samples) < 4:
        return path
    r2 = plan_radius_m * plan_radius_m
    out: list[tuple[float, float, float]] = []
    for i, p in enumerate(path):
        if i + 1 < len(path):
            tx, ty = path[i + 1][0] - p[0], path[i + 1][1] - p[1]
        else:
            tx, ty = p[0] - path[i - 1][0], p[1] - path[i - 1][1]
        tlen = math.hypot(tx, ty)
        if tlen < 1e-4:
            out.append(p)
            continue
        tx, ty = tx / tlen, ty / tlen
        nx, ny = -ty, tx
        near = [
            q
            for q in tread_samples
            if abs(q[2] - p[2]) <= z_tol_m
            and (q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2 <= r2
        ]
        solid = _solid_tread_faces(near)
        if len(solid) < 2:
            out.append(p)
            continue
        # Keep only faces on this arm: within ~half a tread of the tip along
        # the climb so a U-stair's opposite flight (same Z, far in plan) does
        # not widen the span into the well.
        along0 = p[0] * tx + p[1] * ty
        arm = [
            q
            for q in solid
            if abs((q[0] * tx + q[1] * ty) - along0) <= 0.85
        ]
        if len(arm) < 2:
            arm = solid
        crosses = [q[0] * nx + q[1] * ny for q in arm]
        mid_c = 0.5 * (min(crosses) + max(crosses))
        cur_c = p[0] * nx + p[1] * ny
        shift = mid_c - cur_c
        if abs(shift) < 0.02:
            out.append(p)
            continue
        out.append((p[0] + nx * shift, p[1] + ny * shift, p[2]))
    return out


def _ray_ring_hits(
    ox: float,
    oy: float,
    dx: float,
    dy: float,
    ring: list[tuple[float, float]],
) -> list[float]:
    """Positive distances t where ray o + t·d hits a ring edge."""
    hits: list[float] = []
    for i in range(len(ring)):
        ax, ay = ring[i]
        bx, by = ring[(i + 1) % len(ring)]
        ex, ey = bx - ax, by - ay
        den = dx * ey - dy * ex
        if abs(den) < 1e-12:
            continue
        t = ((ax - ox) * ey - (ay - oy) * ex) / den
        u = ((ax - ox) * dy - (ay - oy) * dx) / den
        if t > 1e-8 and 0.0 <= u <= 1.0:
            hits.append(t)
    return hits


def _polygon_cross_chord_mid(
    x: float,
    y: float,
    nx: float,
    ny: float,
    polygon: list[tuple[float, float]],
) -> tuple[float, float, float] | None:
    """Midpoint and width of the polygon chord through (x,y) along ±(nx,ny)."""
    fwd = _ray_ring_hits(x, y, nx, ny, polygon)
    back = _ray_ring_hits(x, y, -nx, -ny, polygon)
    if not fwd or not back:
        return None
    t1 = min(fwd)
    t2 = min(back)
    x0, y0 = x - nx * t2, y - ny * t2
    x1, y1 = x + nx * t1, y + ny * t1
    return (0.5 * (x0 + x1), 0.5 * (y0 + y1), t1 + t2)


def _climb_dir_xy(
    path: list[tuple[float, float, float]],
) -> tuple[float, float] | None:
    """Stable plan climb heading from path ends (not consecutive wobble)."""
    if len(path) < 2:
        return None
    tx = path[-1][0] - path[0][0]
    ty = path[-1][1] - path[0][1]
    tlen = math.hypot(tx, ty)
    if tlen >= 0.25:
        return tx / tlen, ty / tlen
    # Nearly vertical in plan — use the longest consecutive step.
    best = 0.0
    best_d = (0.0, 0.0)
    for i in range(1, len(path)):
        dx = path[i][0] - path[i - 1][0]
        dy = path[i][1] - path[i - 1][1]
        d = math.hypot(dx, dy)
        if d > best:
            best = d
            best_d = (dx, dy)
    if best < 1e-4:
        return None
    return best_d[0] / best, best_d[1] / best


def _centre_on_polygon_width(
    path: list[tuple[float, float, float]],
    polygon: list[tuple[float, float]],
    *,
    max_width_m: float = 3.5,
) -> list[tuple[float, float, float]]:
    """Snap each sample to the mid of the stair footprint chord (clear width).

    Mesh tread faces at a Z bin are often a thin strip (nosing / partial slab),
    so mesh-span mid can sit against a rail while the plan footprint is ~2 m
    wide. The polygon chord is the real flight clear width. Chords wider than
    ``max_width_m`` are skipped (U-hull rays that jump the well).

    Cross-track uses the overall climb heading (first→last), not consecutive
    sample wobble — otherwise “across” flips along the flight and the tip
    never moves toward mid-width.
    """
    if len(path) < 2 or len(polygon) < 3:
        return path
    climb = _climb_dir_xy(path)
    if climb is None:
        return path
    tx, ty = climb
    nx, ny = -ty, tx
    out: list[tuple[float, float, float]] = []
    for p in path:
        mid = _polygon_cross_chord_mid(p[0], p[1], nx, ny, polygon)
        if mid is None or mid[2] < 0.4 or mid[2] > max_width_m:
            out.append(p)
            continue
        out.append((mid[0], mid[1], p[2]))
    return out


def _pull_walk_inward(
    path: list[tuple[float, float, float]],
    polygon: list[tuple[float, float]],
    *,
    min_clear_m: float = 0.55,
) -> list[tuple[float, float, float]]:
    """Nudge climb samples away from the stair outline (handrails / stringers).

    Tread-slice means often sit near the outer riser edge; a thick route tube
    then clips through the balustrade. Keep ~min_clear_m clearance from the
    plan hull by pushing toward the polygon centroid when needed. (Convex
    hulls of U-stairs still need `_centre_on_local_tread_width` for well-side
    rail hug — the inner railing is not on the outer ring.)
    """
    if len(path) < 2 or len(polygon) < 3:
        return path
    cx = sum(p[0] for p in polygon) / len(polygon)
    cy = sum(p[1] for p in polygon) / len(polygon)
    out: list[tuple[float, float, float]] = []
    for x, y, z in path:
        d = _dist_to_ring_boundary(x, y, polygon)
        if d >= min_clear_m:
            out.append((x, y, z))
            continue
        dx, dy = cx - x, cy - y
        length = math.hypot(dx, dy)
        if length < 1e-9:
            out.append((x, y, z))
            continue
        need = min_clear_m - d + 0.05
        out.append((x + dx / length * need, y + dy / length * need, z))
    return out


_STAIR_PSET_NAMES = ("Pset_StairFlightCommon", "Pset_StairCommon")


def _stair_hints(ifc, stair, aggregated_parts: dict) -> StairHints:
    """RiserHeight / TreadLength / NumberOfRiser / WalkingLineOffset in metres.

    Flight psets win over the stair pset; NumberOfRiser sums across flights.
    """
    scale = ifcopenshell.util.unit.calculate_unit_scale(ifc)
    hints = StairHints()
    flight_risers = 0
    stair_risers: int | None = None
    for el in (*aggregated_parts.get(stair, ()), stair):
        try:
            psets = ifcopenshell.util.element.get_psets(el)
        except Exception:  # noqa: BLE001
            continue
        for name in _STAIR_PSET_NAMES:
            props = psets.get(name) or {}

            def length(key: str) -> float | None:
                v = props.get(key)
                return float(v) * scale if isinstance(v, (int, float)) and v > 0 else None

            hints.riser_height = hints.riser_height or length("RiserHeight")
            hints.tread_length = hints.tread_length or length("TreadLength")
            hints.walking_line_offset = hints.walking_line_offset or length("WalkingLineOffset")
            n = props.get("NumberOfRiser")
            if isinstance(n, int) and n > 0:
                if el is stair:
                    stair_risers = n
                else:
                    flight_risers += n
    hints.n_risers = flight_risers or stair_risers
    return hints


def _stair_walkline_parts(index: dict[str, _MeshData], stair, aggregated_parts: dict) -> list[_MeshData]:
    """Stair + flights + landing slabs; railings and stringers/members are not walked on."""
    parts: list[_MeshData] = []
    for el in (stair, *aggregated_parts.get(stair, ())):
        if el.is_a("IfcRailing") or el.is_a("IfcMember"):
            continue
        v, f = _mesh_verts_faces(index, el)
        if v and f:
            parts.append((v, f))
    return parts


_WALKLINE_METHOD = {"riser": "mesh_risers", "tread_only": "mesh_treads"}


def _stair_walk_path(
    index: dict[str, _MeshData],
    ifc,
    stair,
    aggregated_parts: dict,
    polygon: list[tuple[float, float]] | None = None,
) -> tuple[list[Point3D], str]:
    """Ordered bottom→top walk centreline for tube drawing.

    Authored WalkingLine/Axis → riser-chain nosing line → tread chain →
    Z-slice heuristic → none (the frontend then draws a straight shaft).
    """
    verts, faces = _stair_mesh_verts_faces(index, stair, aggregated_parts)

    authored = _stair_walk_path_from_walking_line(index, ifc, stair, aggregated_parts)
    if authored and len(authored) >= 2:
        return authored, "ifc_walking_line"

    try:
        derived = derive_walkline(
            _stair_walkline_parts(index, stair, aggregated_parts),
            _stair_hints(ifc, stair, aggregated_parts),
            polygon,
        )
    except Exception:  # noqa: BLE001
        logger.debug("stair walkline derivation failed for %s", _gid(stair), exc_info=True)
        derived = None
    if derived is not None:
        for w in derived.warnings:
            logger.debug("stair %s walkline: %s", _gid(stair), w)
        return [Point3D(x=x, y=y, z=z) for x, y, z in derived.points], _WALKLINE_METHOD[derived.method]

    z0 = min((v[2] for v in verts), default=0.0) if verts else 0.0
    raw = walk_path_from_tread_slices(verts, faces, z_hi=_stair_walk_z_hi(ifc, stair, z0))
    if len(raw) >= 2:
        return [Point3D(x=x, y=y, z=z) for x, y, z in raw], "mesh_tread_slices"
    return [], "unavailable"


_FootprintT = TypeVar("_FootprintT")


def _furniture_plan_size_m(item) -> tuple[float, float] | None:
    """Return (width, depth) when both OverallWidth and OverallDepth are set.

    IfcFurnishingElement often has neither attribute (IFC4) — AttributeError or
    nulls. Callers must not invent a 1×1 m default for those; return None so the
    furniture bbox stage is skipped.
    """
    try:
        width = item.OverallWidth
        depth = item.OverallDepth
    except AttributeError:
        return None
    if width is None or depth is None:
        return None
    w, d = float(width), float(depth)
    if w <= 0 or d <= 0:
        return None
    return w, d


def _hull_or_bbox_footprint(
    gid: str,
    name: str,
    storey: str | None,
    xy: list[tuple[float, float]],
    bbox_element,
    model_cls: Callable[..., _FootprintT],
    min_area: float | None = None,
    require_dimensions: bool = False,
    allow_hull: bool = True,
    unit_scale: float = 1.0,
) -> _FootprintT | None:
    """Shared hull -> placement-bbox -> incomplete waterfall behind
    walls/stairs/furniture footprints (they differ only in how `xy` and
    `bbox_element` are sourced, and whether tiny hulls should be kept).

    `min_area`, when given (furniture only), drops a hull under that area
    outright rather than keeping it or re-approximating via the bbox guess —
    it's a *measured*, small footprint, not a missing one — and skips the
    final `incomplete=True` placeholder too: nothing here is worth flagging
    as broken data, just not worth keeping as an obstacle.

    `allow_hull` is False for furniture: a convex hull of the whole mesh is
    not the true occupancy (it fills cubicle chair wells). Skip straight to
    a dimensioned placement bbox, or drop.

    `require_dimensions` (furniture): the shared bbox helper invents a 1×1 m
    square when OverallWidth/OverallDepth are missing. Furniture without both
    attributes must not get that invented box — skip the bbox stage instead
    (see {@link _furniture_plan_size_m}).

    That "skip the incomplete placeholder" path used to also silently
    swallow the *other* case min_area can hit: mesh tessellation AND the
    placement-bbox fallback both failing outright, with no measurement at
    all. That's not "measured and tiny", it's a real extraction failure for
    this element's IFC representation (mapped-item-only geometry, an odd
    placement chain, a Box/Axis-only representation, ...) — and it was
    indistinguishable from a wall-mounted clock being correctly ignored.
    For furniture specifically this meant a route silently stopped avoiding
    an obstacle with zero indication anything had gone wrong, on some IFC
    exporters and not others. The two are told apart below and only the
    genuine failure is logged.
    """
    if allow_hull and len(xy) >= 3:
        hull = _convex_hull(xy)
        if len(hull) >= 3:
            if min_area is not None and abs(_signed_area(hull)) < min_area:
                return None
            return model_cls(
                global_id=gid,
                name=name,
                storey_global_id=storey,
                polygon=_to_points(hull),
                incomplete=False,
                method="ifc_mesh_xy_hull",
            )

    # Furniture skips the hull *drawing*, but a measured mesh that is simply
    # tiny (clock, picture) must still be dropped rather than inflated via bbox.
    if not allow_hull and min_area is not None and len(xy) >= 3:
        measured = _convex_hull(xy)
        if len(measured) >= 3 and abs(_signed_area(measured)) < min_area:
            return None

    if require_dimensions:
        size = _furniture_plan_size_m(bbox_element)
        if size is None:
            bbox = None
        else:
            origin = _placement_xy(bbox_element, unit_scale)
            if origin is None:
                bbox = None
            else:
                ox, oy = origin
                w, d = size
                hx, hy = (w * unit_scale) / 2.0, (d * unit_scale) / 2.0
                bbox = [
                    (ox - hx, oy - hy),
                    (ox + hx, oy - hy),
                    (ox + hx, oy + hy),
                    (ox - hx, oy + hy),
                ]
    else:
        bbox = _bbox_polygon_from_placement(bbox_element, unit_scale)
    if bbox is not None:
        return model_cls(
            global_id=gid,
            name=name,
            storey_global_id=storey,
            polygon=_to_points(bbox),
            incomplete=False,
            method="ifc_placement_bbox",
        )

    if min_area is not None:
        logger.warning(
            "%s %s (%s) has no extractable footprint on either the mesh or placement-bbox "
            "path — routing will NOT avoid it on its storey",
            model_cls.__name__,
            gid,
            name or "unnamed",
        )
        return None

    return model_cls(
        global_id=gid,
        name=name,
        storey_global_id=storey,
        polygon=[],
        incomplete=True,
        method="unavailable",
    )


# A landing/kerb IfcStair sits a few metres from the flight centreline.
# The two stair towers in LOWZONE are ~30 m apart, so 8 m cannot cross them.
_ASSEMBLY_MATCH_M = 8.0
# Own walk already follows the flight when it is within this of the assembly.
_ASSEMBLY_MIN_EXTRA_PLAN_M = 1.5


def _flight_assemblies(ifc, aggregated_parts: dict) -> list[tuple[object, list]]:
    """Flights whose parent is not the IfcStair the route links to.

    Some exports put every tread under an IfcBuildingElementProxy named
    STAIRCASE, and the IfcStair elements are only the landing and the kerb.
    Those flights never reach ``_stair_walk_path``, so the tube follows the
    kerb. Kerbs are left out of the walk: they are the short ramp, not the
    flight. Flights already aggregated under an IfcStair are left there.
    """
    owned: set[int] = set()
    for parent, kids in aggregated_parts.items():
        if not parent.is_a("IfcStair"):
            continue
        for kid in kids:
            owned.add(kid.id())

    by_parent: dict = {}
    for parent, kids in aggregated_parts.items():
        if parent.is_a("IfcStair"):
            continue
        bucket = by_parent.setdefault(parent, [])
        seen = {el.id() for el in bucket}
        for kid in kids:
            if not kid.is_a("IfcStairFlight") or kid.id() in owned or kid.id() in seen:
                continue
            if (getattr(kid, "Name", None) or "").strip().upper() == "KERB":
                continue
            bucket.append(kid)
            seen.add(kid.id())
    return [(parent, flights) for parent, flights in by_parent.items() if len(flights) >= 2]


def _plan_length(path: list[Point3D]) -> float:
    total = 0.0
    for a, b in zip(path, path[1:]):
        total += math.hypot(b.x - a.x, b.y - a.y)
    return total


def _polygon_centroid(polygon: list[Point2D]) -> tuple[float, float] | None:
    if len(polygon) < 3:
        return None
    return (
        sum(p.x for p in polygon) / len(polygon),
        sum(p.y for p in polygon) / len(polygon),
    )


def _walk_path_from_flights(
    index: dict[str, _MeshData], flights: list
) -> tuple[list[Point3D], str]:
    """Bottom→top centreline of flight meshes that are not children of an IfcStair."""
    parts: list[_MeshData] = []
    for el in flights:
        if el.is_a("IfcRailing") or el.is_a("IfcMember"):
            continue
        verts, faces = _mesh_verts_faces(index, el)
        if verts and faces:
            parts.append((verts, faces))
    if not parts:
        return [], "unavailable"
    try:
        derived = derive_walkline(parts, StairHints(), None)
    except Exception:  # noqa: BLE001
        logger.debug("flight-assembly walkline failed", exc_info=True)
        derived = None
    if derived is not None and len(derived.points) >= 2:
        return (
            [Point3D(x=x, y=y, z=z) for x, y, z in derived.points],
            _WALKLINE_METHOD[derived.method],
        )
    verts: list[tuple[float, float, float]] = []
    faces: list[tuple[int, int, int]] = []
    for part_verts, part_faces in parts:
        base = len(verts)
        verts.extend(part_verts)
        faces.extend((a + base, b + base, c + base) for a, b, c in part_faces)
    raw = walk_path_from_tread_slices(verts, faces)
    if len(raw) >= 2:
        return [Point3D(x=x, y=y, z=z) for x, y, z in raw], "mesh_tread_slices"
    return [], "unavailable"


def graft_flight_assembly_walks(
    stairs: list[StairFootprint],
    assemblies: list[tuple],
    floor_z: dict[str, float] | None = None,
) -> list[StairFootprint]:
    """Copy a flight-assembly centreline onto a landing/kerb that has none.

    ``assemblies`` entries are ``(storey_gid, xy, z0, z1, path, method)``.
    ``floor_z`` is the top of that IfcStair (metres). A refuge floor can hold
    two assemblies; the one that still climbs from this top wins, and a kerb
    sitting at the arrival is still on the flight. The outline stays the
    IfcStair's: routing is unchanged, only the tube centreline moves.
    """
    floors = floor_z or {}
    out: list[StairFootprint] = []
    for stair in stairs:
        centre = _polygon_centroid(stair.polygon)
        own = _plan_length(stair.walk_path)
        z = floors.get(stair.global_id)
        if z is None and stair.walk_path:
            z = max(p.z for p in stair.walk_path)
        chosen = None
        chosen_key: tuple[float, float, float] | None = None
        if centre is not None:
            for storey, xy, z0, z1, path, method in assemblies:
                if storey != stair.storey_global_id or len(path) < 2:
                    continue
                if _plan_length(path) < own + _ASSEMBLY_MIN_EXTRA_PLAN_M:
                    continue
                dist = math.hypot(centre[0] - xy[0], centre[1] - xy[1])
                if dist > _ASSEMBLY_MATCH_M:
                    continue
                if z is not None and (z < z0 - 0.4 or z > z1 + 0.4):
                    continue
                # A flight that is already finished at this height loses to
                # one that still climbs. One flight on the storey still matches.
                climb = (z1 - z) if z is not None else z1 - z0
                start_gap = 0.0 if z is None else abs(z0 - z)
                key = (0.0 if climb >= 0.3 else 1.0, start_gap, dist)
                if chosen_key is None or key < chosen_key:
                    chosen_key = key
                    chosen = (path, method)
        if chosen is None:
            out.append(stair)
            continue
        path, method = chosen
        out.append(
            stair.model_copy(update={"walk_path": list(path), "walk_path_method": method})
        )
    return out


def _stair_footprint(index: dict[str, _MeshData], ifc, stair, aggregated_parts: dict) -> StairFootprint:
    """Hull/bbox for plan overlay, plus a 3D walk centreline for the route tube."""
    base = _hull_or_bbox_footprint(
        _gid(stair),
        _name(stair),
        _storey_gid(ifc, stair),
        _stair_xy_points(index, stair, aggregated_parts),
        stair,
        StairFootprint,
        unit_scale=_unit_scale(ifc),
    )
    poly = [(p.x, p.y) for p in base.polygon]
    walk_path, walk_method = _stair_walk_path(
        index, ifc, stair, aggregated_parts, poly if len(poly) >= 3 else None
    )
    # Mesh traces often hug a rail, so they get recentred on the footprint.
    # An authored WalkingLine is already the centreline. Snapping it to a
    # footprint with corner cuts puts a hitch in an otherwise straight flight.
    if walk_path and len(base.polygon) >= 3 and walk_method == "mesh_tread_slices":
        centred = _centre_on_polygon_width(
            [(p.x, p.y, p.z) for p in walk_path], poly
        )
        pulled = _pull_walk_inward(centred, poly)
        walk_path = [Point3D(x=x, y=y, z=z) for x, y, z in pulled]
    return base.model_copy(
        update={"walk_path": walk_path, "walk_path_method": walk_method}
    )


def _wall_footprint(index: dict[str, _MeshData], ifc, wall) -> WallFootprint:
    """Walls use convex hull / placement bbox for strip blockage tests."""
    return _hull_or_bbox_footprint(
        _gid(wall),
        _name(wall),
        _storey_gid(ifc, wall),
        _unique_xy(_mesh_xy_points(index, wall)),
        wall,
        WallFootprint,
        unit_scale=_unit_scale(ifc),
    )


def _mesh_z_mid(index: dict[str, _MeshData], element) -> float | None:
    """Mean world Z of the element's tessellated verts, or None if no mesh."""
    verts, _faces = _mesh_verts_faces(index, element)
    if not verts:
        return None
    return sum(v[2] for v in verts) / len(verts)


def _furniture_z_extent_m(
    index: dict[str, _MeshData], ifc, element
) -> tuple[float, float] | None:
    """World-Z span (metres) for walk-band tests.

    Prefer tessellated mesh min/max. With only ObjectPlacement, assume a short
    vertical prism so floor-rooted placement-bbox desks still intersect the
    walk band (origin alone often sits at Z = floor elevation).
    """
    verts, _faces = _mesh_verts_faces(index, element)
    if verts:
        zs = [float(v[2]) for v in verts]
        return min(zs), max(zs)
    z = _placement_z(element)
    if z is None:
        return None
    z_m = length_to_metres(ifc, z)
    if z_m is None:
        return None
    return float(z_m), float(z_m) + _PLACEMENT_ASSUMED_HEIGHT_M


def _storey_elevation_m(
    storeys: list[StoreyFootprintMeta], storey_gid: str | None
) -> float | None:
    if not storey_gid:
        return None
    for s in storeys:
        if s.global_id == storey_gid and s.elevation is not None:
            return float(s.elevation)
    return None


def _overlaps_walk_band(z_min: float, z_max: float, floor_elev_m: float) -> bool:
    band_lo = floor_elev_m + _WALK_BAND_MIN_M
    band_hi = floor_elev_m + _WALK_BAND_MAX_M
    return z_min <= band_hi and z_max >= band_lo


def _furniture_is_walk_obstacle(
    index: dict[str, _MeshData],
    ifc,
    item,
    storeys: list[StoreyFootprintMeta],
    storey_gid: str | None,
) -> bool:
    """Keep only furnishings that intersect the person-height band on the
    labeled storey. Unknown elevation or Z → keep (don't drop desks we
    cannot measure). Overhead-only geometry → False (drop).
    """
    elev = _storey_elevation_m(storeys, storey_gid)
    if elev is None:
        return True
    extent = _furniture_z_extent_m(index, ifc, item)
    if extent is None:
        return True
    return _overlaps_walk_band(extent[0], extent[1], elev)


def _placement_z(element) -> float | None:
    if getattr(element, "ObjectPlacement", None) is None:
        return None
    try:
        matrix = ifcopenshell.util.placement.get_local_placement(element.ObjectPlacement)
        return float(matrix[2][3])
    except Exception:  # noqa: BLE001
        logger.debug("no placement z for %s", getattr(element, "GlobalId", "?"), exc_info=True)
        return None


def _nearest_storey_gid(
    storeys: list[StoreyFootprintMeta], z: float | None
) -> str | None:
    """Pick the storey whose elevation is closest to ``z`` (metres)."""
    if z is None or not storeys:
        return None
    best_gid: str | None = None
    best_d = float("inf")
    for s in storeys:
        if s.elevation is None:
            continue
        d = abs(float(s.elevation) - z)
        if d < best_d:
            best_d = d
            best_gid = s.global_id
    return best_gid


def _furniture_storey(
    index: dict[str, _MeshData],
    ifc,
    item,
    storeys: list[StoreyFootprintMeta],
) -> str | None:
    """Prefer IFC spatial containment; else nearest storey by mesh/placement Z."""
    storey = _storey_gid(ifc, item)
    if storey is not None:
        return storey
    z = _mesh_z_mid(index, item)
    if z is None:
        z = _placement_z(item)
        if z is not None:
            z = length_to_metres(ifc, z)
    return _nearest_storey_gid(storeys, z)


def _walk_band_m(floor_elev_m: float) -> tuple[float, float]:
    return floor_elev_m + _WALK_BAND_MIN_M, floor_elev_m + _WALK_BAND_MAX_M


def _clip_segment_xy_at_z(
    p: tuple[float, float, float],
    q: tuple[float, float, float],
    z_plane: float,
) -> tuple[float, float] | None:
    """XY where segment ``p–q`` crosses ``z_plane``, or None if no crossing."""
    dz = q[2] - p[2]
    if abs(dz) < 1e-12:
        return None
    t = (z_plane - p[2]) / dz
    if t < 0.0 or t > 1.0:
        return None
    return (p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1]))


def _mesh_xy_in_z_band(
    verts: list[tuple[float, float, float]],
    faces: list[tuple[int, int, int]],
    z_lo: float,
    z_hi: float,
) -> list[tuple[float, float]]:
    """Plan XY of the mesh *inside* ``[z_lo, z_hi]`` only.

    Tall stair-rail faces span many storeys. Taking every face vertex that
    merely *touches* the band would pull Level-2 hulls sideways across the
    whole flight. Clip edges at the band planes and keep in-band verts only.
    """
    if not verts:
        return []
    if not faces:
        return [(v[0], v[1]) for v in verts if z_lo <= v[2] <= z_hi]
    pts: list[tuple[float, float]] = []
    for a, b, c in faces:
        try:
            tri = (verts[a], verts[b], verts[c])
        except IndexError:
            continue
        zs = (tri[0][2], tri[1][2], tri[2][2])
        if max(zs) < z_lo or min(zs) > z_hi:
            continue
        for p in tri:
            if z_lo <= p[2] <= z_hi:
                pts.append((p[0], p[1]))
        for i in range(3):
            p, q = tri[i], tri[(i + 1) % 3]
            for z_plane in (z_lo, z_hi):
                hit = _clip_segment_xy_at_z(p, q, z_plane)
                if hit is not None:
                    pts.append(hit)
    return pts


def _railing_footprint_for_storey(
    index: dict[str, _MeshData],
    ifc,
    item,
    storey_gid: str,
    floor_elev_m: float,
) -> FurnitureFootprint | None:
    """Plan obstacle for one storey: only the railing mesh inside that walk band.

    Multi-storey stair guards are sliced per level — not cloned whole, not
    thickened — so Level 2 only sees the Level-2 portion of the rail.
    """
    verts, faces = _mesh_verts_faces(index, item)
    z_lo, z_hi = _walk_band_m(floor_elev_m)
    xy = _unique_xy(_mesh_xy_in_z_band(verts, faces, z_lo, z_hi))
    if len(xy) < 3:
        return None
    hull = _convex_hull(xy)
    if len(hull) < 3:
        return None
    if abs(_signed_area(hull)) < _MIN_RAILING_AREA_M2:
        return None
    return FurnitureFootprint(
        global_id=_gid(item),
        name=_name(item),
        storey_global_id=storey_gid,
        polygon=_to_points(hull),
        incomplete=False,
        method="ifc_mesh_xy_hull",
    )


def _railing_footprints(
    index: dict[str, _MeshData],
    ifc,
    item,
    storeys: list[StoreyFootprintMeta],
) -> list[FurnitureFootprint]:
    """One sliced railing footprint per storey whose walk band hits the mesh."""
    extent = _furniture_z_extent_m(index, ifc, item)
    out: list[FurnitureFootprint] = []
    seen: set[str] = set()
    for s in storeys:
        if s.elevation is None or s.global_id in seen:
            continue
        elev = float(s.elevation)
        if extent is not None and not _overlaps_walk_band(extent[0], extent[1], elev):
            continue
        fp = _railing_footprint_for_storey(index, ifc, item, s.global_id, elev)
        if fp is None:
            continue
        seen.add(s.global_id)
        out.append(fp)
    return out


def _occupancy_rings_from_faces(
    verts: list[tuple[float, float, float]],
    faces: list[tuple[int, int, int]],
    min_area: float,
) -> list[tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]]:
    """Boundary rings of a face subset, or [] if too thin to outline."""
    if len(faces) < 1:
        return []
    edges = _boundary_edges_xy(verts, faces)
    if len(edges) < 3:
        return []
    return _classify_occupancy_rings(_stitch_rings(edges), min_area, simplify_eps=0.01)


def _furniture_mesh_plan(
    verts: list[tuple[float, float, float]],
    faces: list[tuple[int, int, int]],
    *,
    min_area: float = _MIN_FURNITURE_AREA_M2,
) -> list[tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]] | None:
    """True plan occupancy: every horizontal-face ring, never a convex hull.

    Trapelo Abak cubicles are one mesh (desk + privacy screens). Each Z-slab
    is stitched and classified on its own so a desk is not punched out as a
    "hole" in a privacy-screen loop that merely overlaps it in XY. Sibling
    caps stay as separate solids; the chair well is empty space.

    Thin desk tops (~2–3 cm) cancel when top + underside land in the same
    0.1 m Z bucket (Floor 1 / Floor 3 Trapelo Abak vs Floor 2, which luckily
    straddled a rounding boundary). Use centimetre buckets, and also stitch
    upward-only / downward-only subsets per band so a merged bucket cannot
    erase the worksurface.
    """
    solids: list[tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]] = []
    # Centimetre buckets — decimetre grouping merges a desk top with its
    # underside and edge-counting then deletes every plan edge.
    for band in _horizontal_z_slabs(verts, faces, z_ndigits=2):
        upward = [f for f in band if _tri_normal(verts, f)[2] >= 0.0]
        downward = [f for f in band if _tri_normal(verts, f)[2] < 0.0]
        # Combined + per-sign: whichever pass still has unpaired boundary
        # edges yields the desk rectangle; duplicates drop in dedupe.
        for subset in (band, upward, downward):
            solids.extend(_occupancy_rings_from_faces(verts, subset, min_area))
    solids = _dedupe_occupancy_solids(solids)
    if solids:
        return solids
    # Chair/table meshes often tessellate into many sub-0.05 m² caps that
    # occupancy drops; the single-band outline is still a concave true shape,
    # not a convex hull of every vertex.
    outlined = outline_from_mesh_xy(verts, faces)
    if outlined is None:
        return None
    exterior, holes = outlined
    if abs(_signed_area(exterior)) < min_area or len(exterior) < 3:
        return None
    return [(exterior, holes)]


def _furniture_footprint(
    index: dict[str, _MeshData],
    ifc,
    item,
    storeys: list[StoreyFootprintMeta],
    *,
    min_area: float = _MIN_FURNITURE_AREA_M2,
    require_dimensions: bool = True,
    allow_hull: bool = False,
) -> FurnitureFootprint | None:
    """Plan obstacle from furniture (or railing): mesh occupancy rings, then
    optional placement bbox / hull.

    Furniture defaults: no whole-mesh hull; bbox only when OverallWidth+Depth
    exist. Railings pass ``allow_hull=True`` and a lower ``min_area`` so thin
    guardrails still block the navmesh.

    Items whose Z extent misses the storey's person-height walk band (ceiling
    fixtures, etc.) are dropped so they neither draw on the plan nor feed
    navmesh / storey-grid obstacles.
    """
    gid = _gid(item)
    name = _name(item)
    storey = _furniture_storey(index, ifc, item, storeys)
    if not _furniture_is_walk_obstacle(index, ifc, item, storeys, storey):
        return None

    verts, faces = _mesh_verts_faces(index, item)
    if verts and faces:
        solids = _furniture_mesh_plan(verts, faces, min_area=min_area)
        if solids:
            (exterior, holes), *rest = solids
            return FurnitureFootprint(
                global_id=gid,
                name=name,
                storey_global_id=storey,
                polygon=_to_points(exterior),
                holes=[_to_points(h) for h in holes],
                parts=[_to_points(ext) for ext, _ignored in rest],
                incomplete=False,
                method="ifc_mesh_xy_outline",
            )

    return _hull_or_bbox_footprint(
        gid,
        name,
        storey,
        _unique_xy((v[0], v[1]) for v in verts) if verts else _mesh_xy_points(index, item),
        item,
        FurnitureFootprint,
        min_area=min_area,
        require_dimensions=require_dimensions,
        allow_hull=allow_hull,
        unit_scale=_unit_scale(ifc),
    )


def build_footprints(model_id: str, ifc_file_path: str) -> FootprintsDocument:
    """
    Derive footprints for spaces, doors, openings, stairs, walls, furniture,
    and railings (railings fold into the furniture obstacle list) used by
    connectivity / plan overlay / strip heal / navmesh.

    Element lists are gathered *before* any geometry is touched so that
    _build_mesh_index can tessellate every element this function will need
    in one shared, deduplicated pass (see its docstring) instead of each
    per-category loop below independently re-tessellating as it goes.
    """
    ifc = ifcopenshell.open(ifc_file_path)

    storeys: list[StoreyFootprintMeta] = []
    for storey in ifc.by_type("IfcBuildingStorey"):
        storeys.append(
            StoreyFootprintMeta(
                global_id=_gid(storey),
                name=_name(storey),
                # Prefer placement Z over Elevation (see storey_elevation_metres).
                elevation=storey_elevation_metres(ifc, storey),
            )
        )

    space_elements = [s for s in ifc.by_type("IfcSpace") if _gid(s)]
    door_elements = [d for d in ifc.by_type("IfcDoor") if _gid(d)]
    opening_elements = [o for o in ifc.by_type("IfcOpeningElement") if _gid(o)]

    aggregated_parts = _index_aggregated_parts(ifc)
    stair_elements = [s for s in ifc.by_type("IfcStair") if _gid(s)]
    stair_part_elements = [part for stair in stair_elements for part in aggregated_parts.get(stair, ())]
    # Flights exported under a proxy (not under IfcStair) still need a mesh
    # so the landing/kerb can borrow their centreline.
    flight_assemblies = _flight_assemblies(ifc, aggregated_parts)
    flight_elements = [el for _parent, flights in flight_assemblies for el in flights]

    seen_wall: set[str] = set()
    wall_elements = []
    for wall in list(ifc.by_type("IfcWall")) + list(ifc.by_type("IfcWallStandardCase")):
        gid = _gid(wall)
        if not gid or gid in seen_wall:
            continue
        seen_wall.add(gid)
        wall_elements.append(wall)

    # IfcFurniture (IFC4+) is a subtype of IfcFurnishingElement, so this one
    # query already covers both schema versions without needing a separate,
    # schema-conditional IfcFurniture lookup.
    seen_furniture: set[str] = set()
    furniture_elements = []
    for item in ifc.by_type("IfcFurnishingElement"):
        gid = _gid(item)
        if not gid or gid in seen_furniture:
            continue
        seen_furniture.add(gid)
        furniture_elements.append(item)

    # Guardrails / balustrades — same nav obstacles as furniture so routes
    # cannot cut through a railing into a stair void or balcony edge.
    seen_railing: set[str] = set()
    railing_elements = []
    for item in ifc.by_type("IfcRailing"):
        gid = _gid(item)
        if not gid or gid in seen_railing:
            continue
        seen_railing.add(gid)
        railing_elements.append(item)

    mesh_index = _build_mesh_index(
        ifc,
        [
            *space_elements,
            *door_elements,
            *opening_elements,
            *stair_elements,
            *stair_part_elements,
            *flight_elements,
            *wall_elements,
            *furniture_elements,
            *railing_elements,
        ],
    )

    spaces = [_space_footprint(mesh_index, ifc, space) for space in space_elements]
    doors = [_door_portal(mesh_index, ifc, door) for door in door_elements]

    host_by_opening = _index_opening_hosts(ifc)
    fills_by_opening = _index_opening_fills(ifc)
    openings = [
        _opening_portal(mesh_index, ifc, opening, host_by_opening, fills_by_opening)
        for opening in opening_elements
    ]

    stairs = [_stair_footprint(mesh_index, ifc, stair, aggregated_parts) for stair in stair_elements]
    assembly_walks: list[tuple] = []
    for parent, flights in flight_assemblies:
        path, method = _walk_path_from_flights(mesh_index, flights)
        if len(path) < 2:
            continue
        assembly_walks.append(
            (
                _storey_gid(ifc, parent),
                (sum(p.x for p in path) / len(path), sum(p.y for p in path) / len(path)),
                min(p.z for p in path),
                max(p.z for p in path),
                path,
                method,
            )
        )
    floor_z: dict[str, float] = {}
    for stair_el in stair_elements:
        gid = _gid(stair_el)
        if not gid:
            continue
        verts, _faces = _mesh_verts_faces(mesh_index, stair_el)
        if verts:
            # Top of the landing or kerb. A kerb mesh can dip a metre below
            # the flight, and the flight we want is the one that leaves this floor.
            floor_z[gid] = max(v[2] for v in verts)
            continue
        placed = _placement_z(stair_el)
        if placed is None:
            continue
        placed_m = length_to_metres(ifc, placed)
        if placed_m is not None:
            floor_z[gid] = float(placed_m)
    stairs = graft_flight_assembly_walks(stairs, assembly_walks, floor_z)
    walls = [_wall_footprint(mesh_index, ifc, wall) for wall in wall_elements]

    furniture: list[FurnitureFootprint] = []
    for item in furniture_elements:
        footprint = _furniture_footprint(mesh_index, ifc, item, storeys)
        if footprint is not None:
            furniture.append(footprint)
    for item in railing_elements:
        furniture.extend(_railing_footprints(mesh_index, ifc, item, storeys))

    return FootprintsDocument(
        model_id=model_id,
        storeys=storeys,
        spaces=spaces,
        doors=doors,
        openings=openings,
        stairs=stairs,
        walls=walls,
        furniture=furniture,
    )
