"""
Derive a smooth bottom→top walking line for an IfcStair from its tessellated mesh.

Used when the IFC has no authored WalkingLine/Axis. Each stage is a small
function so synthetic stair meshes can drive it in tests:

1. Merge triangles into planar faces (normals within 2°, plane offset 5 mm,
   edge-adjacent) so a tread split into many triangles is one face.
2. Classify faces: treads (up-facing), riser candidates (vertical, one riser
   high), landings (treads much larger than the median tread).
3. Pair each riser with the tread below and the tread above. That gives an
   explicit step order, so a U-stair's two arms are never mixed even when
   they overlap in plan. Stairs without riser faces (open risers) chain
   treads by height step + plan adjacency instead.
4. One waypoint per step on the nosing edge, at the middle of the step width
   (or WalkingLineOffset from the inner side of winders when authored).
5. Join flights across landings: L corner, U mid-depth, else a Bézier.
6. Fillet corners, centripetal Catmull–Rom in plan, resample at 5 cm, lightly
   smooth Z.
7. Validate. Callers fall back to the slice heuristic when this returns None.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import math

import numpy as np

Vec3 = tuple[float, float, float]
MeshPart = tuple[list[Vec3], list[tuple[int, int, int]]]

_KEY_M = 0.001
_MERGE_COS = math.cos(math.radians(2.0))
_MERGE_DRIFT_COS = math.cos(math.radians(5.0))
_MERGE_OFFSET_M = 0.005
_TREAD_NZ = 0.95
_RISER_NZ = 0.10
_MIN_TREAD_AREA_M2 = 0.02
_MIN_TREAD_AREA_RATIO = 0.4
_STACKED_TREAD_DZ_M = 0.08
_RISER_MIN_M = 0.10
_RISER_MAX_M = 0.25
_MIN_RISER_WIDTH_M = 0.25
_RISER_TREAD_OVERLAP = 0.6
_LANDING_AREA_RATIO = 2.5
_EDGE_TOL_M = 0.06
# Tread Z relative to the riser edge it meets: finish layers / nosing slabs
# put the walking surface up to ~8 cm above the riser's top or bottom edge.
_RISER_Z_BELOW_M = 0.02
_RISER_Z_ABOVE_M = 0.08
_DEFAULT_TREAD_M = 0.28
_TREAD_CLAMP_M = (0.15, 0.45)
_TREAD_GAP_M = 0.15
_TIED_GAP_M = 0.01
_TIED_RISE_M = 0.03
_FILLET_R_M = 0.3
_FILLET_MIN_TURN_DEG = 35.0
_RESAMPLE_M = 0.05
_Z_SMOOTH_WINDOW = 5
_FOOTPRINT_TOL_M = 0.15
_MAX_TURN_DEG = 60.0
_LANDING_TURN_DEG = 45.0
_MIN_LANDING_DEPTH_M = 0.3
_RISER_STD_MAX_M = 0.015
_MIN_STEPS = 2
# Revit writes near-zero WalkingLineOffset values; below this the walkline stays mid-width.
_MIN_WALKING_OFFSET_M = 0.15


@dataclass
class PlanarFace:
    normal: np.ndarray
    area: float
    centroid: np.ndarray
    z_min: float
    z_max: float
    segs: np.ndarray  # (k, 2, 3) boundary segments

    @property
    def z(self) -> float:
        return float(self.centroid[2])

    @property
    def segs_xy(self) -> np.ndarray:
        return self.segs[:, :, :2]


@dataclass
class StairHints:
    """Pset_StairCommon / Pset_StairFlightCommon values, in metres."""

    riser_height: float | None = None
    tread_length: float | None = None
    n_risers: int | None = None
    walking_line_offset: float | None = None


@dataclass
class Riser:
    face: PlanarFace
    climb: np.ndarray  # unit XY, uphill
    along: np.ndarray  # unit XY along the riser width
    top: np.ndarray  # (2, 2) XY endpoints
    bottom: np.ndarray  # (2, 2)
    z_top: float
    z_bot: float
    lo: int | None = None
    up: int | None = None

    @property
    def height(self) -> float:
        return self.z_top - self.z_bot


@dataclass
class TreadLink:
    """A step between two treads with no riser face (e.g. onto a landing slab)."""

    lo: int
    up: int


@dataclass
class Step:
    w: np.ndarray  # nosing waypoint (x, y, z)
    t: np.ndarray  # unit XY climb direction
    base: np.ndarray  # where the climb leaves the lower level (x, y, z)
    lo: int | None
    up: int | None
    ends: np.ndarray  # (2, 2) nosing endpoints, [left, right] of t
    join_before: bool = False  # chain gap: flights meet without a landing face


@dataclass
class WalklineResult:
    points: list[Vec3]
    method: str  # "riser" | "tread_only"
    warnings: list[str] = field(default_factory=list)
    debug: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# 1. planar faces


def merge_planar_faces(parts: list[MeshPart]) -> list[PlanarFace]:
    verts: list[Vec3] = []
    faces: list[tuple[int, int, int]] = []
    for v, f in parts:
        if not v or not f:
            continue
        base = len(verts)
        verts.extend(v)
        faces.extend((a + base, b + base, c + base) for a, b, c in f)
    if not faces:
        return []

    V = np.asarray(verts, dtype=float)
    F = np.asarray(faces, dtype=np.int64)
    keys = np.round(V / _KEY_M).astype(np.int64)
    uniq, kid = np.unique(keys, axis=0, return_inverse=True)
    kid = kid.reshape(-1)
    coords = uniq.astype(float) * _KEY_M
    KF = kid[F]

    srt = np.sort(KF, axis=1)
    ok = (srt[:, 0] != srt[:, 1]) & (srt[:, 1] != srt[:, 2])
    ok_idx = np.nonzero(ok)[0]
    if len(ok_idx) == 0:
        return []
    _, first = np.unique(srt[ok_idx], axis=0, return_index=True)
    sel = ok_idx[np.sort(first)]
    KF = KF[sel]

    A, B, C = coords[KF[:, 0]], coords[KF[:, 1]], coords[KF[:, 2]]
    cr = np.cross(B - A, C - A)
    dbl = np.linalg.norm(cr, axis=1)
    good = dbl > 2e-8
    KF, A, B, C, cr, dbl = KF[good], A[good], B[good], C[good], cr[good], dbl[good]
    m = len(KF)
    if m == 0:
        return []
    normals = cr / dbl[:, None]
    areas = 0.5 * dbl
    cents = (A + B + C) / 3.0
    offsets = np.einsum("ij,ij->i", normals, cents)

    parent = list(range(m))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    edge_tris: dict[tuple[int, int], list[int]] = {}
    for t in range(m):
        a, b, c = (int(x) for x in KF[t])
        for e in ((a, b), (b, c), (c, a)):
            key = (e[0], e[1]) if e[0] < e[1] else (e[1], e[0])
            edge_tris.setdefault(key, []).append(t)

    for tris in edge_tris.values():
        if len(tris) < 2:
            continue
        for i_pos in range(len(tris)):
            for j_pos in range(i_pos + 1, len(tris)):
                i, j = tris[i_pos], tris[j_pos]
                if float(normals[i] @ normals[j]) < _MERGE_COS:
                    continue
                if abs(float(normals[i] @ cents[j]) - offsets[i]) > _MERGE_OFFSET_M:
                    continue
                ri, rj = find(i), find(j)
                if ri == rj:
                    continue
                if float(normals[ri] @ normals[rj]) < _MERGE_DRIFT_COS:
                    continue
                parent[rj] = ri

    groups: dict[int, list[int]] = {}
    for t in range(m):
        groups.setdefault(find(t), []).append(t)

    out: list[PlanarFace] = []
    for tris in groups.values():
        idx = np.asarray(tris)
        a_sum = float(areas[idx].sum())
        n = (normals[idx] * areas[idx][:, None]).sum(axis=0)
        n_len = float(np.linalg.norm(n))
        if n_len <= 0 or a_sum <= 0:
            continue
        n /= n_len
        cen = (cents[idx] * areas[idx][:, None]).sum(axis=0) / a_sum
        count: dict[tuple[int, int], int] = {}
        for t in tris:
            a, b, c = (int(x) for x in KF[t])
            for e in ((a, b), (b, c), (c, a)):
                key = (e[0], e[1]) if e[0] < e[1] else (e[1], e[0])
                count[key] = count.get(key, 0) + 1
        bnd = [k for k, c in count.items() if c == 1]
        segs = (
            np.stack([coords[[k[0] for k in bnd]], coords[[k[1] for k in bnd]]], axis=1)
            if bnd
            else np.zeros((0, 2, 3))
        )
        vz = coords[np.unique(KF[idx].reshape(-1)), 2]
        out.append(PlanarFace(n, a_sum, cen, float(vz.min()), float(vz.max()), segs))
    return out


# ---------------------------------------------------------------------------
# plan geometry helpers


def _unit(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-12 else v * 0.0


def _point_seg_dist(p: np.ndarray, segs: np.ndarray) -> np.ndarray:
    a, b = segs[:, 0, :], segs[:, 1, :]
    ab = b - a
    den = np.einsum("ij,ij->i", ab, ab)
    den = np.where(den < 1e-18, 1e-18, den)
    t = np.clip(np.einsum("ij,ij->i", p - a, ab) / den, 0.0, 1.0)
    proj = a + ab * t[:, None]
    return np.linalg.norm(proj - p, axis=1)


def _inside(p: np.ndarray, segs_xy: np.ndarray) -> bool:
    if len(segs_xy) == 0:
        return False
    a, b = segs_xy[:, 0, :], segs_xy[:, 1, :]
    cond = (a[:, 1] > p[1]) != (b[:, 1] > p[1])
    if not cond.any():
        return False
    a, b = a[cond], b[cond]
    xint = a[:, 0] + (p[1] - a[:, 1]) * (b[:, 0] - a[:, 0]) / (b[:, 1] - a[:, 1])
    return int((xint > p[0]).sum()) % 2 == 1


def _dist_to_face(p: np.ndarray, segs_xy: np.ndarray) -> float:
    if len(segs_xy) == 0:
        return math.inf
    if _inside(p, segs_xy):
        return 0.0
    return float(_point_seg_dist(p, segs_xy).min())


def _face_gap(a: np.ndarray, b: np.ndarray) -> float:
    """Approximate plan gap between two faces' boundaries (0 when overlapping)."""
    if len(a) == 0 or len(b) == 0:
        return math.inf
    best = math.inf
    for src, dst in ((a, b), (b, a)):
        pts = np.concatenate([src[:, 0, :], 0.5 * (src[:, 0, :] + src[:, 1, :])])
        for p in pts:
            d = _dist_to_face(p, dst)
            if d < best:
                best = d
                if best == 0.0:
                    return 0.0
    return best


def _ray_exit(p: np.ndarray, d: np.ndarray, segs_xy: np.ndarray) -> float | None:
    """Distance along unit ``d`` from ``p`` to the nearest boundary crossing."""
    best: float | None = None
    for a, b in segs_xy:
        e = b - a
        den = d[0] * (-e[1]) - d[1] * (-e[0])
        if abs(den) < 1e-12:
            continue
        r = a - p
        s = (r[0] * (-e[1]) - r[1] * (-e[0])) / den
        u = (d[0] * r[1] - d[1] * r[0]) / den
        if s > 0.01 and -1e-9 <= u <= 1 + 1e-9 and (best is None or s < best):
            best = s
    return best


def _point_in_ring(p: tuple[float, float], ring: list[tuple[float, float]]) -> bool:
    inside = False
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        if (y1 > p[1]) != (y2 > p[1]):
            if p[0] < x1 + (p[1] - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
    return inside


def _dist_to_ring(p: tuple[float, float], ring: list[tuple[float, float]]) -> float:
    if _point_in_ring(p, ring):
        return 0.0
    segs = np.array([[ring[i], ring[(i + 1) % len(ring)]] for i in range(len(ring))], dtype=float)
    return float(_point_seg_dist(np.asarray(p, dtype=float), segs).min())


# ---------------------------------------------------------------------------
# 2. classification


def _tread_indices(faces: list[PlanarFace]) -> tuple[list[int], dict[int, int]]:
    """Up-facing walkable faces, plus ``alias`` mapping covered faces to the face on top.

    Drops post / baluster caps (much smaller than a typical tread). Where a
    finish layer sits a few cm over the structural tread, both faces are
    returned (risers may meet either) but ``alias`` maps the lower one to
    the finish face so step chains only see the walking surface.
    """
    up = [
        i
        for i, f in enumerate(faces)
        if f.normal[2] > _TREAD_NZ and f.area >= _MIN_TREAD_AREA_M2 and len(f.segs)
    ]
    if len(up) >= 3:
        med = float(np.median([faces[i].area for i in up]))
        up = [i for i in up if faces[i].area >= _MIN_TREAD_AREA_RATIO * med]
    alias: dict[int, int] = {}
    for i in up:
        f = faces[i]
        over = [
            j
            for j in up
            if 0 < faces[j].z - f.z <= _STACKED_TREAD_DZ_M
            and _inside(f.centroid[:2], faces[j].segs_xy)
            and faces[j].area >= 0.7 * f.area
        ]
        if over:
            alias[i] = max(over, key=lambda j: faces[j].z)
    for i in list(alias):
        seen = {i}
        while alias[i] in alias and alias[i] not in seen:
            seen.add(alias[i])
            alias[i] = alias[alias[i]]
    return up, alias


def _landing_set(faces: list[PlanarFace], treads: list[int]) -> set[int]:
    if len(treads) < 3:
        return set()
    med = float(np.median([faces[i].area for i in treads]))
    return {i for i in treads if faces[i].area > _LANDING_AREA_RATIO * med}


def _riser_range(hints: StairHints) -> tuple[float, float]:
    lo, hi = _RISER_MIN_M, _RISER_MAX_M
    if hints.riser_height and 0.05 < hints.riser_height < 0.4:
        lo = min(lo, 0.7 * hints.riser_height)
        hi = max(hi, 1.3 * hints.riser_height)
    return lo, hi


def _riser_candidate(face: PlanarFace, h_range: tuple[float, float]) -> Riser | None:
    if abs(face.normal[2]) >= _RISER_NZ or len(face.segs) == 0:
        return None
    h = face.z_max - face.z_min
    if not (h_range[0] <= h <= h_range[1]):
        return None
    nh = _unit(face.normal[:2].copy())
    along = np.array([-nh[1], nh[0]])
    pts = face.segs.reshape(-1, 3)
    top = pts[pts[:, 2] >= face.z_max - 0.01]
    bot = pts[pts[:, 2] <= face.z_min + 0.01]
    if len(top) == 0 or len(bot) == 0:
        return None

    def span(sel: np.ndarray) -> np.ndarray:
        s = sel[:, :2] @ along
        off = float((sel[:, :2] @ nh).mean())
        return np.array([along * s.min() + nh * off, along * s.max() + nh * off])

    top_seg, bot_seg = span(top), span(bot)
    if np.linalg.norm(top_seg[1] - top_seg[0]) < _MIN_RISER_WIDTH_M:
        return None
    return Riser(face, -nh, along, top_seg, bot_seg, face.z_max, face.z_min)


def _attach_riser(
    r: Riser,
    faces: list[PlanarFace],
    treads: list[int],
    z_floor: float,
    z_ceil: float,
) -> Riser | None:
    """Find the tread under the riser's bottom edge and over its top edge.

    The riser's outward normal should face the lower tread, but some
    exporters flip winding, so both orientations are tried.
    """
    top_mid = r.top.mean(axis=0)
    bot_mid = r.bottom.mean(axis=0)
    rc = r.face.centroid[:2]
    nh = -r.climb
    s_r = r.top @ r.along
    r_lo, r_hi = float(s_r.min()), float(s_r.max())

    def overlaps(f: PlanarFace) -> bool:
        """The tread spans most of the riser width (rejects slab edges / step sides)."""
        s = f.segs_xy.reshape(-1, 2) @ r.along
        ov = min(r_hi, float(s.max())) - max(r_lo, float(s.min()))
        return ov >= _RISER_TREAD_OVERLAP * (r_hi - r_lo)

    best: tuple[int, Riser] | None = None
    for sign in (1.0, -1.0):
        down = nh * sign
        lo_pick: tuple[float, int] | None = None
        up_pick: tuple[float, int] | None = None
        for i in treads:
            f = faces[i]
            side = float((f.centroid[:2] - rc) @ down)
            if -_RISER_Z_BELOW_M <= f.z - r.z_bot <= _RISER_Z_ABOVE_M and side > 0:
                d = _dist_to_face(bot_mid, f.segs_xy)
                if d <= _EDGE_TOL_M and (lo_pick is None or d < lo_pick[0]) and overlaps(f):
                    lo_pick = (d, i)
            dz = f.z - r.z_top
            if -_RISER_Z_BELOW_M <= dz <= _RISER_Z_ABOVE_M and side < 0:
                d = _dist_to_face(top_mid, f.segs_xy)
                if d <= _EDGE_TOL_M and (up_pick is None or d < up_pick[0]) and overlaps(f):
                    up_pick = (d, i)
        lo = lo_pick[1] if lo_pick else None
        up = up_pick[1] if up_pick else None
        if lo is None and up is None:
            continue
        if lo is None and r.z_bot > z_floor - 0.05:
            continue
        if up is None and r.z_top < z_ceil + 0.05:
            continue
        score = (lo is not None) + (up is not None)
        if best is None or score > best[0]:
            best = (
                score,
                Riser(r.face, -down, r.along, r.top, r.bottom, r.z_top, r.z_bot, lo, up),
            )
    return best[1] if best else None


# ---------------------------------------------------------------------------
# 3. step chains


def _riser_chains(risers: list[Riser]) -> list[list[Riser]]:
    def rank(r: Riser) -> tuple[int, float]:
        return ((r.lo is not None) + (r.up is not None), -abs(r.height))

    by_lo: dict[int, Riser] = {}
    by_up: dict[int, Riser] = {}
    for r in sorted(risers, key=rank, reverse=True):
        if r.lo is None:
            continue
        if r.lo in by_lo or (r.up is not None and r.up in by_up):
            continue
        by_lo[r.lo] = r
        if r.up is not None:
            by_up[r.up] = r
    # Floor risers: several faces can rise from the floor onto the first tread
    # (the real riser and the first step's sides); keep the one aligned with
    # the climb that continues from that tread.
    for r in risers:
        if r.lo is not None or r.up is None:
            continue
        nxt = by_lo.get(r.up)
        align = float(r.climb @ nxt.climb) if nxt is not None else 0.0
        cur = by_up.get(r.up)
        if cur is None:
            by_up[r.up] = r
        elif cur.lo is None:
            cur_align = float(cur.climb @ nxt.climb) if nxt is not None else 0.0
            if align > cur_align:
                by_up[r.up] = r
    kept = {id(r): r for r in list(by_lo.values()) + list(by_up.values())}.values()

    chains: list[list[Riser]] = []
    used: set[int] = set()
    starts = [r for r in kept if r.lo is None or r.lo not in by_up]
    for s in sorted(starts, key=lambda r: r.z_bot):
        if id(s) in used:
            continue
        chain = [s]
        used.add(id(s))
        cur = s
        while cur.up is not None and cur.up in by_lo:
            nxt = by_lo[cur.up]
            if id(nxt) in used:
                break
            chain.append(nxt)
            used.add(id(nxt))
            cur = nxt
        chains.append(chain)
    return chains


def _join_tread_chains(
    chains: list[list[int]], faces: list[PlanarFace], h: float
) -> list[tuple[list[int], list[int]]]:
    """Stitch tread chains end→start.

    A chain may end on a tread at landing height that only touches the
    landing (same level, no step between them), or stop where a landing is
    missing from the mesh (next chain starts a few risers up, nearby). The
    latter are recorded in ``join_indices`` so the flights meet via a corner.
    """
    pending = sorted(chains, key=lambda c: faces[c[0]].z)
    out: list[tuple[list[int], list[int]]] = []
    used = [False] * len(pending)
    for i, c in enumerate(pending):
        if used[i]:
            continue
        used[i] = True
        items = list(c)
        joins: list[int] = []
        while True:
            end = faces[items[-1]]
            pick: tuple[float, int, bool] | None = None
            for j, d in enumerate(pending):
                if used[j]:
                    continue
                start = faces[d[0]]
                dz = start.z - end.z
                if abs(dz) <= 0.05 or 0.5 * h <= dz <= 1.6 * h:
                    gap = _face_gap(end.segs_xy, start.segs_xy)
                    if gap <= _TREAD_GAP_M:
                        key = (gap, j, False)
                    elif abs(dz) <= 0.05:
                        # Both flights stop at the same level with the
                        # landing slab left out of the mesh.
                        dist = float(np.linalg.norm(start.centroid[:2] - end.centroid[:2]))
                        if dist >= 4.0:
                            continue
                        key = (10.0 + dist, j, True)
                    else:
                        continue
                elif 0.5 * h < dz <= 2.6 * h:
                    dist = float(np.linalg.norm(start.centroid[:2] - end.centroid[:2]))
                    if dist >= 4.0:
                        continue
                    key = (10.0 + dist, j, True)
                else:
                    continue
                if pick is None or key[0] < pick[0]:
                    pick = key
            if pick is None:
                break
            _, j, is_join = pick
            used[j] = True
            if is_join:
                joins.append(len(items))
            items.extend(pending[j])
        out.append((items, joins))
    return out


def _nosing(
    f: PlanarFace | None, line_pt: np.ndarray, along: np.ndarray, normal: np.ndarray,
    s_lo: float, s_hi: float,
) -> np.ndarray:
    """Nosing edge of a tread near the line ``line_pt + s*along`` (clipped to the riser width)."""
    fallback = np.array([along * s_lo + normal * float(line_pt @ normal), along * s_hi + normal * float(line_pt @ normal)])
    if f is None or len(f.segs) == 0:
        return fallback
    segs = f.segs_xy
    d = segs[:, 1, :] - segs[:, 0, :]
    ln = np.linalg.norm(d, axis=1)
    ok = ln > 1e-6
    if not ok.any():
        return fallback
    segs, d, ln = segs[ok], d[ok], ln[ok]
    parallel = np.abs((d / ln[:, None]) @ along) >= 0.95
    mids = 0.5 * (segs[:, 0, :] + segs[:, 1, :])
    off = mids @ normal - float(line_pt @ normal)
    near = parallel & (np.abs(off) <= _EDGE_TOL_M)
    if not near.any():
        return fallback
    s_vals = np.concatenate([segs[near, 0, :] @ along, segs[near, 1, :] @ along])
    lo = max(float(s_vals.min()), s_lo - 0.05)
    hi = min(float(s_vals.max()), s_hi + 0.05)
    if hi - lo < 0.1:
        return fallback
    o = float(np.average(mids[near] @ normal, weights=ln[near]))
    return np.array([along * lo + normal * o, along * hi + normal * o])


def _ordered_ends(seg: np.ndarray, t: np.ndarray) -> np.ndarray:
    left = np.array([-t[1], t[0]])
    mid = seg.mean(axis=0)
    return seg if float((seg[0] - mid) @ left) >= 0 else seg[::-1]


def _tread_graph(faces: list[PlanarFace], treads: list[int], h: float) -> dict[int, list[int]]:
    """Tread → treads one riser higher that touch it in plan."""
    order = sorted(treads, key=lambda i: faces[i].z)
    out: dict[int, list[int]] = {i: [] for i in order}
    for a_pos, a in enumerate(order):
        for b in order[a_pos + 1:]:
            dz = faces[b].z - faces[a].z
            if dz < 0.5 * h:
                continue
            if dz > 1.6 * h:
                break
            if _face_gap(faces[a].segs_xy, faces[b].segs_xy) <= _TREAD_GAP_M:
                out[a].append(b)
    return out


def _tread_path(graph: dict[int, list[int]], src: int, dst: int, max_hops: int = 3) -> list[int] | None:
    frontier = [[src]]
    for _ in range(max_hops):
        nxt = []
        for path in frontier:
            for b in graph.get(path[-1], ()):
                if b == dst:
                    return path + [b]
                if b not in path:
                    nxt.append(path + [b])
        frontier = nxt
    return None


def _bridge_riser_chains(
    chains: list[list[Riser]], faces: list[PlanarFace], treads: list[int], h: float
) -> list[tuple[list, list[int]]]:
    """Stitch riser chains end→start, bridging missing risers via tread adjacency.

    Revit flights often end in a taller solid face where they meet a landing
    slab, so the step onto / off the landing has no riser-height face. The
    tread graph still links last tread → landing → first tread above it.
    Chains whose ends share a level with no face between them (risers onto a
    landing that is not in the mesh) join with ``join_before``.
    """
    graph = _tread_graph(faces, treads, h)
    pending = sorted(chains, key=lambda c: c[0].z_bot)
    used = [False] * len(pending)
    out: list[tuple[list, list[int]]] = []
    for i, c in enumerate(pending):
        if used[i]:
            continue
        used[i] = True
        items: list = list(c)
        joins: list[int] = []
        while True:
            last = items[-1]
            pick: tuple[float, int, list[TreadLink], bool] | None = None
            for j, d in enumerate(pending):
                if used[j]:
                    continue
                first = d[0]
                if last.up is not None and first.lo is not None:
                    path = _tread_path(graph, last.up, first.lo)
                    if path is not None:
                        links = [TreadLink(a, b) for a, b in zip(path, path[1:])]
                        key = (len(links), j, links, False)
                    else:
                        # Landing not in the mesh: next flight starts a few risers up, nearby.
                        dz = faces[first.lo].z - faces[last.up].z
                        dist = float(np.linalg.norm(first.bottom.mean(axis=0) - last.top.mean(axis=0)))
                        if not (0.5 * h <= dz <= 3.2 * h) or dist >= 4.0:
                            continue
                        key = (20.0 + dist, j, [], True)
                elif last.up is None and first.lo is None and abs(first.z_bot - last.z_top) <= 0.05:
                    gap = float(np.linalg.norm(first.bottom.mean(axis=0) - last.top.mean(axis=0)))
                    if gap >= 4.0:
                        continue
                    key = (10.0 + gap, j, [], True)
                else:
                    continue
                if pick is None or key[0] < pick[0]:
                    pick = key
            if pick is None:
                break
            _, j, links, is_join = pick
            used[j] = True
            items.extend(links)
            if is_join:
                joins.append(len(items))
            items.extend(pending[j])
        out.append((items, joins))
    return out


def _steps_from_risers(
    chain: list, joins: list[int], faces: list[PlanarFace], landings: set[int], h: float
) -> list[Step]:
    """Steps for a stitched chain of ``Riser`` and ``TreadLink`` items."""
    climbs = [it.climb if isinstance(it, Riser) else None for it in chain]

    def link_dir(k: int, lo: int) -> np.ndarray:
        order = (range(k + 1, len(chain)), range(k - 1, -1, -1))
        if lo not in landings:
            order = order[::-1]
        for rng in order:
            for q in rng:
                if climbs[q] is not None:
                    return climbs[q]
        return np.array([1.0, 0.0])

    steps: list[Step] = []
    for k, r in enumerate(chain):
        flight_start = k == 0 or k in joins
        if flight_start and isinstance(r, Riser) and r.lo is not None and r.lo not in landings:
            # The flight's first tread has no riser below it in the chain; give
            # it its own nosing so the climb starts at that step, not one later.
            f = faces[r.lo]
            seg = _tread_front(f, r.climb)
            if seg is not None:
                ends = _ordered_ends(seg, r.climb)
                mid = ends.mean(axis=0)
                steps.append(
                    Step(
                        np.array([mid[0], mid[1], f.z]), r.climb, np.array([mid[0], mid[1], f.z - h]),
                        None, r.lo, ends, k in joins,
                    )
                )
                if k in joins:
                    joins = [j for j in joins if j != k]
        if isinstance(r, TreadLink):
            t = link_dir(k, r.lo)
            f = faces[r.up]
            seg = _tread_front(f, t)
            if seg is None:
                continue
            if r.up in landings and steps:
                seg = _clip_to_previous(seg, t, steps[-1])
            ends = _ordered_ends(seg, t)
            mid = ends.mean(axis=0)
            steps.append(
                Step(np.array([mid[0], mid[1], f.z]), t, np.array([mid[0], mid[1], faces[r.lo].z]), r.lo, r.up, ends, k in joins)
            )
            continue
        s = r.top @ r.along
        up_face = faces[r.up] if r.up is not None else None
        seg = _nosing(up_face, r.top.mean(axis=0), r.along, -r.climb, float(s.min()), float(s.max()))
        ends = _ordered_ends(seg, r.climb)
        mid = ends.mean(axis=0)
        z = up_face.z if up_face is not None else r.z_top
        base = np.array([*r.bottom.mean(axis=0), r.z_bot])
        steps.append(Step(np.array([mid[0], mid[1], z]), r.climb, base, r.lo, r.up, ends, k in joins))
    return steps


def _tread_front(f: PlanarFace, t: np.ndarray) -> np.ndarray | None:
    segs = f.segs_xy
    d = segs[:, 1, :] - segs[:, 0, :]
    ln = np.linalg.norm(d, axis=1)
    ok = ln > 1e-6
    if not ok.any():
        return None
    segs, d, ln = segs[ok], d[ok], ln[ok]
    c = f.centroid[:2]
    mids = 0.5 * (segs[:, 0, :] + segs[:, 1, :])
    fwd = (mids - c) @ t
    across = np.abs((d / ln[:, None]) @ t) <= 0.35
    cand = across & (fwd < 0)
    if not cand.any():
        return None
    front = float(fwd[cand].min())
    near = cand & (fwd <= front + 0.03)
    along = np.array([-t[1], t[0]])
    s_vals = np.concatenate([segs[near, 0, :] @ along, segs[near, 1, :] @ along])
    o = float(np.average(mids[near] @ t, weights=ln[near]))
    return np.array([along * s_vals.min() + t * o, along * s_vals.max() + t * o])


def _clip_to_previous(seg: np.ndarray, t: np.ndarray, prev: Step) -> np.ndarray:
    """Clip a landing's front edge to the width of the flight arriving on it."""
    along = np.array([-t[1], t[0]])
    s_prev = prev.ends @ along
    s_seg = seg @ along
    lo = max(float(s_seg.min()), float(s_prev.min()) - 0.05)
    hi = min(float(s_seg.max()), float(s_prev.max()) + 0.05)
    if hi - lo <= 0.1:
        return seg
    o = float(seg.mean(axis=0) @ t)
    return np.array([along * lo + t * o, along * hi + t * o])


def _tread_chains(faces: list[PlanarFace], treads: list[int], h: float) -> list[list[int]]:
    order = sorted(treads, key=lambda i: faces[i].z)
    best_up: dict[int, tuple[float, float, int]] = {}
    for a_pos, a in enumerate(order):
        fa = faces[a]
        pick: tuple[float, float, int] | None = None
        for b in order[a_pos + 1:]:
            fb = faces[b]
            dz = fb.z - fa.z
            if dz < 0.5 * h:
                continue
            if dz > 1.6 * h:
                break
            gap = _face_gap(fa.segs_xy, fb.segs_xy)
            if gap > _TREAD_GAP_M:
                continue
            key = (gap, abs(dz - h), b)
            if pick is None or key[:2] < pick[:2]:
                pick = key
        if pick is not None:
            best_up[a] = pick
    # Several faces can touch the same landing equally well. The one a full
    # riser below it is the flight; a stray cap a few cm under it is not.
    by_up: dict[int, tuple[float, float, int]] = {}
    for a, (gap, rise_err, b) in best_up.items():
        prev = by_up.get(b)
        if prev is None:
            by_up[b] = (gap, rise_err, a)
            continue
        p_gap, p_err, _ = prev
        if abs(gap - p_gap) <= _TIED_GAP_M:
            better = rise_err < p_err - _TIED_RISE_M
        else:
            better = gap < p_gap
        if better:
            by_up[b] = (gap, rise_err, a)
    nxt = {a: b for b, (_, _, a) in by_up.items()}
    has_prev = set(nxt.values())
    chains: list[list[int]] = []
    for a in order:
        if a in has_prev:
            continue
        chain = [a]
        while chain[-1] in nxt and len(chain) <= len(order):
            chain.append(nxt[chain[-1]])
        chains.append(chain)
    return chains


def _steps_from_treads(
    chain: list[int], joins: list[int], faces: list[PlanarFace], h: float, landings: set[int]
) -> list[Step]:
    """One step per tread; climb direction from neighbouring tread centroids.

    Landing centroids sit mid-landing, so pairs touching a landing borrow the
    direction of the adjacent ordinary pair instead.
    """
    n = len(chain)
    pair: list[np.ndarray | None] = [None] * n  # pair[k]: chain[k-1] → chain[k]
    for k in range(1, n):
        if chain[k - 1] in landings or chain[k] in landings or k in joins:
            continue
        pair[k] = _unit((faces[chain[k]].centroid - faces[chain[k - 1]].centroid)[:2])
    dirs: list[np.ndarray | None] = []
    for k in range(n):
        own = pair[k] if k > 0 else None
        if own is None and k + 1 < n and chain[k] not in landings:
            own = pair[k + 1]
        if own is None and k > 0:
            own = pair[k - 1] if k - 1 > 0 else None
        if own is None:
            own = next((p for p in reversed(pair[:k]) if p is not None), None)
        dirs.append(own)

    steps: list[Step] = []
    for k, i in enumerate(chain):
        f = faces[i]
        t = dirs[k]
        if t is None or not np.any(t):
            continue
        seg = _tread_front(f, t)
        if seg is None:
            continue
        if i in landings and steps:
            seg = _clip_to_previous(seg, t, steps[-1])
        ends = _ordered_ends(seg, t)
        mid = ends.mean(axis=0)
        lo_z = faces[chain[k - 1]].z if k > 0 else f.z - h
        steps.append(
            Step(
                np.array([mid[0], mid[1], f.z]),
                t,
                np.array([mid[0], mid[1], lo_z]),
                chain[k - 1] if k > 0 else None,
                i,
                ends,
                k in joins,
            )
        )
    return steps


# ---------------------------------------------------------------------------
# 4–6. polyline construction


def _turn_deg(a: np.ndarray, b: np.ndarray) -> float:
    c = float(np.clip(a @ b, -1.0, 1.0))
    return math.degrees(math.acos(c))


def _flights(steps: list[Step], landings: set[int]) -> list[list[Step]]:
    flights: list[list[Step]] = [[steps[0]]]
    for prev, cur in zip(steps, steps[1:]):
        split = (
            cur.join_before
            or (prev.up is not None and prev.up in landings)
            or _turn_deg(prev.t, cur.t) > _LANDING_TURN_DEG
        )
        if split:
            flights.append([cur])
        else:
            flights[-1].append(cur)
    return flights


def _flight_depth(flight: list[Step], hints: StairHints) -> float:
    vals = [
        float((b.w[:2] - a.w[:2]) @ a.t)
        for a, b in zip(flight, flight[1:])
    ]
    vals = [v for v in vals if v > 0.05]
    if vals:
        d = float(np.median(vals))
    elif hints.tread_length:
        d = hints.tread_length
    else:
        d = _DEFAULT_TREAD_M
    return float(np.clip(d, *_TREAD_CLAMP_M))


def _apply_walking_offset(flight: list[Step], offset: float) -> None:
    """Move winder waypoints to ``offset`` from the inner (shorter-going) end."""
    if len(flight) < 3:
        return
    dl, dr = [], []
    for a, b in zip(flight, flight[1:]):
        dl.append(float(np.linalg.norm(b.ends[0] - a.ends[0])))
        dr.append(float(np.linalg.norm(b.ends[1] - a.ends[1])))
    ml, mr = float(np.mean(dl)), float(np.mean(dr))
    if max(ml, mr) <= 0 or min(ml, mr) / max(ml, mr) > 0.85:
        return
    inner = 0 if ml < mr else 1
    for s in flight:
        a, b = s.ends[inner], s.ends[1 - inner]
        width = float(np.linalg.norm(b - a))
        if width <= 0:
            continue
        p = a + (b - a) / width * min(offset, 0.5 * width)
        s.w = np.array([p[0], p[1], s.w[2]])


def _landing_join(
    a: Step,
    b: Step,
    b_entry: np.ndarray,
    landing: PlanarFace | None,
) -> list[np.ndarray]:
    """Plan points on the landing between flight A's last nosing and flight B's entry."""
    z = a.w[2]
    pa = a.w[:2]
    pb = b_entry[:2]
    ta, tb = a.t, b.t
    cross = float(ta[0] * tb[1] - ta[1] * tb[0])
    dot = float(ta @ tb)
    segs = landing.segs_xy if landing is not None else None

    def at(p: np.ndarray) -> np.ndarray:
        return np.array([p[0], p[1], z])

    def on_landing(p: np.ndarray) -> bool:
        if segs is None:
            return True
        return _dist_to_face(p, segs) <= 0.1

    if abs(cross) < math.sin(math.radians(20.0)):
        if dot > 0:
            return []
        depth = _ray_exit(pa, ta, segs) if segs is not None else None
        if segs is not None and (depth is None or depth < _MIN_LANDING_DEPTH_M):
            # Merged landing rings can have inner edges right at the nosing.
            ahead = float(np.max((segs.reshape(-1, 2) - pa) @ ta))
            depth = ahead if ahead >= _MIN_LANDING_DEPTH_M else None
        if depth is None:
            # No landing outline: a landing is about as deep as the flight is wide.
            width = float(np.linalg.norm(a.ends[1] - a.ends[0]))
            depth = max(0.6, width if width > 0.3 else float(np.linalg.norm(pb - pa)))
        c1 = pa + ta * (0.5 * depth)
        back = -tb
        den = float(back @ ta)
        s = (0.5 * depth - float((pb - pa) @ ta)) / den if abs(den) > 1e-6 else 0.5 * depth
        c2 = pb + back * max(s, 0.1)
        return [at(c1), at(c2)]

    # L: intersect pa + u*ta with pb - v*tb
    m = np.array([[ta[0], tb[0]], [ta[1], tb[1]]])
    try:
        u, v = np.linalg.solve(m, pb - pa)
    except np.linalg.LinAlgError:
        u = v = -1.0
    if u > 0.05 and v > 0.05:
        corner = pa + ta * u
        if on_landing(corner):
            return [at(corner)]
    k = max(0.2, 0.4 * float(np.linalg.norm(pb - pa)))
    p0, p1, p2, p3 = pa, pa + ta * k, pb - tb * k, pb
    out = []
    for i in range(1, 8):
        s = i / 8.0
        q = (1 - s) ** 3 * p0 + 3 * (1 - s) ** 2 * s * p1 + 3 * (1 - s) * s**2 * p2 + s**3 * p3
        out.append(at(q))
    return out


def _control_polyline(
    flights: list[list[Step]],
    faces: list[PlanarFace],
    landings: set[int],
    hints: StairHints,
    end_rise: float,
) -> tuple[list[np.ndarray], int, int]:
    """Control points plus the indices bounding the non-stub span."""
    pts: list[np.ndarray] = []
    depths = [_flight_depth(f, hints) for f in flights]
    rises = [s.w[2] - s.base[2] for f in flights for s in f[1:] if not s.join_before]
    riser = float(np.median(rises)) if rises else 0.0
    first = flights[0][0]
    pts.append(np.array([*(first.w[:2] - first.t * depths[0]), first.base[2]]))
    lo_idx = 1
    for fi, flight in enumerate(flights):
        if fi > 0:
            prev = flights[fi - 1][-1]
            cur = flight[0]
            # A landing missing from the mesh still sits one riser under the
            # next flight; step up onto it before the turn, not across it.
            land_z = max(prev.w[2], cur.w[2] - riser) if cur.join_before else prev.w[2]
            if land_z > prev.w[2] + 0.02:
                edge = prev.w[:2] + prev.t * depths[fi - 1]
                pts.append(np.array([*edge, land_z]))
                prev = replace(prev, w=np.array([*edge, land_z]))
            entry = np.array([*(cur.w[:2] - cur.t * depths[fi]), land_z])
            land = faces[prev.up] if prev.up is not None and prev.up in landings else None
            corners = _landing_join(prev, cur, entry, land)
            pts.extend(corners)
            last = corners[-1][:2] if corners else prev.w[:2]
            if float((entry[:2] - last) @ cur.t) > 2 * _FILLET_R_M and float((cur.w[:2] - entry[:2]) @ cur.t) > 0.02:
                pts.append(entry)
        pts.extend(s.w.copy() for s in flight)
    last = flights[-1][-1]
    hi_idx = len(pts) - 1
    pts.append(np.array([*(last.w[:2] + last.t * depths[-1]), last.w[2] + end_rise]))
    return pts, lo_idx, hi_idx


def _dedupe(pts: list[np.ndarray], tol: float = 0.01) -> list[np.ndarray]:
    out = [pts[0]]
    for p in pts[1:]:
        if float(np.linalg.norm(p - out[-1])) > tol:
            out.append(p)
    return out


def _fillet(pts: list[np.ndarray]) -> list[np.ndarray]:
    out = [pts[0]]
    for i in range(1, len(pts) - 1):
        a, v, b = out[-1], pts[i], pts[i + 1]
        d1 = v[:2] - a[:2]
        d2 = b[:2] - v[:2]
        l1, l2 = float(np.linalg.norm(d1)), float(np.linalg.norm(d2))
        if l1 < 1e-6 or l2 < 1e-6:
            out.append(v)
            continue
        u1, u2 = d1 / l1, d2 / l2
        theta = _turn_deg(u1, u2)
        if theta < _FILLET_MIN_TURN_DEG:
            out.append(v)
            continue
        tan_len = _FILLET_R_M * math.tan(math.radians(theta) / 2.0)
        tan_len = min(tan_len, 0.45 * l1, 0.45 * l2)
        p_in = v[:2] - u1 * tan_len
        p_out = v[:2] + u2 * tan_len
        z_in = v[2] + (a[2] - v[2]) * (tan_len / l1)
        z_out = v[2] + (b[2] - v[2]) * (tan_len / l2)
        n = max(3, int(math.ceil(theta / 15.0)))
        for k in range(n + 1):
            s = k / n
            q = (1 - s) ** 2 * p_in + 2 * (1 - s) * s * v[:2] + s**2 * p_out
            out.append(np.array([q[0], q[1], z_in + (z_out - z_in) * s]))
    out.append(pts[-1])
    return _dedupe(out, 1e-4)


def _catmull_rom(pts: list[np.ndarray], step: float) -> list[np.ndarray]:
    """Centripetal Catmull–Rom in plan; Z interpolates linearly per segment."""
    if len(pts) < 3:
        return pts
    P = [p[:2] for p in pts]
    ext = [2 * P[0] - P[1], *P, 2 * P[-1] - P[-2]]
    out = [pts[0]]
    for i in range(len(pts) - 1):
        p0, p1, p2, p3 = ext[i], ext[i + 1], ext[i + 2], ext[i + 3]
        seg_len = float(np.linalg.norm(p2 - p1))
        n = max(1, int(math.ceil(seg_len / step)))
        z1, z2 = pts[i][2], pts[i + 1][2]
        if seg_len < 1e-4:
            out.append(pts[i + 1])
            continue

        def knot(t: float, a: np.ndarray, b: np.ndarray) -> float:
            return t + max(float(np.linalg.norm(b - a)), 1e-4) ** 0.5

        t0 = 0.0
        t1 = knot(t0, p0, p1)
        t2 = knot(t1, p1, p2)
        t3 = knot(t2, p2, p3)
        for k in range(1, n + 1):
            t = t1 + (t2 - t1) * k / n
            a1 = (t1 - t) / (t1 - t0) * p0 + (t - t0) / (t1 - t0) * p1
            a2 = (t2 - t) / (t2 - t1) * p1 + (t - t1) / (t2 - t1) * p2
            a3 = (t3 - t) / (t3 - t2) * p2 + (t - t2) / (t3 - t2) * p3
            b1 = (t2 - t) / (t2 - t0) * a1 + (t - t0) / (t2 - t0) * a2
            b2 = (t3 - t) / (t3 - t1) * a2 + (t - t1) / (t3 - t1) * a3
            c = (t2 - t) / (t2 - t1) * b1 + (t - t1) / (t2 - t1) * b2
            out.append(np.array([c[0], c[1], z1 + (z2 - z1) * k / n]))
    return out


def _resample(pts: list[np.ndarray], step: float) -> np.ndarray:
    P = np.asarray(pts, dtype=float)
    seg = np.linalg.norm(np.diff(P, axis=0), axis=1)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    total = float(cum[-1])
    if total <= 0:
        return P[:1]
    n = max(2, int(round(total / step)) + 1)
    s = np.linspace(0.0, total, n)
    return np.stack([np.interp(s, cum, P[:, j]) for j in range(3)], axis=1)


def _smooth_z(P: np.ndarray, window: int) -> np.ndarray:
    if len(P) <= window:
        return P
    z = P[:, 2].copy()
    half = window // 2
    pad = np.concatenate([np.full(half, z[0]), z, np.full(half, z[-1])])
    sm = np.convolve(pad, np.ones(window) / window, mode="valid")
    sm[0], sm[-1] = z[0], z[-1]
    out = P.copy()
    out[:, 2] = np.maximum.accumulate(sm)
    return out


# ---------------------------------------------------------------------------
# 7. validation


def _validate(
    control: list[np.ndarray],
    lo_idx: int,
    hi_idx: int,
    final: np.ndarray,
    footprint: list[tuple[float, float]] | None,
) -> list[str]:
    errs: list[str] = []
    zs = [float(p[2]) for p in control]
    if any(b < a - 0.01 for a, b in zip(zs, zs[1:])):
        errs.append("z_not_monotonic")
    if footprint and len(footprint) >= 3:
        for p in control[lo_idx: hi_idx + 1]:
            if _dist_to_ring((float(p[0]), float(p[1])), footprint) > _FOOTPRINT_TOL_M:
                errs.append("outside_footprint")
                break
    xy = final[:, :2]
    d = np.diff(xy, axis=0)
    ln = np.linalg.norm(d, axis=1)
    dirs = d[ln > 0.01] / ln[ln > 0.01][:, None]
    if len(dirs) >= 2:
        cos = np.clip(np.einsum("ij,ij->i", dirs[:-1], dirs[1:]), -1, 1)
        if float(np.degrees(np.arccos(cos)).max()) > _MAX_TURN_DEG:
            errs.append("sharp_turn")
    return errs


def _finish(
    steps: list[Step],
    faces: list[PlanarFace],
    landings: set[int],
    hints: StairHints,
    footprint: list[tuple[float, float]] | None,
    end_rise: float,
    method: str,
    warnings: list[str],
    debug: dict,
) -> WalklineResult | None:
    if len(steps) < _MIN_STEPS:
        debug["fail"] = f"{method}: too_few_steps"
        return None
    flights = _flights(steps, landings)
    if hints.walking_line_offset and hints.walking_line_offset >= _MIN_WALKING_OFFSET_M:
        for f in flights:
            _apply_walking_offset(f, hints.walking_line_offset)
    control, lo_idx, hi_idx = _control_polyline(flights, faces, landings, hints, end_rise)
    control = _dedupe(control)
    hi_idx = min(hi_idx, len(control) - 2)
    filleted = _fillet(control)
    dense = _catmull_rom(filleted, _RESAMPLE_M / 2)
    final = _smooth_z(_resample(dense, _RESAMPLE_M), _Z_SMOOTH_WINDOW)
    debug.update(
        {
            f"{method}_steps": steps,
            f"{method}_flights": len(flights),
            f"{method}_control": control,
            f"{method}_final": final,
        }
    )
    errs = _validate(control, lo_idx, hi_idx, final, footprint)
    if errs:
        debug["fail"] = f"{method}: " + ",".join(errs)
        return None
    return WalklineResult(
        [(float(x), float(y), float(z)) for x, y, z in final],
        method,
        warnings,
        debug,
    )


# ---------------------------------------------------------------------------
# entry point


def _item_z_bot(it, faces: list[PlanarFace]) -> float:
    return it.z_bot if isinstance(it, Riser) else faces[it.lo].z


def _item_z_top(it, faces: list[PlanarFace]) -> float:
    return it.z_top if isinstance(it, Riser) else faces[it.up].z


def derive_walkline(
    parts: list[MeshPart],
    hints: StairHints | None = None,
    footprint: list[tuple[float, float]] | None = None,
    debug: dict | None = None,
) -> WalklineResult | None:
    """Riser-chain walkline, else tread-only chain, else None."""
    hints = hints or StairHints()
    dbg = debug if debug is not None else {}
    faces = merge_planar_faces(parts)
    all_treads, alias = _tread_indices(faces)
    treads = [i for i in all_treads if i not in alias]
    dbg["faces"] = faces
    dbg["treads"] = treads
    if len(treads) < 2:
        dbg["fail"] = "no_treads"
        return None
    landings = _landing_set(faces, treads)
    dbg["landings"] = landings
    tread_z = [faces[i].z for i in treads]
    z_floor = min(faces[i].z for i in all_treads)
    z_ceil = max(tread_z)

    h_range = _riser_range(hints)
    candidates = [r for f in faces if (r := _riser_candidate(f, h_range)) is not None]
    risers = []
    for c in candidates:
        r = _attach_riser(c, faces, all_treads, z_floor, z_ceil)
        if r is None:
            continue
        r.lo = alias.get(r.lo, r.lo) if r.lo is not None else None
        r.up = alias.get(r.up, r.up) if r.up is not None else None
        if r.lo is not None and r.lo == r.up:
            continue
        risers.append(r)
    dbg["riser_candidates"] = candidates
    dbg["risers"] = risers

    warnings: list[str] = []
    if len(risers) >= _MIN_STEPS:
        h_r = float(np.median([r.height for r in risers]))
        stitched = _bridge_riser_chains(_riser_chains(risers), faces, treads, h_r)

        def span(cj: tuple[list, list[int]]) -> tuple[int, float]:
            items = cj[0]
            return (len(items), _item_z_top(items[-1], faces) - _item_z_bot(items[0], faces))

        stitched.sort(key=span, reverse=True)
        if stitched:
            chain, joins = stitched[0]
            if len(stitched) > 1 and len(stitched[1][0]) >= _MIN_STEPS:
                warnings.append("multiple_step_chains")
            heights = [r.height for r in chain if isinstance(r, Riser)]
            inner = heights[1:-1] if len(heights) >= 4 else heights
            if float(np.std(inner)) > _RISER_STD_MAX_M:
                dbg["fail"] = "riser: uneven_risers"
            else:
                if hints.n_risers and abs(hints.n_risers - len(chain)) > 2:
                    warnings.append(f"riser_count {len(chain)} vs NumberOfRiser {hints.n_risers}")
                steps = _steps_from_risers(chain, joins, faces, landings, h_r)
                top = steps[-1].up if steps else None
                end_rise = h_r if top is not None and top not in landings else 0.0
                res = _finish(steps, faces, landings, hints, footprint, end_rise, "riser", warnings, dbg)
                if res is not None:
                    return res

    h = hints.riser_height if hints.riser_height and 0.05 < hints.riser_height < 0.4 else None
    if h is None:
        levels = sorted({round(z, 2) for z in tread_z})
        diffs = [b - a for a, b in zip(levels, levels[1:]) if b - a > 0.05]
        h = float(np.median(diffs)) if diffs else 0.17
    chains_t = _tread_chains(faces, treads, h)
    stitched_t = _join_tread_chains(chains_t, faces, h)
    stitched_t.sort(key=lambda cj: (len(cj[0]), faces[cj[0][-1]].z - faces[cj[0][0]].z), reverse=True)
    if not stitched_t:
        dbg.setdefault("fail", "tread_only: no_chain")
        return None
    chain_t, joins_t = stitched_t[0]
    warnings_t: list[str] = []
    if len(stitched_t) > 1 and len(stitched_t[1][0]) >= _MIN_STEPS:
        warnings_t.append("multiple_step_chains")
    steps = _steps_from_treads(chain_t, joins_t, faces, h, landings)
    return _finish(steps, faces, landings, hints, footprint, h, "tread_only", warnings_t, dbg)
