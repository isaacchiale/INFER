"""Synthetic stair meshes for app.services.stair_walkline.derive_walkline."""

from __future__ import annotations

import math

import numpy as np
import pytest

from app.services.stair_walkline import StairHints, derive_walkline, merge_planar_faces

H = 0.17
D = 0.28


class Mesh:
    def __init__(self) -> None:
        self.verts: list[tuple[float, float, float]] = []
        self.faces: list[tuple[int, int, int]] = []

    def _add(self, pts) -> list[int]:
        base = len(self.verts)
        self.verts.extend(tuple(float(c) for c in p) for p in pts)
        return list(range(base, base + len(pts)))

    def poly(self, pts, normal) -> None:
        """Convex planar polygon, fan-triangulated, wound to face ``normal``."""
        idx = self._add(pts)
        p = np.asarray(pts, dtype=float)
        n = np.cross(p[1] - p[0], p[2] - p[0])
        if float(n @ np.asarray(normal, dtype=float)) < 0:
            idx = idx[::-1]
        for k in range(1, len(idx) - 1):
            self.faces.append((idx[0], idx[k], idx[k + 1]))

    def tread(self, xy, z, *, bump: float = 0.0) -> None:
        if not bump:
            self.poly([(x, y, z) for x, y in xy], (0, 0, 1))
            return
        c = np.mean(np.asarray(xy, dtype=float), axis=0)
        ring = [(x, y, z) for x, y in xy]
        for a, b in zip(ring, ring[1:] + ring[:1]):
            self.poly([a, b, (c[0], c[1], z + bump)], (0, 0, 1))

    def slab(self, xy, z_top, thick) -> None:
        self.tread(xy, z_top)
        self.poly([(x, y, z_top - thick) for x, y in xy], (0, 0, -1))
        c = np.mean(np.asarray(xy, dtype=float), axis=0)
        for a, b in zip(xy, xy[1:] + xy[:1]):
            out = np.array([b[1] - a[1], a[0] - b[0]])
            if float(out @ (np.asarray(a) - c)) < 0:
                out = -out
            self.poly(
                [(a[0], a[1], z_top - thick), (b[0], b[1], z_top - thick), (b[0], b[1], z_top), (a[0], a[1], z_top)],
                (out[0], out[1], 0),
            )

    def riser(self, p, q, z0, z1, toward_lower, *, flip: bool = False) -> None:
        n = np.array([toward_lower[0], toward_lower[1], 0.0])
        if flip:
            n = -n
        self.poly([(p[0], p[1], z0), (q[0], q[1], z0), (q[0], q[1], z1), (p[0], p[1], z1)], n)

    def part(self):
        return (self.verts, self.faces)


def _straight(m: Mesh, origin, heading, width, n, z0, *, top_tread: bool, flip=False, bump=0.0):
    """``n`` risers climbing along ``heading``; the last tread is optional (top floor)."""
    o = np.asarray(origin, dtype=float)
    t = np.asarray(heading, dtype=float)
    side = np.array([t[1], -t[0]])  # right of heading
    for i in range(n):
        front = o + t * (i * D)
        back = front + t * D
        a, b = front, front + side * width
        m.riser(a, b, z0 + i * H, z0 + (i + 1) * H, -t, flip=flip)
        if i < n - 1 or top_tread:
            m.tread([tuple(a), tuple(b), tuple(back + side * width), tuple(back)], z0 + (i + 1) * H, bump=bump)
    return z0 + n * H


def _hull(points):
    pts = sorted(set(points))
    if len(pts) < 3:
        return pts

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower, upper = [], []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _footprint(m: Mesh):
    return _hull([(round(v[0], 4), round(v[1], 4)) for v in m.verts])


def _run(m: Mesh, hints=None):
    dbg: dict = {}
    res = derive_walkline([m.part()], hints, _footprint(m), dbg)
    assert res is not None, dbg.get("fail")
    return res, np.asarray(res.points)


def _assert_smooth(P: np.ndarray, max_turn_deg: float = 30.0):
    z = P[:, 2]
    assert np.all(np.diff(z) >= -1e-6), "Z must not go back down"
    d = np.diff(P[:, :2], axis=0)
    ln = np.linalg.norm(d, axis=1)
    u = d[ln > 0.01] / ln[ln > 0.01][:, None]
    cos = np.clip(np.einsum("ij,ij->i", u[:-1], u[1:]), -1, 1)
    assert float(np.degrees(np.arccos(cos)).max()) < max_turn_deg


def _climb(P: np.ndarray, z_lo: float, z_hi: float) -> np.ndarray:
    return P[(P[:, 2] > z_lo + 1e-3) & (P[:, 2] < z_hi - 1e-3)]


def test_planar_merge_joins_triangulated_slightly_tilted_tread():
    m = Mesh()
    m.tread([(0, 0), (1, 0), (1, 0.28), (0, 0.28)], 0.17, bump=0.002)
    faces = merge_planar_faces([m.part()])
    assert len(faces) == 1
    assert faces[0].area == pytest.approx(0.28, rel=1e-3)


def test_straight_flight_runs_down_the_middle():
    m = Mesh()
    z_top = _straight(m, (0, 0), (0, 1), 1.0, 12, 0.0, top_tread=False)
    res, P = _run(m)
    assert res.method == "riser"
    assert P[0, 2] == pytest.approx(0.0, abs=1e-6)
    assert P[-1, 2] == pytest.approx(z_top, abs=1e-6)
    mid = _climb(P, 0.0, z_top)
    assert np.allclose(mid[:, 0], 0.5, atol=0.01)
    _assert_smooth(P, 5.0)


def test_flipped_winding_still_pairs_risers():
    m = Mesh()
    _straight(m, (0, 0), (0, 1), 1.0, 10, 0.0, top_tread=False, flip=True)
    res, P = _run(m)
    assert res.method == "riser"
    assert np.allclose(_climb(P, 0.0, 10 * H)[:, 0], 0.5, atol=0.01)


def test_triangulated_tilted_treads_merge_and_climb():
    m = Mesh()
    _straight(m, (0, 0), (0, 1), 1.0, 10, 0.0, top_tread=False, bump=0.002)
    res, P = _run(m)
    assert res.method == "riser"
    assert np.allclose(_climb(P, 0.0, 10 * H)[:, 0], 0.5, atol=0.02)


def test_nosing_overhang_waypoints_on_front_edge():
    m = Mesh()
    n = 10
    for i in range(n):
        y = i * D
        m.riser((0, y), (1, y), i * H, (i + 1) * H - 0.04, (0, -1))
        if i < n - 1:
            m.slab([(0, y - 0.03), (1, y - 0.03), (1, y + D), (0, y + D)], (i + 1) * H, 0.04)
        else:
            m.riser((0, y), (1, y), (i + 1) * H - 0.04, (i + 1) * H, (0, -1))
    res, P = _run(m)
    assert res.method == "riser"
    assert np.allclose(_climb(P, 0.0, n * H)[:, 0], 0.5, atol=0.01)
    _assert_smooth(P, 5.0)


def test_open_riser_falls_back_to_tread_chain():
    m = Mesh()
    n = 10
    for i in range(n - 1):
        y = i * D
        m.slab([(0, y - 0.03), (1, y - 0.03), (1, y + D), (0, y + D)], (i + 1) * H, 0.04)
    res, P = _run(m)
    assert res.method == "tread_only"
    assert np.allclose(_climb(P, 0.0, n * H)[:, 0], 0.5, atol=0.01)
    _assert_smooth(P, 5.0)


def test_l_stair_turns_on_the_landing():
    m = Mesh()
    nA = 7
    z_l = _straight(m, (0, 0), (0, 1), 1.0, nA, 0.0, top_tread=False)
    y_l = (nA - 1) * D
    m.tread([(0, y_l), (1, y_l), (1, y_l + 1), (0, y_l + 1)], z_l)
    z_top = _straight(m, (1, y_l + 1), (1, 0), 1.0, 7, z_l, top_tread=False)
    res, P = _run(m)
    assert res.method == "riser"
    _assert_smooth(P)
    a = P[P[:, 2] < z_l - 0.02]
    b = P[P[:, 2] > z_l + 0.02]
    assert np.allclose(a[a[:, 1] > 0.3][:, 0], 0.5, atol=0.03)
    assert np.allclose(b[b[:, 0] > 1.3][:, 1], y_l + 0.5, atol=0.03)
    d = np.linalg.norm(P[:, :2] - [0.5, y_l + 0.5], axis=1)
    k = int(d.argmin())
    assert d[k] < 0.25
    assert z_l - 0.01 <= P[k, 2] <= z_l + 0.6 * H
    assert P[-1, 2] == pytest.approx(z_top, abs=1e-6)


def test_u_stair_keeps_arms_separate_and_turns_at_mid_depth():
    m = Mesh()
    nA = 8
    z_l = _straight(m, (0, 0), (0, 1), 1.0, nA, 0.0, top_tread=False)
    y_l = (nA - 1) * D
    m.tread([(0, y_l), (2.2, y_l), (2.2, y_l + 1.2), (0, y_l + 1.2)], z_l)
    z_top = _straight(m, (2.2, y_l), (0, -1), 1.0, 8, z_l, top_tread=False)
    res, P = _run(m)
    assert res.method == "riser"
    _assert_smooth(P)
    a = P[(P[:, 2] < z_l - 0.02) & (P[:, 1] > 0.3)]
    b = P[(P[:, 2] > z_l + 0.02) & (P[:, 1] < y_l - 0.3)]
    assert np.allclose(a[:, 0], 0.5, atol=0.03)
    assert np.allclose(b[:, 0], 1.7, atol=0.03)
    assert P[:, 1].max() == pytest.approx(y_l + 0.6, abs=0.05)
    assert P[-1, 2] == pytest.approx(z_top, abs=1e-6)


def _open_flight(m: Mesh, x0: float, y0: float, dy: float, n: int, z0: float) -> float:
    """Open-riser treads, 1 m wide from ``x0``, stepping ``dy`` per riser."""
    for i in range(n):
        y = y0 + i * dy
        ys = sorted((y, y + dy))
        m.slab([(x0, ys[0]), (x0 + 1, ys[0]), (x0 + 1, ys[1]), (x0, ys[1])], z0 + (i + 1) * H, 0.04)
    return z0 + n * H


def _u_arms_split(P: np.ndarray, z_l: float):
    a = P[(P[:, 2] < z_l - 0.02) & (P[:, 1] > 0.3)]
    b = P[(P[:, 2] > z_l + 0.02) & (P[:, 1] < 1.5)]
    return a, b


def test_stray_face_under_the_landing_does_not_drop_the_lower_flight():
    m = Mesh()
    z_l = _open_flight(m, 0.0, 0.0, D, 8, 0.0) + H
    y_l = 8 * D
    m.slab([(0, y_l), (2.2, y_l), (2.2, y_l + 1.2), (0, y_l + 1.2)], z_l, 0.04)
    # A small cap tucked under the landing edge, a few cm below it.
    m.slab([(0.95, y_l - 0.2), (1.25, y_l - 0.2), (1.25, y_l + 0.1), (0.95, y_l + 0.1)], z_l - H + 0.07, 0.02)
    z_top = _open_flight(m, 1.2, y_l, -D, 8, z_l)
    res, P = _run(m)
    assert "multiple_step_chains" not in res.warnings
    assert P[0, 2] < 0.3, "walk must start at the bottom flight"
    assert P[-1, 2] == pytest.approx(z_top + H, abs=0.05)
    a, b = _u_arms_split(P, z_l)
    assert len(a) and len(b)
    assert np.allclose(a[:, 0], 0.5, atol=0.05)
    assert np.allclose(b[:, 0], 1.7, atol=0.05)


def test_flights_join_across_a_landing_left_out_of_the_mesh():
    m = Mesh()
    z_l = _open_flight(m, 0.0, 0.0, D, 8, 0.0)
    y_l = 8 * D
    # No landing slab. The upper flight's first tread is level with the
    # lower flight's last, across the turn.
    m.slab([(1.2, y_l - D), (2.2, y_l - D), (2.2, y_l), (1.2, y_l)], z_l, 0.04)
    z_top = _open_flight(m, 1.2, y_l - D, -D, 7, z_l)
    # Flight assemblies are walked without an outline (the landing that
    # would bound the turn is the part that is missing).
    dbg: dict = {}
    res = derive_walkline([m.part()], None, None, dbg)
    assert res is not None, dbg.get("fail")
    P = np.asarray(res.points)
    assert "multiple_step_chains" not in res.warnings
    assert P[0, 2] < 0.3
    assert P[-1, 2] == pytest.approx(z_top + H, abs=0.05)
    a, b = _u_arms_split(P, z_l)
    assert len(a) and len(b)
    assert np.allclose(a[:, 0], 0.5, atol=0.05)
    assert np.allclose(b[:, 0], 1.7, atol=0.05)


def test_missing_landing_two_risers_up_is_walked_flat_before_the_turn():
    m = Mesh()
    z_a = _open_flight(m, 0.0, 0.0, D, 8, 0.0)
    y_l = 8 * D
    # Landing slab (z_a + H) lives in another IFC element, so only the
    # flights are meshed: the upper flight starts two risers above the lower.
    z_top = _open_flight(m, 1.2, y_l + 0.6, -D, 8, z_a + H)
    dbg: dict = {}
    res = derive_walkline([m.part()], None, None, dbg)
    assert res is not None, dbg.get("fail")
    P = np.asarray(res.points)
    assert P[-1, 2] == pytest.approx(z_top + H, abs=0.05)
    on_landing = P[((P[:, 0] < 1.0) & (P[:, 1] > y_l + 0.15)) | ((P[:, 0] < 1.5) & (P[:, 1] > y_l + 0.85))]
    assert len(on_landing)
    assert np.allclose(on_landing[:, 2], z_a + H, atol=0.05), "turn must be flat at landing height"


def test_u_turn_clears_the_nosing_when_the_landing_ring_has_an_edge_through_it():
    from app.services.stair_walkline import PlanarFace, Step, _landing_join

    def seg(a, b):
        return [[a[0], a[1], 3.0], [b[0], b[1], 3.0]]

    # Landing x 0..1.4, y -1.2..1.2, plus a stray inner edge along the nosing line x=0.
    ring = [(0, -1.2), (1.4, -1.2), (1.4, 1.2), (0, 1.2)]
    segs = [seg(ring[i], ring[(i + 1) % 4]) for i in range(4)] + [seg((0.0, -1.2), (0.0, 0.0))]
    landing = PlanarFace(np.array([0, 0, 1.0]), 3.36, np.array([0.7, 0, 3.0]), 3.0, 3.0, np.array(segs, float))
    t = np.array([1.0, 0.0])
    a = Step(np.array([0.0, -0.6, 3.0]), t, np.zeros(3), None, None, np.zeros((2, 2)))
    b = Step(np.array([-0.25, 0.6, 3.17]), -t, np.zeros(3), None, None, np.zeros((2, 2)))
    pts = _landing_join(a, b, np.array([0.0, 0.6, 3.0]), landing)
    assert pts and min(p[0] for p in pts) == pytest.approx(0.7, abs=0.05)


def _sector(m: Mesh, centre, r_in, r_out, a0_deg, step_deg, n, z0, *, ccw=True):
    cx, cy = centre
    sgn = 1.0 if ccw else -1.0
    for i in range(n):
        a = math.radians(a0_deg + sgn * i * step_deg)
        b = math.radians(a0_deg + sgn * (i + 1) * step_deg)
        u = np.array([math.cos(a), math.sin(a)])
        climb = sgn * np.array([-u[1], u[0]])
        p = (cx + r_in * u[0], cy + r_in * u[1])
        q = (cx + r_out * u[0], cy + r_out * u[1])
        m.riser(p, q, z0 + i * H, z0 + (i + 1) * H, -climb)
        if i < n - 1:
            v = np.array([math.cos(b), math.sin(b)])
            m.tread(
                [p, q, (cx + r_out * v[0], cy + r_out * v[1]), (cx + r_in * v[0], cy + r_in * v[1])],
                z0 + (i + 1) * H,
            )
    return z0 + n * H


def _radii(P, centre, z_hi):
    c = np.asarray(centre)
    span = _climb(P, H * 1.5, z_hi - H * 1.5)
    return np.linalg.norm(span[:, :2] - c, axis=1)


def test_spiral_stair_circles_mid_tread():
    m = Mesh()
    z_top = _sector(m, (0, 0), 0.1, 1.0, 0.0, 22.5, 16, 0.0)
    res, P = _run(m)
    assert res.method == "riser"
    _assert_smooth(P)
    r = _radii(P, (0, 0), z_top)
    assert np.all(np.abs(r - 0.55) < 0.06)


def test_curved_stair_follows_arc():
    m = Mesh()
    z_top = _sector(m, (0, 0), 3.0, 4.2, 0.0, 6.0, 15, 0.0)
    res, P = _run(m)
    assert res.method == "riser"
    _assert_smooth(P, 10.0)
    r = _radii(P, (0, 0), z_top)
    assert np.all(np.abs(r - 3.6) < 0.03)


def test_quarter_turn_winders_stay_smooth_and_central():
    m = Mesh()
    nA = 5
    Y = nA * D
    _straight(m, (-1, 0), (0, 1), 1.0, nA, 0.0, top_tread=True)
    pivot = np.array([0.0, Y])
    z = nA * H
    angles = [180.0 - 22.5 * k for k in range(5)]

    def edge(theta):
        u = np.array([math.cos(math.radians(theta)), math.sin(math.radians(theta))])
        s = min(1.0 / abs(u[0]) if abs(u[0]) > 1e-9 else 9, 1.0 / abs(u[1]) if abs(u[1]) > 1e-9 else 9)
        return pivot + u * s

    for k in range(4):
        a, b = angles[k], angles[k + 1]
        ea, eb = edge(a), edge(b)
        ua = np.array([math.cos(math.radians(a)), math.sin(math.radians(a))])
        climb = np.array([ua[1], -ua[0]])
        m.riser(tuple(pivot), tuple(ea), z, z + H, -climb)
        z += H
        poly = [tuple(pivot), tuple(ea)]
        if a > 135.0 > b:
            poly.append((-1.0, Y + 1.0))
        poly.append(tuple(eb))
        m.tread(poly, z)
    z_top = _straight(m, (0, Y + 1.0), (1, 0), 1.0, 6, z, top_tread=False)
    res, P = _run(m)
    assert res.method == "riser"
    _assert_smooth(P)
    turn = P[(P[:, 0] < -0.05) & (P[:, 1] > Y + 0.05)]
    assert len(turn) > 3
    r = np.linalg.norm(turn[:, :2] - pivot, axis=1)
    assert np.all((r > 0.3) & (r < 0.8))
    assert P[-1, 2] == pytest.approx(z_top, abs=1e-6)


def test_scissor_picks_one_flight_and_warns():
    m = Mesh()
    _straight(m, (0, 0), (0, 1), 1.0, 10, 0.0, top_tread=False)
    _straight(m, (2.1, 10 * D), (0, -1), 1.0, 10, 0.0, top_tread=False)
    res, P = _run(m)
    assert res.method == "riser"
    assert "multiple_step_chains" in res.warnings
    xs = _climb(P, 0.0, 10 * H)[:, 0]
    assert np.allclose(xs, xs[0], atol=0.01)
    assert abs(xs[0] - 0.5) < 0.01 or abs(xs[0] - 1.6) < 0.01


def test_walking_line_offset_moves_winders_toward_inner_side():
    m = Mesh()
    z_top = _sector(m, (0, 0), 0.1, 1.2, 0.0, 22.5, 12, 0.0)
    res, P = _run(m, StairHints(walking_line_offset=0.4))
    r = _radii(P, (0, 0), z_top)
    assert np.all(np.abs(r - 0.5) < 0.06)


def test_no_geometry_returns_none():
    assert derive_walkline([([], [])]) is None
