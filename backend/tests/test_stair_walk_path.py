"""Stair walk-centreline extraction from tread-top mesh slices."""

from __future__ import annotations

import math

from app.schemas.footprints import Point2D, Point3D, StairFootprint
from app.services.footprints import (
    _centre_on_local_tread_width,
    _centre_on_polygon_width,
    _pull_walk_inward,
    _smooth_flight_centreline,
    _trim_completed_u_turn,
    graft_flight_assembly_walks,
    stitch_walk_pieces,
    walk_path_from_tread_slices,
)


def _quad(z: float, x0: float, y0: float, x1: float, y1: float):
    """Two upward triangles covering a horizontal tread rectangle."""
    verts = [
        (x0, y0, z),
        (x1, y0, z),
        (x1, y1, z),
        (x0, y1, z),
    ]
    faces = [(0, 1, 2), (0, 2, 3)]
    return verts, faces


def test_half_turn_walk_path_turns_in_plan():
    """U-stair: lower flight +y, upper flight −y — path should reverse in Y."""
    all_verts: list[tuple[float, float, float]] = []
    all_faces: list[tuple[int, int, int]] = []

    def add_flight(zs: list[float], y0: float, y1: float, x0: float, x1: float):
        for z in zs:
            v, f = _quad(z, x0, y0, x1, y1)
            base = len(all_verts)
            all_verts.extend(v)
            all_faces.extend((a + base, b + base, c + base) for a, b, c in f)

    # Lower run along +X at y≈0
    add_flight([0.0, 0.3, 0.6, 0.9], 0.0, 1.0, 0.0, 1.0)
    add_flight([1.2, 1.5], 0.0, 1.0, 1.0, 2.0)  # landing shift in X
    # Upper run back along −X at y≈2
    add_flight([1.8, 2.1, 2.4, 2.7], 2.0, 3.0, 1.0, 2.0)
    add_flight([3.0], 2.0, 3.0, 0.0, 1.0)

    path = walk_path_from_tread_slices(all_verts, all_faces, z_bin_m=0.3, smooth_window=1)
    assert len(path) >= 6
    assert path[0][2] < path[-1][2]
    # Early samples near y≈0.5, late near y≈2.5
    assert path[1][1] < 1.2
    assert path[-2][1] > 1.8
    # Plan length longer than straight vertical (must snake)
    plan = 0.0
    for i in range(1, len(path)):
        plan += math.hypot(path[i][0] - path[i - 1][0], path[i][1] - path[i - 1][1])
    assert plan > 2.5


def test_empty_mesh_returns_empty():
    assert walk_path_from_tread_slices([], []) == []


def test_half_turn_landing_does_not_average_both_arms():
    """At a shared landing Z, two arms must not collapse to the void between them."""
    all_verts: list[tuple[float, float, float]] = []
    all_faces: list[tuple[int, int, int]] = []

    def add_quad(z: float, x0: float, y0: float, x1: float, y1: float):
        v, f = _quad(z, x0, y0, x1, y1)
        base = len(all_verts)
        all_verts.extend(v)
        all_faces.extend((a + base, b + base, c + base) for a, b, c in f)

    # Climb the left arm, then the right arm — both present at z=1.5 landing.
    for z in (0.0, 0.5, 1.0):
        add_quad(z, 0.0, 0.0, 1.0, 1.0)  # left
    add_quad(1.5, 0.0, 0.0, 1.0, 1.0)  # left landing
    add_quad(1.5, 3.0, 0.0, 4.0, 1.0)  # right landing (same Z)
    for z in (2.0, 2.5, 3.0):
        add_quad(z, 3.0, 0.0, 4.0, 1.0)  # right

    path = walk_path_from_tread_slices(
        all_verts, all_faces, z_bin_m=0.5, cluster_cell_m=0.5, smooth_window=1
    )
    assert len(path) >= 4
    # Early samples stay on the left (x≈0.5), late on the right (x≈3.5).
    assert path[1][0] < 1.5
    assert path[-2][0] > 2.5
    # Must never sit in the void between arms (x≈2).
    for p in path:
        assert not (1.5 < p[0] < 2.5), f"collapsed into void at {p}"


def test_continuity_uses_local_tread_centre_not_rail_edge():
    """Dense edge strip (railing) must not pin the climb; use local mean."""
    all_verts: list[tuple[float, float, float]] = []
    all_faces: list[tuple[int, int, int]] = []

    def add_quad(z: float, x0: float, y0: float, x1: float, y1: float):
        v, f = _quad(z, x0, y0, x1, y1)
        base = len(all_verts)
        all_verts.extend(v)
        all_faces.extend((a + base, b + base, c + base) for a, b, c in f)

    # Wide tread (x=0..2) plus hairline rail caps at the inner edge. Area
    # filter drops the rail faces; local mean then sits on the tread centre.
    for z in (0.0, 0.4, 0.8, 1.2):
        add_quad(z, 0.0, 0.0, 2.0, 1.0)  # tread ~1 m² triangles
        add_quad(z, 1.995, 0.0, 2.005, 1.0)  # rail ~0.005 m² triangles

    path = walk_path_from_tread_slices(
        all_verts,
        all_faces,
        z_bin_m=0.4,
        cluster_cell_m=0.3,
        smooth_window=1,
        min_face_area_m2=0.015,
        local_radius_m=1.2,
    )
    assert len(path) >= 3
    xs = [p[0] for p in path]
    # Must not hug the rail at x≈2; local mean stays on the tread.
    assert sum(xs) / len(xs) < 1.55, xs
    assert max(xs) < 1.7, xs


def test_trim_completed_u_turn_drops_second_flight_backtrack():
    """After returning to the start side of a U, ignore the reverse climb."""
    # Flight up +Y, landing +X, flight down −Y, then contaminated reverse +Y.
    # First near-band touch is (2, 1.0); closest approach is (2, 0.2).
    path = [
        (0.0, 0.0, 0.0),
        (0.0, 1.0, 0.5),
        (0.0, 2.0, 1.0),
        (0.0, 3.0, 1.5),
        (1.0, 3.0, 1.7),
        (2.0, 3.0, 1.9),
        (2.0, 2.0, 2.4),
        (2.0, 1.0, 2.9),  # first near-band touch — must NOT stop here
        (2.0, 0.2, 3.3),  # closest approach = real landing
        (2.0, 1.0, 3.5),  # backtrack up the second flight
        (2.0, 2.0, 3.7),
        (2.0, 0.2, 4.0),
    ]
    trimmed = _trim_completed_u_turn(path)
    assert trimmed[-1][:2] == (2.0, 0.2)
    assert trimmed[-1][2] == 3.3
    assert len(trimmed) == 9


def test_pull_walk_inward_clears_boundary():
    poly = [(0.0, 0.0), (4.0, 0.0), (4.0, 2.0), (0.0, 2.0)]
    # Point hugging the south edge — should move toward centroid (y≈1).
    path = [(2.0, 0.05, 1.0), (2.0, 0.05, 1.5)]
    pulled = _pull_walk_inward(path, poly, min_clear_m=0.55)
    assert pulled[0][1] > 0.5
    assert pulled[1][1] > 0.5


def test_centre_on_polygon_width_uses_footprint_not_thin_mesh_strip():
    """Smiley-style: tip on a thin mesh strip must snap to polygon mid-width."""
    # Flight climbs −Y; footprint x∈[0.2, 2.2] (mid x=1.2). Path hugs x≈1.74.
    # Include lateral wobble on early steps — consecutive heading must NOT win.
    poly = [(0.2, 0.2), (2.2, 0.2), (2.2, 2.2), (0.2, 2.2)]
    path = [
        (1.74, 1.46, 0.0),
        (1.90, 1.40, 0.2),  # wobble sideways
        (1.72, 1.20, 0.4),
        (1.70, 0.95, 0.8),
        (1.68, 0.70, 1.2),
    ]
    centred = _centre_on_polygon_width(path, poly)
    xs = [p[0] for p in centred]
    assert all(abs(x - 1.2) < 0.08 for x in xs), xs
    assert [p[2] for p in centred] == [p[2] for p in path]


def test_centre_on_local_tread_width_pulls_off_rail_edge():
    """Path hugging +X rail recentres to clear-width mid of the tread."""
    # Climb +Y; fat tread at x∈[0,1.0] (area 0.2) vs hairline rail at x=1.15 (0.01).
    path = [(1.05, y, z) for y, z in ((0.0, 0.0), (0.5, 0.3), (1.0, 0.6), (1.5, 0.9))]
    samples: list[tuple[float, float, float, float]] = []
    for y, z in ((0.0, 0.0), (0.5, 0.3), (1.0, 0.6), (1.5, 0.9)):
        for x in (0.2, 0.5, 0.8):
            samples.append((x, y, z, 0.2))
        samples.append((1.15, y, z, 0.01))
    centred = _centre_on_local_tread_width(path, samples)
    xs = [p[0] for p in centred]
    assert abs(sum(xs) / len(xs) - 0.5) < 0.15, xs
    assert max(xs) < 0.75, xs


def test_centre_on_local_tread_width_pulls_off_wall_when_tip_is_far_from_far_edge():
    """Wide radius + span mid still recentres a wall-side tip onto a 1.4 m tread."""
    # Tip at x=0.15 on a tread spanning x∈[0.1, 1.5]; densest mesh is on the wall.
    path = [(0.15, y, z) for y, z in ((0.0, 0.0), (0.5, 0.3), (1.0, 0.6))]
    samples: list[tuple[float, float, float, float]] = []
    for y, z in ((0.0, 0.0), (0.5, 0.3), (1.0, 0.6)):
        for x in (0.1, 0.3, 0.5, 0.8, 1.1, 1.4):
            samples.append((x, y, z, 0.15))
        # Extra wall-side scraps (still above hairline) that used to bias means.
        for x in (0.12, 0.14, 0.16, 0.18):
            samples.append((x, y, z, 0.05))
    centred = _centre_on_local_tread_width(path, samples)
    xs = [p[0] for p in centred]
    assert abs(sum(xs) / len(xs) - 0.8) < 0.2, xs


def test_bottom_tip_uses_tread_mid_mass_not_densest_cluster():
    """Seed must not lock onto a wall-side triangle pile."""
    all_verts: list[tuple[float, float, float]] = []
    all_faces: list[tuple[int, int, int]] = []

    def add_quad(z: float, x0: float, y0: float, x1: float, y1: float):
        v, f = _quad(z, x0, y0, x1, y1)
        base = len(all_verts)
        all_verts.extend(v)
        all_faces.extend((a + base, b + base, c + base) for a, b, c in f)

    # Treads along +Y, x∈[0,1.2]. Over-tessellate the wall strip at x≈0.
    for z, y0 in ((0.0, 0.0), (0.3, 0.9), (0.6, 1.8), (0.9, 2.7)):
        add_quad(z, 0.0, y0, 1.2, y0 + 0.85)
        for x0 in (0.0, 0.05, 0.10, 0.15, 0.20):
            add_quad(z, x0, y0, x0 + 0.06, y0 + 0.85)

    path = walk_path_from_tread_slices(
        all_verts, all_faces, z_bin_m=0.3, smooth_window=1, local_radius_m=1.1
    )
    assert len(path) >= 3
    xs = [p[0] for p in path]
    # Mid of [0, 1.2] is 0.6 — must not hug the wall strip near x=0.1.
    assert abs(sum(xs) / len(xs) - 0.6) < 0.25, xs
    assert min(xs) > 0.25, xs


def test_smooth_flight_centreline_straightens_wobble_keeps_u_turn():
    """Lateral jitter on a flight collapses onto the chord; U-corner stays."""
    # Climb +Y with X wobble, then a sharp plan jump onto the return flight.
    path = [
        (0.00, 0.0, 0.0),
        (0.12, 0.5, 0.3),
        (-0.10, 1.0, 0.6),
        (0.08, 1.5, 0.9),
        (0.00, 2.0, 1.2),
        (2.00, 2.0, 1.4),  # half-turn arm switch (large plan jump)
        (2.08, 1.5, 1.7),
        (1.92, 1.0, 2.0),
        (2.00, 0.5, 2.3),
    ]
    smoothed = _smooth_flight_centreline(path, min_run=4)
    # First flight (before the jump) should sit near x=0.
    for p in smoothed[:5]:
        assert abs(p[0]) < 0.05, p
    # Return flight stays near x=2 (not projected across the void).
    for p in smoothed[5:]:
        assert p[0] > 1.85, p
    assert [p[2] for p in smoothed] == [p[2] for p in path]


def test_smooth_flight_centreline_keeps_gradual_landing_turns():
    """Three-run stair whose landings turn ~45° per sample must not be projected across the well."""
    # Nordic-style: run 1 heads NW, landing bends over two samples, run 2 NE,
    # second landing bends, run 3 SE. No single step turns more than 50°.
    path = [
        (61.84, 69.78, 59.85),
        (61.74, 69.90, 60.00),
        (61.55, 70.13, 60.15),
        (61.35, 70.36, 60.30),
        (61.16, 70.58, 60.44),
        (60.87, 70.76, 60.59),
        (60.73, 70.85, 60.74),
        (60.44, 71.29, 60.89),
        (60.64, 71.94, 61.04),
        (61.05, 72.45, 61.19),
        (61.25, 72.68, 61.34),
        (61.48, 72.87, 61.49),
        (61.71, 73.07, 61.64),
        (61.93, 73.26, 61.78),
        (62.16, 73.46, 61.93),
        (62.39, 73.65, 62.08),
        (62.65, 73.81, 62.23),
        (62.78, 73.89, 62.38),
        (63.27, 74.15, 62.53),
        (63.85, 74.11, 62.68),
        (64.35, 73.65, 62.83),
        (64.57, 73.44, 62.98),
        (64.77, 73.21, 63.12),
        (64.96, 72.98, 63.27),
        (65.15, 72.75, 63.42),
        (65.26, 72.63, 63.57),
    ]
    smoothed = _smooth_flight_centreline(path)
    for raw, s in zip(path, smoothed):
        assert math.hypot(raw[0] - s[0], raw[1] - s[1]) < 0.35, (raw, s)
    assert [p[2] for p in smoothed] == [p[2] for p in path]


def test_straight_flight_path_is_nearly_collinear_in_plan():
    """mesh_tread_slices on a single run should not zig-zag across the tread."""
    all_verts: list[tuple[float, float, float]] = []
    all_faces: list[tuple[int, int, int]] = []

    def add_quad(z: float, x0: float, y0: float, x1: float, y1: float):
        v, f = _quad(z, x0, y0, x1, y1)
        base = len(all_verts)
        all_verts.extend(v)
        all_faces.extend((a + base, b + base, c + base) for a, b, c in f)

    # Treads along +Y; add a thin rail strip on +X so unweighted means would drift.
    for z, y0 in ((0.0, 0.0), (0.3, 0.9), (0.6, 1.8), (0.9, 2.7), (1.2, 3.6)):
        add_quad(z, 0.0, y0, 1.2, y0 + 0.85)
        add_quad(z, 1.15, y0, 1.22, y0 + 0.85)  # rail scrap (~0.06 m²)

    path = walk_path_from_tread_slices(
        all_verts,
        all_faces,
        z_bin_m=0.3,
        cluster_cell_m=0.35,
        smooth_window=3,
        min_face_area_m2=0.015,
        local_radius_m=1.0,
    )
    assert len(path) >= 4
    xs = [p[0] for p in path]
    # Stay near tread centre (~0.6), not the rail at ~1.2.
    assert abs(sum(xs) / len(xs) - 0.6) < 0.25, xs
    assert max(xs) - min(xs) < 0.35, xs


def test_trim_does_not_cut_at_mid_landing():
    """Half-turn mid-landing looks like U-completion in plan but still has a flight left."""
    # Nordic-style: first flight −X, mid landing, second flight +Y — mid approach
    # sits >0.85 m below the top and must not truncate the climb.
    path = [
        (2.0, 0.0, 0.0),
        (1.5, -0.2, 0.3),
        (1.0, -0.4, 0.6),
        (0.5, -0.5, 0.9),
        (0.0, -0.3, 1.2),
        (-0.3, 0.2, 1.5),  # mid landing (near start Y, far X) — DO NOT CUT
        (-0.2, 0.5, 1.8),
        (0.0, 0.9, 2.1),
        (0.4, 1.2, 2.4),
        (0.8, 1.4, 2.7),
        (1.2, 1.5, 3.0),
        (1.4, 1.6, 3.2),
    ]
    trimmed = _trim_completed_u_turn(path)
    assert len(trimmed) == len(path)
    assert trimmed[-1][2] == 3.2


def test_z_hi_cap_stops_bleed_into_next_storey():
    """Faces above the next storey must not extend the climb."""
    all_verts: list[tuple[float, float, float]] = []
    all_faces: list[tuple[int, int, int]] = []

    def add_quad(z: float, x0: float, y0: float, x1: float, y1: float):
        v, f = _quad(z, x0, y0, x1, y1)
        base = len(all_verts)
        all_verts.extend(v)
        all_faces.extend((a + base, b + base, c + base) for a, b, c in f)

    for z in (0.0, 0.5, 1.0, 1.5):
        add_quad(z, 0.0, 0.0, 1.0, 1.0)
    # Contamination from the floor above — would otherwise keep climbing.
    for z in (2.5, 3.0, 3.5):
        add_quad(z, 0.0, 2.0, 1.0, 3.0)

    path = walk_path_from_tread_slices(
        all_verts, all_faces, z_bin_m=0.5, smooth_window=1, z_hi=1.8
    )
    assert path
    assert path[-1][2] <= 1.8 + 1e-6
    assert all(p[1] < 1.5 for p in path)


def test_stitch_half_turn_walking_lines_flight_landing_flight():
    """Revit half-turn: one walking line per flight plus a U-shaped landing line."""
    flight_up = (0.0, 1.8, [(3.0, 0.0), (0.0, 0.0)])
    landing = (1.8, 1.85, [(0.0, 0.0), (-0.5, 0.0), (-0.5, 1.0), (0.0, 1.0)])
    # Authored the "wrong" way round — must be flipped to start at the landing.
    flight_down = (1.8, 3.7, [(3.0, 1.0), (0.0, 1.0)])

    path = stitch_walk_pieces([flight_down, landing, flight_up])

    assert path[0][:2] == (3.0, 0.0)
    assert path[0][2] == 0.0
    assert path[-1][:2] == (3.0, 1.0)
    assert math.isclose(path[-1][2], 3.7)
    for a, b in zip(path, path[1:]):
        assert b[2] >= a[2] - 1e-9
    on_landing = [p for p in path if p[0] < -0.25]
    assert on_landing and all(math.isclose(p[2], 1.8) for p in on_landing)
    plan = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(path, path[1:]))
    assert math.isclose(plan, 3.0 + 2.0 + 3.0, rel_tol=1e-6)


def _stair_at(gid: str, xy: tuple[float, float], path: list[Point3D], storey: str = "S") -> StairFootprint:
    x, y = xy
    return StairFootprint(
        global_id=gid,
        name="KERB",
        storey_global_id=storey,
        polygon=[
            Point2D(x=x - 0.2, y=y - 0.2),
            Point2D(x=x + 0.2, y=y - 0.2),
            Point2D(x=x + 0.2, y=y + 0.2),
            Point2D(x=x - 0.2, y=y + 0.2),
        ],
        incomplete=False,
        method="ifc_mesh_xy_hull",
        walk_path=path,
        walk_path_method="mesh_tread_slices" if path else "unavailable",
    )


def test_graft_gives_a_kerb_the_flight_beside_it():
    """LOWZONE: the IfcStair is a short kerb; the treads live on a proxy next to it."""
    kerb = _stair_at("k", (1.0, 1.0), [Point3D(x=1.0, y=1.0, z=23.5), Point3D(x=1.4, y=1.0, z=24.2)])
    flight = [
        Point3D(x=0.0, y=0.0, z=23.4),
        Point3D(x=4.0, y=0.0, z=24.7),
        Point3D(x=4.0, y=3.0, z=24.7),
        Point3D(x=0.0, y=3.0, z=26.2),
    ]
    out = graft_flight_assembly_walks(
        [kerb],
        [("S", (2.0, 1.5), 23.4, 26.2, flight, "mesh_treads")],
        {"k": 23.5},
    )
    assert out[0].walk_path_method == "mesh_treads"
    assert [p.z for p in out[0].walk_path] == [23.4, 24.7, 24.7, 26.2]
    # The plan outline stays the kerb. Routing does not move.
    assert out[0].polygon == kerb.polygon


def test_graft_keeps_a_walk_that_already_follows_the_flight():
    long = [Point3D(x=float(i), y=0.0, z=i * 0.2) for i in range(20)]
    stair = _stair_at("s", (10.0, 0.0), long)
    flight = [Point3D(x=0.0, y=0.0, z=0.0), Point3D(x=8.0, y=3.0, z=3.0)]
    out = graft_flight_assembly_walks(
        [stair],
        [("S", (4.0, 1.0), 0.0, 3.0, flight, "mesh_treads")],
        {"s": 0.0},
    )
    assert out[0].walk_path_method == "mesh_tread_slices"
    assert out[0].walk_path[0].x == 0.0
    assert out[0].walk_path[-1].x == 19.0


def test_graft_does_not_reach_the_other_stair_tower():
    kerb = _stair_at("k", (40.0, 40.0), [])
    flight = [
        Point3D(x=0.0, y=0.0, z=1.0),
        Point3D(x=6.0, y=0.0, z=3.0),
        Point3D(x=6.0, y=4.0, z=4.0),
    ]
    out = graft_flight_assembly_walks(
        [kerb],
        [("S", (3.0, 2.0), 1.0, 4.0, flight, "mesh_treads")],
        {"k": 1.0},
    )
    assert out[0].walk_path == []


def test_graft_picks_the_flight_that_leaves_this_floor():
    """A refuge storey holds two assemblies. Each landing takes the one at its level."""
    lower = [Point3D(x=0.0, y=0.0, z=60.4), Point3D(x=5.0, y=0.0, z=62.8)]
    upper = [Point3D(x=0.0, y=0.0, z=62.8), Point3D(x=5.0, y=0.0, z=65.4)]
    assemblies = [
        ("R", (2.0, 1.0), 60.4, 62.8, lower, "mesh_treads"),
        ("R", (2.0, 1.0), 62.8, 65.4, upper, "mesh_treads"),
    ]
    out = graft_flight_assembly_walks(
        [
            _stair_at("lo", (2.0, 2.0), [], storey="R"),
            _stair_at("hi", (2.0, 2.0), [], storey="R"),
        ],
        assemblies,
        {"lo": 60.4, "hi": 62.8},
    )
    assert out[0].walk_path[0].z == 60.4
    assert out[1].walk_path[0].z == 62.8


def test_graft_includes_the_kerb_at_the_top_of_the_flight():
    """The arrival kerb sits at the flight's top, and it still belongs to that flight."""
    flight = [
        Point3D(x=0.0, y=0.0, z=23.45),
        Point3D(x=4.0, y=0.0, z=24.9),
        Point3D(x=4.0, y=3.0, z=26.4),
    ]
    out = graft_flight_assembly_walks(
        [_stair_at("k", (4.0, 3.0), [])],
        [("S", (2.0, 1.5), 23.45, 26.4, flight, "mesh_treads")],
        {"k": 26.37},
    )
    assert [p.z for p in out[0].walk_path] == [23.45, 24.9, 26.4]
