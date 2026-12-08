"""Walking distance, reach, step-free access, weak points, and evacuation load.

Distances are estimates along the links the route uses: room centre to door
point to room centre, plus the storey height on a stair. Removed rooms and
links in the viewer are left out, the same as for the route.
"""

from __future__ import annotations

import heapq
import math
from collections import deque

from app.services.chat_analysis import (
    ALL_KINDS,
    _adjacency,
    _components,
    _members,
    _name,
    _row,
    _space_areas,
    _storey_filter,
)
from app.services.chat_tools import MAX_ROWS, ChatContext
from app.services.routing import RoutingError, find_shortest_path

WALK_SPEED_M_S = 1.2
"""Average indoor walking pace. Only used to turn metres into a rough time."""


def _mean(poly) -> tuple[float, float]:
    return (sum(p.x for p in poly) / len(poly), sum(p.y for p in poly) / len(poly))


def _points(ctx: ChatContext) -> dict[str, tuple[float, float]]:
    cached = ctx.__dict__.get("_plan_points")
    if cached is not None:
        return cached
    found: dict[tuple[str, str], tuple[float, float]] = {}
    fp = ctx.footprints
    if fp is not None:
        for s in fp.spaces:
            if len(s.polygon) >= 3:
                found[("space", s.global_id)] = _mean(s.polygon)
        for d in fp.doors:
            if d.point is not None:
                found[("door", d.global_id)] = (d.point.x, d.point.y)
        for s in fp.stairs:
            if len(s.polygon) >= 3:
                found[("stair", s.global_id)] = _mean(s.polygon)
    cached = {n.id: p for n in ctx.graph.nodes if (p := found.get((n.kind, n.global_id))) is not None}
    nbrs: dict[str, set[str]] = {}
    for e in ctx.graph.edges:
        nbrs.setdefault(e.source, set()).add(e.target)
        nbrs.setdefault(e.target, set()).add(e.source)
    guessed: set[str] = set()
    for _ in range(2):
        fill = {}
        for n in ctx.graph.nodes:
            near = [cached[m] for m in nbrs.get(n.id, ()) if m in cached]
            if n.id not in cached and near:
                fill[n.id] = (sum(p[0] for p in near) / len(near), sum(p[1] for p in near) / len(near))
        cached.update(fill)
        guessed.update(fill)
    ctx.__dict__["_plan_points"] = cached
    ctx.__dict__["_guessed_points"] = guessed
    return cached


def _guessed(ctx: ChatContext, path: list[str]) -> int:
    _points(ctx)
    return sum(1 for n in path if n in ctx.__dict__["_guessed_points"])


def _levels(ctx: ChatContext) -> dict[str, float]:
    cached = ctx.__dict__.get("_storey_levels")
    if cached is None:
        cached = {s.global_id: s.elevation for s in ctx.entities.storeys if s.elevation is not None}
        ctx.__dict__["_storey_levels"] = cached
    return cached


def _z(ctx: ChatContext, nid: str) -> float | None:
    node = ctx.nodes.get(nid)
    return _levels(ctx).get(node.storey_global_id or "") if node else None


def _step(ctx: ChatContext, a: str, b: str) -> float:
    pts = _points(ctx)
    pa, pb = pts.get(a), pts.get(b)
    flat = math.hypot(pa[0] - pb[0], pa[1] - pb[1]) if pa and pb else 0.0
    za, zb = _z(ctx, a), _z(ctx, b)
    rise = abs(za - zb) if za is not None and zb is not None else 0.0
    return math.hypot(flat, rise)


def _walk(ctx: ChatContext, drop: frozenset[str] = frozenset(), skip_kinds: frozenset[str] = frozenset()):
    """Live links with a length in metres on each one."""
    cache = ctx.__dict__.setdefault("_walk_cache", {})
    key = (drop, skip_kinds)
    if key in cache:
        return cache[key]
    adj = _adjacency(ctx, ALL_KINDS, drop)
    if skip_kinds:
        gone = {n for n in adj if (node := ctx.nodes.get(n)) is not None and node.kind in skip_kinds}
        adj = {n: {m for m in nbrs if m not in gone} for n, nbrs in adj.items() if n not in gone}
    out = {a: [(b, _step(ctx, a, b)) for b in nbrs] for a, nbrs in adj.items()}
    cache[key] = out
    return out


def _dijkstra(graph, sources) -> tuple[dict[str, float], dict[str, str]]:
    dist: dict[str, float] = {}
    prev: dict[str, str] = {}
    best: dict[str, float] = {}
    heap: list[tuple[float, str]] = []
    for s in sources:
        if s in graph and s not in best:
            best[s] = 0.0
            heap.append((0.0, s))
    heapq.heapify(heap)
    while heap:
        d, u = heapq.heappop(heap)
        if u in dist:
            continue
        dist[u] = d
        for v, w in graph[u]:
            nd = d + w
            if v not in dist and nd < best.get(v, math.inf):
                best[v] = nd
                prev[v] = u
                heapq.heappush(heap, (nd, v))
    return dist, prev


def _trace(prev: dict[str, str], end: str) -> list[str]:
    path = [end]
    while path[-1] in prev:
        path.append(prev[path[-1]])
    return path[::-1]


def _kind(ctx: ChatContext, nid: str) -> str | None:
    node = ctx.nodes.get(nid)
    return node.kind if node else None


def _storeys_of(ctx: ChatContext, path: list[str]) -> list[str]:
    names: list[str] = []
    for nid in path:
        node = ctx.nodes.get(nid)
        name = ctx.storey_name(node.storey_global_id) if node and node.storey_global_id else None
        if name and name not in names:
            names.append(name)
    return names


def walk_to_nearest(ctx: ChatContext, target: str) -> dict[str, float]:
    """Metres from every reachable node to its nearest live item of one kind."""
    cache = ctx.__dict__.setdefault("_to_nearest", {})
    if target not in cache:
        goals, _ = _members(ctx, target, None)
        cache[target] = _dijkstra(_walk(ctx), goals)[0]
    return cache[target]


def path_length(ctx: ChatContext, node_ids: list[str]) -> float | None:
    if len(node_ids) < 2:
        return 0.0 if node_ids else None
    return round(sum(_step(ctx, a, b) for a, b in zip(node_ids, node_ids[1:])), 1)


def _straight(ctx: ChatContext, a: str, b: str) -> float | None:
    pa, pb = _points(ctx).get(a), _points(ctx).get(b)
    if pa is None or pb is None:
        return None
    za, zb = _z(ctx, a), _z(ctx, b)
    rise = abs(za - zb) if za is not None and zb is not None else 0.0
    return round(math.sqrt((pa[0] - pb[0]) ** 2 + (pa[1] - pb[1]) ** 2 + rise**2), 1)


def _end(ctx: ChatContext, ref: str | None, pinned: str | None) -> tuple[str | None, dict | None]:
    if not ref:
        return pinned, None
    nid, matches = ctx.resolve(ref)
    if nid is None:
        return None, {"found": False, "query": ref, "matches": matches}
    if nid.startswith("storey:"):
        return None, {"found": False, "query": ref, "reason": "name a room, door, or stair rather than a whole storey"}
    return nid, None


def _room_links(ctx: ChatContext, blocked: set[str]) -> dict[str, list[tuple[str, str | None]]]:
    """Room -> (room, through which door/stair/lift, or None for an opening)."""
    bad = set(ctx.snapshot.excluded_edge_ids)
    adj: dict[str, set[str]] = {}
    for e in ctx.graph.edges:
        if e.kind not in ALL_KINDS or e.id in bad or e.source in blocked or e.target in blocked:
            continue
        adj.setdefault(e.source, set()).add(e.target)
        adj.setdefault(e.target, set()).add(e.source)
    out: dict[str, list[tuple[str, str | None]]] = {}
    for n, nbrs in adj.items():
        if _kind(ctx, n) == "space":
            for m in nbrs:
                if _kind(ctx, m) == "space":
                    out.setdefault(n, []).append((m, None))
            continue
        rooms = sorted(m for m in nbrs if _kind(ctx, m) == "space")
        for i, r in enumerate(rooms):
            for s in rooms[i + 1:]:
                out.setdefault(r, []).append((s, n))
                out.setdefault(s, []).append((r, n))
    return out


def _space_neighbours(ctx: ChatContext, nid: str) -> list[str]:
    bad = set(ctx.snapshot.excluded_edge_ids)
    out: list[str] = []
    for e in ctx.graph.edges:
        if e.kind not in ALL_KINDS or e.id in bad or nid not in (e.source, e.target):
            continue
        other = e.target if e.source == nid else e.source
        if _kind(ctx, other) == "space" and other not in out:
            out.append(other)
    return out


def _is_exit(ctx: ChatContext, nid: str) -> bool:
    if _kind(ctx, nid) != "door":
        return False
    rooms = {
        (e.target if e.source == nid else e.source)
        for e in ctx.graph.edges
        if e.kind == "space_door" and nid in (e.source, e.target)
    }
    return len(rooms) == 1


def neighbors(ctx: ChatContext, ref: str = "", count_only: bool = False, full: bool = False) -> dict:
    """Rooms one door, stair, or opening away; or the rooms a door or stair joins."""
    nid, matches = ctx.resolve(ref)
    if nid is None:
        return {"found": False, "query": ref, "matches": matches}
    node = ctx.nodes.get(nid)
    if node is None:
        return {"found": False, "query": ref, "reason": "neighbours need a room, door, stair, or lift"}
    base = {
        "found": True,
        "name": _name(ctx, nid),
        "kind": node.kind,
        "storey": ctx.storey_name(node.storey_global_id) if node.storey_global_id else None,
        "removed": nid in ctx.excluded,
        "count_only": count_only,
        "full": full,
    }
    if node.kind != "space":
        rooms = sorted(_space_neighbours(ctx, nid), key=lambda r: _name(ctx, r))
        rows = [{**_row(ctx, r), "removed": r in ctx.excluded} for r in rooms]
        return {**base, "mode": "item", "total": len(rows), "rooms": rows[:MAX_ROWS], "exit": _is_exit(ctx, nid)}
    rows: dict[str, dict] = {}
    for other, via in _room_links(ctx, set()).get(nid, []):
        row = rows.setdefault(other, {**_row(ctx, other), "via": [], "open_via": []})
        label = _name(ctx, via) if via else "an opening"
        if label not in row["via"]:
            row["via"].append(label)
        if (via is None or via not in ctx.excluded) and label not in row["open_via"]:
            row["open_via"].append(label)
    open_rows, closed = [], []
    for row in sorted(rows.values(), key=lambda r: r["name"]):
        live = row["open_via"] and row["node_id"] not in ctx.excluded and nid not in ctx.excluded
        (open_rows if live else closed).append(row)
    return {
        **base,
        "mode": "room",
        "total": len(open_rows),
        "rooms": open_rows[:MAX_ROWS],
        "closed": len(closed),
        "closed_rooms": [r["name"] for r in closed[:MAX_ROWS]],
    }


def locate(ctx: ChatContext, ref: str = "") -> dict:
    nid, matches = ctx.resolve(ref)
    if nid is None:
        return {"found": False, "query": ref, "matches": matches}
    if nid.startswith("storey:"):
        gid = nid.split(":", 1)[1]
        ordered = sorted(ctx.entities.storeys, key=lambda s: (s.elevation is None, s.elevation or 0.0))
        index = next(i for i, s in enumerate(ordered) if s.global_id == gid)
        return {
            "found": True,
            "kind": "storey",
            "name": ordered[index].name,
            "elevation": ordered[index].elevation,
            "position": index + 1,
            "storey_count": len(ordered),
        }
    node = ctx.nodes[nid]
    near = neighbors(ctx, nid)
    return {
        "found": True,
        "kind": node.kind,
        "name": _name(ctx, nid),
        "storey": ctx.storey_name(node.storey_global_id) if node.storey_global_id else None,
        "elevation": _z(ctx, nid),
        "removed": nid in ctx.excluded,
        "nested_parent": bool(node.nested_parent),
        "exit": _is_exit(ctx, nid),
        "neighbours": near.get("rooms", [])[:5],
        "neighbour_total": near.get("total", 0),
        "neighbour_mode": near.get("mode"),
    }


def distance(ctx: ChatContext, ref: str | None = None, other: str | None = None) -> dict:
    """Shortest walking distance between two items, through the live links."""
    a, miss = _end(ctx, ref, ctx.snapshot.origin_node_id)
    if miss:
        return miss
    b, miss = _end(ctx, other, ctx.snapshot.destination_node_id)
    if miss:
        return miss
    if not a or not b:
        return {"found": False, "reason": "no_route_endpoints"}
    out = {
        "found": True,
        "a": _name(ctx, a),
        "b": _name(ctx, b),
        "removed": [_name(ctx, n) for n in (a, b) if n in ctx.excluded],
        "straight_m": _straight(ctx, a, b),
        "reachable": False,
    }
    if out["removed"]:
        return out
    dist, prev = _dijkstra(_walk(ctx), [a])
    if b not in dist:
        return out
    path = _trace(prev, b)
    rooms = [n for n in path if _kind(ctx, n) == "space"]
    return {
        **out,
        "reachable": True,
        "metres": round(dist[b], 1),
        "seconds": round(dist[b] / WALK_SPEED_M_S),
        "hops": len(path) - 1,
        "rooms": [_name(ctx, n) for n in rooms[:MAX_ROWS]],
        "room_count": len(rooms),
        "storeys": _storeys_of(ctx, path),
        "guessed": _guessed(ctx, path),
        "node_ids": path,
    }


def within(
    ctx: ChatContext,
    ref: str = "",
    metres: float | None = None,
    steps: int | None = None,
    kind: str = "space",
    full: bool = False,
) -> dict:
    """Items within a walking distance, or rooms within a number of room-to-room steps."""
    start, miss = _end(ctx, ref, None)
    if miss or start is None:
        return miss or {"found": False, "query": ref}
    if metres is None and steps is None:
        steps = 1
    if metres is not None:
        limit = float(metres)
        targets = set(_members(ctx, kind, None)[0]) - {start}
        dist, _ = _dijkstra(_walk(ctx), [start])
        hits = sorted(
            ((n, round(d, 1)) for n, d in dist.items() if n in targets and d <= limit),
            key=lambda r: r[1],
        )
        unit = "m"
    else:
        kind = "space"
        limit = int(steps)
        links = _room_links(ctx, set(ctx.excluded))
        if _kind(ctx, start) == "space":
            depth = {start: 0}
        else:
            depth = {r: 1 for r in _space_neighbours(ctx, start) if r not in ctx.excluded}
        queue = deque(depth)
        while queue:
            cur = queue.popleft()
            if depth[cur] >= limit:
                continue
            for nxt, _via in links.get(cur, []):
                if nxt not in depth:
                    depth[nxt] = depth[cur] + 1
                    queue.append(nxt)
        hits = sorted(((n, d) for n, d in depth.items() if n != start), key=lambda r: (r[1], _name(ctx, r[0])))
        unit = "steps"
    return {
        "found": True,
        "from": _name(ctx, start),
        "kind": kind,
        "limit": limit,
        "unit": unit,
        "total": len(hits),
        "matches": [_row(ctx, n, v) for n, v in hits[:MAX_ROWS]],
        "full": full,
    }


def step_free(
    ctx: ChatContext,
    ref: str | None = None,
    other: str | None = None,
    storey: str | None = None,
    full: bool = False,
) -> dict:
    """Reach without any stair: lifts, doors, and openings only."""
    flat = _walk(ctx, skip_kinds=frozenset({"stair"}))
    walk = _walk(ctx)
    lifts = len(_members(ctx, "lift", None)[0])
    if ref and other:
        a, miss = _end(ctx, ref, None)
        if miss:
            return miss
        b, miss = _end(ctx, other, None)
        if miss:
            return miss
        normal = _dijkstra(walk, [a])[0].get(b)
        dist, prev = _dijkstra(flat, [a])
        used = [_name(ctx, n) for n in _trace(prev, b) if _kind(ctx, n) == "lift"] if b in dist else []
        return {
            "found": True,
            "mode": "pair",
            "a": _name(ctx, a),
            "b": _name(ctx, b),
            "metres": round(dist[b], 1) if b in dist else None,
            "normal_m": round(normal, 1) if normal is not None else None,
            "lifts_used": used,
            "lift_count": lifts,
        }
    if ref:
        a, miss = _end(ctx, ref, None)
        if miss:
            return miss
        level = set(_dijkstra(flat, [a])[0])
        stairs = set(_dijkstra(walk, [a])[0])
        need = sorted((n for n in stairs - level if _kind(ctx, n) == "space"), key=lambda n: _name(ctx, n))
        return {
            "found": True,
            "mode": "from",
            "from": _name(ctx, a),
            "storeys_step_free": _ordered_storeys(ctx, level),
            "storeys_with_stairs": _ordered_storeys(ctx, stairs),
            "need_stairs_count": len(need),
            "need_stairs": [_name(ctx, n) for n in need[:MAX_ROWS]],
            "lift_count": lifts,
            "full": full,
        }
    storey_gid, missing = _storey_filter(ctx, storey)
    if missing:
        return missing
    rooms, _ = _members(ctx, "space", storey_gid)
    exits, _ = _members(ctx, "exit", None)
    base = {
        "found": True,
        "storey": ctx.storey_name(storey_gid) if storey_gid else None,
        "total": len(rooms),
        "lift_count": lifts,
        "exit_count": len(exits),
        "full": full,
    }
    if exits:
        normal = set(_dijkstra(walk, exits)[0])
        level = set(_dijkstra(flat, exits)[0])
        need = [r for r in rooms if r in normal and r not in level]
        return {
            **base,
            "mode": "exits",
            "step_free": sum(1 for r in rooms if r in level),
            "need_stairs_count": len(need),
            "need_stairs": [_name(ctx, n) for n in need[:MAX_ROWS]],
            "unreachable": sum(1 for r in rooms if r not in normal),
        }
    plain = {n: {m for m, _w in nbrs} for n, nbrs in flat.items()}
    comp = _components(plain)
    pieces: dict[int, list[str]] = {}
    for r in rooms:
        pieces.setdefault(comp.get(r, -1), []).append(r)
    groups = sorted(pieces.values(), key=len, reverse=True)
    return {
        **base,
        "mode": "groups",
        "pieces": len(groups),
        "piece_storeys": [_ordered_storeys(ctx, set(g)) for g in groups[:MAX_ROWS]],
        "piece_sizes": [len(g) for g in groups[:MAX_ROWS]],
    }


def _ordered_storeys(ctx: ChatContext, ids) -> list[str]:
    gids = {ctx.nodes[n].storey_global_id for n in ids if n in ctx.nodes and ctx.nodes[n].storey_global_id}
    levels = _levels(ctx)
    ordered = sorted(gids, key=lambda g: (levels.get(g) is None, levels.get(g) or 0.0))
    return [ctx.storey_name(g) for g in ordered]


def _cut_counts(ctx: ChatContext, adj: dict[str, set[str]], rooms: set[str]) -> dict[str, int]:
    """For each node, how many rooms lose the largest remaining group if it goes (Tarjan, one pass)."""
    disc: dict[str, int] = {}
    low: dict[str, int] = {}
    sub: dict[str, int] = {}
    pieces: dict[str, list[int]] = {}
    total_of: dict[str, int] = {}
    timer = 0
    for root in adj:
        if root in disc:
            continue
        disc[root] = low[root] = timer
        timer += 1
        sub[root] = 1 if root in rooms else 0
        members = [root]
        stack = [(root, None, iter(adj[root]))]
        while stack:
            u, parent, it = stack[-1]
            advanced = False
            for v in it:
                if v not in disc:
                    disc[v] = low[v] = timer
                    timer += 1
                    sub[v] = 1 if v in rooms else 0
                    members.append(v)
                    stack.append((v, u, iter(adj[v])))
                    advanced = True
                    break
                if v != parent:
                    low[u] = min(low[u], disc[v])
            if advanced:
                continue
            stack.pop()
            if parent is None:
                continue
            low[parent] = min(low[parent], low[u])
            sub[parent] += sub[u]
            if parent == root or low[u] >= disc[parent]:
                pieces.setdefault(parent, []).append(sub[u])
        for m in members:
            total_of[m] = sub[root]
    cut: dict[str, int] = {}
    for u, parts in pieces.items():
        rest = total_of[u] - (1 if u in rooms else 0) - sum(parts)
        sizes = parts + ([rest] if rest > 0 else [])
        lost = sum(sizes) - max(sizes)
        if lost > 0:
            cut[u] = lost
    return cut


def _rooms_cut_by(ctx: ChatContext, nid: str) -> list[str]:
    adj = _adjacency(ctx, ALL_KINDS, frozenset({nid}))
    comp = _components(adj)
    before = _components(_adjacency(ctx, ALL_KINDS))
    home = before.get(nid)
    rooms = [n for n in adj if _kind(ctx, n) == "space" and before.get(n) == home]
    sizes: dict[int, int] = {}
    for r in rooms:
        sizes[comp[r]] = sizes.get(comp[r], 0) + 1
    if not sizes:
        return []
    main = max(sizes, key=lambda k: sizes[k])
    return sorted((r for r in rooms if comp[r] != main), key=lambda r: _name(ctx, r))


def critical_points(
    ctx: ChatContext,
    kind: str | None = None,
    storey: str | None = None,
    top: int = 5,
    full: bool = False,
) -> dict:
    """Single doors, stairs, or rooms whose removal would cut rooms off from the rest."""
    storey_gid, missing = _storey_filter(ctx, storey)
    if missing:
        return missing
    adj = _adjacency(ctx, ALL_KINDS)
    rooms = {n for n in adj if _kind(ctx, n) == "space"}
    cut = _cut_counts(ctx, adj, rooms)
    kinds = {"exit": "door"}.get(kind or "", kind)
    rows = [
        (n, c)
        for n, c in cut.items()
        if (kinds is None or _kind(ctx, n) == kinds)
        and (storey_gid is None or (ctx.nodes[n].storey_global_id == storey_gid))
    ]
    rows.sort(key=lambda r: (-r[1], _name(ctx, r[0])))
    shown = rows if full else rows[: max(1, int(top))]
    worst = _rooms_cut_by(ctx, rows[0][0]) if rows else []
    return {
        "found": True,
        "kind": kinds,
        "storey": ctx.storey_name(storey_gid) if storey_gid else None,
        "total": len(rows),
        "items": [{**_row(ctx, n, c), "kind": _kind(ctx, n)} for n, c in shown[:MAX_ROWS]],
        "worst_cut": [_name(ctx, n) for n in worst[:MAX_ROWS]],
        "worst_cut_count": len(worst),
        "full": full,
    }


def evacuation_load(
    ctx: ChatContext,
    target: str = "exit",
    kind: str | None = None,
    top: int = 5,
    full: bool = False,
) -> dict:
    """Every live room walks to its nearest target. Count the rooms and floor area through each item."""
    goals, _ = _members(ctx, target, None)
    rooms, _ = _members(ctx, "space", None)
    base = {"found": True, "target": target, "target_count": len(goals), "room_count": len(rooms), "full": full}
    if not goals:
        return {**base, "items": [], "busiest": [], "unreached": len(rooms)}
    dist, prev = _dijkstra(_walk(ctx), goals)
    areas = _space_areas(ctx)
    load: dict[str, list[float]] = {}
    unreached = 0
    for r in rooms:
        if r not in dist:
            unreached += 1
            continue
        area = areas.get(ctx.nodes[r].global_id, 0.0)
        cur: str | None = prev.get(r)
        while cur is not None:
            slot = load.setdefault(cur, [0, 0.0])
            slot[0] += 1
            slot[1] += area
            cur = prev.get(cur)
    goal_set = set(goals)

    def rows(pick) -> list[dict]:
        found = [(n, v) for n, v in load.items() if pick(n)]
        found.sort(key=lambda r: (-r[1][0], -r[1][1], _name(ctx, r[0])))
        limit = MAX_ROWS if full else max(1, int(top))
        return [{**_row(ctx, n), "rooms": int(v[0]), "area": round(v[1], 1)} for n, v in found[:limit]]

    focus = kind or target
    targets = rows(lambda n: n in goal_set)
    if focus == target:
        busiest = targets
    elif focus == "exit":
        busiest = rows(lambda n: _is_exit(ctx, n))
    else:
        busiest = rows(lambda n: _kind(ctx, n) == focus and n not in goal_set)
    return {**base, "focus": focus, "items": targets, "busiest": busiest, "unreached": unreached}


def alternative_route(ctx: ChatContext, origin: str | None = None, destination: str | None = None) -> dict:
    """A second route that avoids the first one's doors and stairs, and the items every route needs."""
    o, miss = _end(ctx, origin, ctx.snapshot.origin_node_id)
    if miss:
        return miss
    d, miss = _end(ctx, destination, ctx.snapshot.destination_node_id)
    if miss:
        return miss
    if not o or not d:
        return {"found": False, "reason": "no_route_endpoints"}
    blocked = list(ctx.snapshot.excluded_node_ids)
    edges = list(ctx.snapshot.excluded_edge_ids)

    def route(extra: list[str]):
        try:
            r = find_shortest_path(ctx.graph, o, d, blocked_node_ids=blocked + extra, blocked_edge_ids=edges)
        except RoutingError:
            return None
        return r if r.found else None

    first = route([])
    base = {"found": True, "origin": _name(ctx, o), "destination": _name(ctx, d)}
    if first is None:
        return {**base, "reachable": False}
    inner = first.node_ids[1:-1]
    unavoidable = [n for n in inner if route([n]) is None]
    swap = [n for n in inner if _kind(ctx, n) in ("door", "stair", "lift") and n not in unavoidable]
    second = route(swap) if swap else None
    if second is not None and second.node_ids == first.node_ids:
        second = None
    return {
        **base,
        "reachable": True,
        "first_hops": first.hops,
        "first_m": path_length(ctx, first.node_ids),
        "first_via": [_name(ctx, n) for n in inner if _kind(ctx, n) in ("door", "stair", "lift")][:MAX_ROWS],
        "second_hops": second.hops if second else None,
        "second_m": path_length(ctx, second.node_ids) if second else None,
        "second_via": [_name(ctx, n) for n in second.node_ids[1:-1] if _kind(ctx, n) in ("door", "stair", "lift")][:MAX_ROWS]
        if second
        else [],
        "unavoidable": [_name(ctx, n) for n in unavoidable[:MAX_ROWS]],
        "unavoidable_count": len(unavoidable),
    }


PATH_TOOLS = {
    "neighbors": neighbors,
    "locate": locate,
    "distance": distance,
    "within": within,
    "step_free": step_free,
    "critical_points": critical_points,
    "evacuation_load": evacuation_load,
    "alternative_route": alternative_route,
}
