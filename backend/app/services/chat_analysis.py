"""Higher-order answers: rank, total, compare, connectivity, removal, nearest.

Each one is a fixed operation on a set of records the question names. The
sentence supplies the set (kind and storey), the operation, and the column;
Python computes the result on the same graph and removals the route uses.
"""

from __future__ import annotations

import math
from collections import deque

from app.services.chat_tools import (
    MAX_ROWS,
    ChatContext,
    _exit_rows,
    _node_name,
    _open_ifc,
    _resolve_storey,
)
from app.services.graph_geometry import _polygon_area

WALK_KINDS = frozenset({"space_door", "vertical"})
"""Door and stair/lift links. A space heal joins two rooms without a door."""
ALL_KINDS = frozenset({"space_door", "vertical", "space_space"})

METRICS_BY_KIND = {
    "space": ("area", "perimeter", "connections"),
    "door": ("width", "height", "connections"),
    "exit": ("width", "height", "connections"),
    "stair": ("connections",),
    "lift": ("connections",),
    "storey": ("elevation", "rooms", "doors", "area", "height"),
}
WALK_METRICS = {"exit_m": "exit", "stair_m": "stair", "lift_m": "lift"}
"""Walking metres from a room to its nearest live exit, stair, or lift."""


def _no_values(metric: str) -> str:
    if metric in WALK_METRICS:
        return f"there are no live {WALK_METRICS[metric]}s in the graph to walk to"
    if metric == "height":
        return "the data has no height for these items"
    return f"no {metric} values for these items"


def _storey_filter(ctx: ChatContext, storey: str | None) -> tuple[str | None, dict | None]:
    if not storey:
        return None, None
    gid = _resolve_storey(ctx, storey)
    if gid is None:
        return None, {"found": False, "query": storey, "reason": "storey_not_found"}
    return gid, None


def _members(ctx: ChatContext, kind: str, storey_gid: str | None) -> tuple[list[str], int]:
    """Live ids of one kind, and how many of that kind are removed."""
    if kind == "storey":
        return [f"storey:{s.global_id}" for s in ctx.entities.storeys], 0
    if kind == "exit":
        ids = [r["node_id"] for r in _exit_rows(ctx, storey_gid)]
    else:
        ids = [
            n.id
            for n in ctx.graph.nodes
            if n.kind == kind and (storey_gid is None or n.storey_global_id == storey_gid)
        ]
    live = [i for i in ids if i not in ctx.excluded]
    return live, len(ids) - len(live)


def _name(ctx: ChatContext, nid: str) -> str:
    if nid.startswith("storey:"):
        return ctx.storey_name(nid.split(":", 1)[1]) or nid
    return _node_name(ctx, nid)


def _row(ctx: ChatContext, nid: str, value=None) -> dict:
    node = ctx.nodes.get(nid)
    return {
        "node_id": nid,
        "name": _name(ctx, nid),
        "storey": ctx.storey_name(node.storey_global_id) if node and node.storey_global_id else None,
        "value": value,
    }


def _adjacency(ctx: ChatContext, kinds, also_removed: frozenset[str] = frozenset()) -> dict[str, set[str]]:
    blocked = ctx.excluded | also_removed
    bad_edges = set(ctx.snapshot.excluded_edge_ids)
    adj: dict[str, set[str]] = {n.id: set() for n in ctx.graph.nodes if n.id not in blocked}
    for e in ctx.graph.edges:
        if e.kind not in kinds or e.id in bad_edges:
            continue
        if e.source in adj and e.target in adj:
            adj[e.source].add(e.target)
            adj[e.target].add(e.source)
    return adj


def _components(adj: dict[str, set[str]]) -> dict[str, int]:
    comp: dict[str, int] = {}
    for start in adj:
        if start in comp:
            continue
        index = len(set(comp.values()))
        comp[start] = index
        queue = deque([start])
        while queue:
            cur = queue.popleft()
            for nxt in adj[cur]:
                if nxt not in comp:
                    comp[nxt] = index
                    queue.append(nxt)
    return comp


def _groups(ids: list[str], comp: dict[str, int]) -> list[list[str]]:
    by: dict[int, list[str]] = {}
    for nid in ids:
        by.setdefault(comp.get(nid, -1 - len(by)), []).append(nid)
    return sorted(by.values(), key=len, reverse=True)


def _hops(adj: dict[str, set[str]], start: str) -> dict[str, int]:
    if start not in adj:
        return {}
    dist = {start: 0}
    queue = deque([start])
    while queue:
        cur = queue.popleft()
        for nxt in adj[cur]:
            if nxt not in dist:
                dist[nxt] = dist[cur] + 1
                queue.append(nxt)
    return dist


def _space_areas(ctx: ChatContext) -> dict[str, float]:
    cached = ctx.__dict__.get("_space_areas")
    if cached is None:
        cached = {}
        for s in (ctx.footprints.spaces if ctx.footprints else []):
            if len(s.polygon) >= 3 and not s.incomplete:
                cached[s.global_id] = round(_polygon_area(s.polygon), 2)
        ctx.__dict__["_space_areas"] = cached
    return cached


def _plan_point(ctx: ChatContext, nid: str) -> tuple[float, float] | None:
    fp = ctx.footprints
    node = ctx.nodes.get(nid)
    if fp is None or node is None:
        return None
    gid = node.global_id
    if node.kind == "door":
        door = next((d for d in fp.doors if d.global_id == gid), None)
        return (door.point.x, door.point.y) if door and door.point else None
    rings = fp.spaces if node.kind == "space" else fp.stairs if node.kind == "stair" else []
    item = next((r for r in rings if r.global_id == gid), None)
    if item is None or len(item.polygon) < 3:
        return None
    return (
        sum(p.x for p in item.polygon) / len(item.polygon),
        sum(p.y for p in item.polygon) / len(item.polygon),
    )


def _door_size(ctx: ChatContext, gid: str, metric: str) -> float | None:
    ifc = _open_ifc(ctx)
    if ifc is not None:
        try:
            ent = ifc.by_guid(gid)
        except RuntimeError:
            ent = None
        value = getattr(ent, "OverallWidth" if metric == "width" else "OverallHeight", None) if ent else None
        if isinstance(value, (int, float)):
            import ifcopenshell.util.unit as unit

            return round(float(value) * float(unit.calculate_unit_scale(ifc) or 1.0), 3)
    if metric == "width" and ctx.footprints:
        door = next((d for d in ctx.footprints.doors if d.global_id == gid), None)
        if door and len(door.segment) >= 2:
            a, b = door.segment[0], door.segment[-1]
            return round(math.hypot(b.x - a.x, b.y - a.y), 3)
    return None


def _neighbor_count(ctx: ChatContext, nid: str, kind: str) -> int:
    """How many live neighbours of one kind this node has."""
    blocked = set(ctx.snapshot.excluded_edge_ids)
    seen: set[str] = set()
    for edge in ctx.graph.edges:
        if edge.id in blocked or nid not in (edge.source, edge.target):
            continue
        other = edge.target if edge.source == nid else edge.source
        if other in ctx.excluded or other in seen:
            continue
        node = ctx.nodes.get(other)
        if node and node.kind == kind:
            seen.add(other)
    return len(seen)


def _storey_counts(ctx: ChatContext, member: str) -> list[tuple[str, float]]:
    """Live items of one kind per storey. A stair or lift counts on every storey it reaches."""
    serving = None
    if member in ("stair", "lift"):
        from app.services.chat_overview import _serving

        serving = _serving(ctx)
    rows = []
    for storey in ctx.entities.storeys:
        if serving is not None:
            count = sum(
                1 for n, reached in serving.items()
                if storey.global_id in reached and ctx.nodes[n].kind == member and n not in ctx.excluded
            )
        else:
            count = len(_members(ctx, member, storey.global_id)[0])
        rows.append((f"storey:{storey.global_id}", float(count)))
    return rows


def _storey_metric(ctx: ChatContext, gid: str, metric: str) -> float | None:
    storey = next((s for s in ctx.entities.storeys if s.global_id == gid), None)
    if storey is None:
        return None
    if metric == "elevation":
        return storey.elevation
    if metric == "rooms":
        return float(len(_members(ctx, "space", gid)[0]))
    if metric == "doors":
        return float(len(_members(ctx, "door", gid)[0]))
    if metric == "exits":
        return float(len(_members(ctx, "exit", gid)[0]))
    if metric == "area":
        areas = _space_areas(ctx)
        values = [areas[ctx.nodes[n].global_id] for n in _members(ctx, "space", gid)[0] if ctx.nodes[n].global_id in areas]
        return round(sum(values), 2) if values else None
    if metric == "height":
        from app.services.chat_overview import _height_to_next
        return _height_to_next(ctx, gid)
    return None


def _perimeter(ctx: ChatContext, gid: str) -> float | None:
    by_gid = ctx.__dict__.get("_space_fp")
    if by_gid is None:
        by_gid = {s.global_id: s for s in (ctx.footprints.spaces if ctx.footprints else [])}
        ctx.__dict__["_space_fp"] = by_gid
    space = by_gid.get(gid)
    if space is None or len(space.polygon) < 3 or space.incomplete:
        return None
    ring = space.polygon
    return round(sum(math.hypot(b.x - a.x, b.y - a.y) for a, b in zip(ring, ring[1:] + ring[:1])), 2)


def _metric(ctx: ChatContext, nid: str, metric: str, adj: dict[str, set[str]]) -> float | None:
    if nid.startswith("storey:"):
        return _storey_metric(ctx, nid.split(":", 1)[1], metric)
    node = ctx.nodes.get(nid)
    if node is None:
        return None
    if metric == "connections":
        return len(adj.get(nid, ()))
    if metric == "doors":
        return _neighbor_count(ctx, nid, "door")
    if metric == "stairs":
        return _neighbor_count(ctx, nid, "stair")
    if metric == "area":
        return _space_areas(ctx).get(node.global_id) if node.kind == "space" else None
    if metric == "perimeter":
        return _perimeter(ctx, node.global_id) if node.kind == "space" else None
    if metric in ("width", "height"):
        return _door_size(ctx, node.global_id, metric) if node.kind == "door" else None
    if metric in WALK_METRICS:
        from app.services.chat_paths import walk_to_nearest

        value = walk_to_nearest(ctx, WALK_METRICS[metric]).get(nid)
        return round(value, 1) if value is not None else None
    return None


def _scored(ctx: ChatContext, ids: list[str], metric: str) -> list[tuple[str, float]]:
    adj = _adjacency(ctx, ALL_KINDS)
    return [(nid, v) for nid in ids if (v := _metric(ctx, nid, metric, adj)) is not None]


def rank(
    ctx: ChatContext,
    kind: str = "space",
    metric: str = "area",
    direction: str = "max",
    storey: str | None = None,
    top: int = 1,
    place: int | None = None,
    ref: str | None = None,
    full: bool = False,
    member: str | None = None,
) -> dict:
    storey_gid, missing = _storey_filter(ctx, storey)
    if missing:
        return missing
    if metric == "count":
        ids = [f"storey:{s.global_id}" for s in ctx.entities.storeys]
        scored = _storey_counts(ctx, member or "space")
        removed = 0
    else:
        ids, removed = _members(ctx, kind, storey_gid)
        scored = _scored(ctx, ids, metric)
    if not scored:
        return {"found": False, "query": f"{metric} of {kind}", "reason": _no_values(metric)}
    scored.sort(key=lambda r: r[1], reverse=direction == "max")
    place_n = int(place) if place else 0
    if place_n:
        if place_n > len(scored):
            return {"found": False, "query": f"{metric} of {kind}", "reason": f"only {len(scored)} have a {metric}"}
        value = scored[place_n - 1][1]
        winners = [r for r in scored if r[1] == value]
        top = place_n
    else:
        top = max(1, int(top))
        cut = scored[min(top, len(scored)) - 1][1]
        winners = [r for r in scored if (r[1] >= cut if direction == "max" else r[1] <= cut)]
    out = {
        "found": True,
        "kind": kind,
        "metric": metric,
        "direction": direction,
        "storey": ctx.storey_name(storey_gid) if storey_gid else None,
        "top": top,
        "place": place_n or None,
        "compared": len(scored),
        "without_value": len(ids) - len(scored),
        "removed_left_out": removed,
        "member": member,
        "winners": [_row(ctx, nid, v) for nid, v in winners[:MAX_ROWS]],
        "full": full,
    }
    if full:
        out["ranking"] = [_row(ctx, nid, v) for nid, v in scored[:MAX_ROWS]]
    if ref:
        nid, _ = ctx.resolve(ref)
        position = next((i for i, (sid, _v) in enumerate(scored, 1) if sid == nid), None)
        out["ref"] = {"name": _name(ctx, nid) if nid else ref, "position": position}
    return out


def aggregate(
    ctx: ChatContext,
    op: str = "total",
    kind: str = "space",
    metric: str = "area",
    storey: str | None = None,
) -> dict:
    storey_gid, missing = _storey_filter(ctx, storey)
    if missing:
        return missing
    ids, removed = _members(ctx, kind, storey_gid)
    values = [v for _nid, v in _scored(ctx, ids, metric)]
    if not values:
        return {"found": False, "query": f"{metric} of {kind}", "reason": _no_values(metric)}
    return {
        "found": True,
        "op": op,
        "kind": kind,
        "metric": metric,
        "storey": ctx.storey_name(storey_gid) if storey_gid else None,
        "count": len(values),
        "without_value": len(ids) - len(values),
        "removed_left_out": removed,
        "value": round(sum(values) if op == "total" else sum(values) / len(values), 3),
        "min": round(min(values), 3),
        "max": round(max(values), 3),
    }


def compare(ctx: ChatContext, refs: list[str] | None = None, metric: str | None = None) -> dict:
    rows = []
    adj = _adjacency(ctx, ALL_KINDS)
    for ref in refs or []:
        nid, _ = ctx.resolve(ref)
        if nid is None:
            continue
        node = ctx.nodes.get(nid)
        kind = node.kind if node else "storey"
        metrics = (metric,) if metric else METRICS_BY_KIND.get(kind, ("connections",))
        rows.append(
            {
                **_row(ctx, nid),
                "values": {m: _metric(ctx, nid, m, adj) for m in metrics},
            }
        )
    if len(rows) < 2:
        return {"found": False, "query": " and ".join(refs or []), "reason": "needs two named items"}
    leaders = {}
    for m in rows[0]["values"]:
        have = [r for r in rows if r["values"].get(m) is not None]
        if len(have) >= 2:
            best = max(r["values"][m] for r in have)
            leaders[m] = [r["name"] for r in have if r["values"][m] == best]
    return {"found": True, "metric": metric, "items": rows, "leaders": leaders}


def connectivity(
    ctx: ChatContext,
    kind: str = "space",
    storey: str | None = None,
    ref: str | None = None,
    other: str | None = None,
    target: str | None = None,
    full: bool = False,
    list_group: bool = False,
) -> dict:
    walk = _adjacency(ctx, WALK_KINDS)
    healed = _adjacency(ctx, ALL_KINDS)
    heal_comp = _components(healed)

    if ref and not other:
        a, matches = ctx.resolve(ref)
        if a is None:
            return {"found": False, "query": ref, "matches": matches}
        rooms, _ = _members(ctx, "space", None)
        groups = _groups(rooms, heal_comp)
        main = set(groups[0]) if groups else set()
        mine = [n for n in rooms if a not in ctx.excluded and heal_comp.get(n) == heal_comp.get(a) and n != a]
        raw = [e for e in ctx.graph.edges if a in (e.source, e.target) and e.kind in ALL_KINDS]
        return {
            "found": True,
            "mode": "one",
            "a": _name(ctx, a),
            "removed": a in ctx.excluded,
            "in_main": bool(main) and a not in ctx.excluded and heal_comp.get(a) == heal_comp.get(groups[0][0]),
            "main_size": len(main),
            "group_size": len(mine) + 1,
            "group": [_name(ctx, n) for n in mine[:MAX_ROWS]],
            "link_count": len(raw),
            "live_links": len(healed.get(a, ())),
            "list_group": list_group,
            "full": full,
        }

    if ref and other:
        a, _ = ctx.resolve(ref)
        b, _ = ctx.resolve(other)
        if a is None or b is None:
            return {"found": False, "query": ref if a is None else other, "matches": []}
        hops = _hops(walk, a).get(b)
        heal_hops = _hops(healed, b).get(a) if hops is None else None
        return {
            "found": True,
            "mode": "pair",
            "a": _name(ctx, a),
            "b": _name(ctx, b),
            "removed": [n for n in (a, b) if n in ctx.excluded],
            "hops": hops,
            "heal_hops": heal_hops,
        }

    storey_gid, missing = _storey_filter(ctx, storey)
    if missing:
        return missing
    ids, removed = _members(ctx, kind, storey_gid)
    if not ids:
        return {"found": False, "query": kind, "reason": "no live items in that set"}
    base = {
        "found": True,
        "kind": kind,
        "storey": ctx.storey_name(storey_gid) if storey_gid else None,
        "total": len(ids),
        "removed_left_out": removed,
        "full": full,
    }

    if target:
        goals, _ = _members(ctx, target, None)
        heal_goal = {heal_comp[g] for g in goals if g in heal_comp}
        missed = [n for n in ids if heal_comp.get(n) not in heal_goal and n not in goals]
        return {
            **base,
            "mode": "target",
            "target": target,
            "target_count": len(goals),
            "unreached": [_name(ctx, n) for n in missed[:MAX_ROWS]],
            "unreached_count": len(missed),
            "via_heal": [],
        }

    # Same links the geometry graph draws, including green room-to-room openings.
    groups = _groups(ids, heal_comp)
    main = groups[0]
    rest = [n for g in groups[1:] for n in g]
    main_heal = heal_comp.get(main[0])
    return {
        **base,
        "mode": "group",
        "pieces": len(groups),
        "main_size": len(main),
        "cut_off": [_name(ctx, n) for n in rest[:MAX_ROWS]],
        "cut_off_count": len(rest),
        "via_heal": [_name(ctx, n) for n in rest if heal_comp.get(n) == main_heal][:MAX_ROWS],
        "no_links": [_name(ctx, n) for n in rest if not healed.get(n)][:MAX_ROWS],
        "piece_sizes": [len(g) for g in groups[:MAX_ROWS]],
        "piece_names": [[_name(ctx, n) for n in g[:MAX_ROWS]] for g in groups[:MAX_ROWS]],
    }


def what_if_removed(
    ctx: ChatContext,
    ref: str = "",
    refs: list[str] | None = None,
    kind: str = "space",
    storey: str | None = None,
    target: str | None = None,
    full: bool = False,
) -> dict:
    gone: list[str] = []
    for item in ([ref] if ref else []) + list(refs or []):
        nid, matches = ctx.resolve(item)
        if nid is None:
            return {"found": False, "query": item, "matches": matches}
        if nid not in gone:
            gone.append(nid)
    if not gone:
        return {"found": False, "query": ref, "reason": "name what to remove"}
    storey_gid, missing = _storey_filter(ctx, storey)
    if missing:
        return missing
    drop = frozenset(gone)
    ids, _removed = _members(ctx, kind, storey_gid)
    ids = [i for i in ids if i not in drop]
    before = _components(_adjacency(ctx, ALL_KINDS))
    after = _components(_adjacency(ctx, ALL_KINDS, drop))
    groups_before = _groups(ids, before)
    groups_after = _groups(ids, after)
    out = {
        "found": True,
        "removed": _name(ctx, gone[0]),
        "removed_all": [_name(ctx, n) for n in gone],
        "already_removed": all(n in ctx.excluded for n in gone),
        "kind": kind,
        "storey": ctx.storey_name(storey_gid) if storey_gid else None,
        "pieces_before": len(groups_before),
        "pieces_after": len(groups_after),
        "target": target,
        "full": full,
    }
    if target:
        goals, _ = _members(ctx, target, None)
        reach_before = {before[g] for g in goals if g in before}
        reach_after = {after[g] for g in goals if g not in drop and g in after}
        lost = [n for n in ids if before.get(n) in reach_before and after.get(n) not in reach_after]
        return {**out, "newly_cut": [_name(ctx, n) for n in lost[:MAX_ROWS]], "newly_cut_count": len(lost)}
    newly_cut: list[str] = []
    for group in groups_before:
        parts = _groups(group, after)
        newly_cut += [n for part in parts[1:] for n in part]
    return {**out, "newly_cut": [_name(ctx, n) for n in newly_cut[:MAX_ROWS]], "newly_cut_count": len(newly_cut)}


def nearest(ctx: ChatContext, ref: str = "", target: str = "stair", full: bool = False) -> dict:
    start, matches = ctx.resolve(ref)
    if start is None:
        return {"found": False, "query": ref, "matches": matches}
    goals, _ = _members(ctx, target, None)
    goals = [g for g in goals if g != start]
    dist = _hops(_adjacency(ctx, ALL_KINDS), start)
    origin = _plan_point(ctx, start)

    def plan(nid: str) -> float | None:
        p = _plan_point(ctx, nid)
        if origin is None or p is None:
            return None
        return round(math.hypot(p[0] - origin[0], p[1] - origin[1]), 2)

    reached = sorted(
        ((g, dist[g], plan(g)) for g in goals if g in dist),
        key=lambda r: (r[1], r[2] if r[2] is not None else math.inf),
    )
    if not reached:
        return {
            "found": True,
            "from": _name(ctx, start),
            "target": target,
            "results": [],
            "target_count": len(goals),
            "full": full,
        }
    return {
        "found": True,
        "from": _name(ctx, start),
        "target": target,
        "target_count": len(goals),
        "results": [
            {**_row(ctx, g), "hops": h, "plan_m": d}
            for g, h, d in reached[: MAX_ROWS if full else 3]
        ],
        "full": full,
    }


_OPS = {
    "gt": lambda a, b: a > b,
    "gte": lambda a, b: a >= b,
    "lt": lambda a, b: a < b,
    "lte": lambda a, b: a <= b,
    "eq": lambda a, b: a == b,
}


def select(
    ctx: ChatContext,
    kind: str = "space",
    metric: str = "doors",
    op: str = "gt",
    value: float = 0,
    storey: str | None = None,
    member: str | None = None,
    count_only: bool = False,
    full: bool = False,
) -> dict:
    """Keep the rows whose metric passes a comparison, then count or list them."""
    storey_gid, missing = _storey_filter(ctx, storey)
    if missing:
        return missing
    check = _OPS.get(op)
    if check is None:
        return {"found": False, "query": op, "reason": "unknown comparison"}
    limit = float(value)
    if metric == "count":
        scored = _storey_counts(ctx, member or "space")
        removed = 0
    else:
        ids, removed = _members(ctx, kind, storey_gid)
        scored = _scored(ctx, ids, metric)
    matched = [(nid, v) for nid, v in scored if check(v, limit)]
    return {
        "found": True,
        "kind": "storey" if metric == "count" else kind,
        "metric": metric,
        "member": member,
        "op": op,
        "value": limit,
        "storey": ctx.storey_name(storey_gid) if storey_gid else None,
        "compared": len(scored),
        "without_value": 0 if metric == "count" else len(ids) - len(scored),
        "removed_left_out": removed,
        "total": len(matched),
        "count_only": count_only,
        "full": full,
        "matches": [_row(ctx, nid, v) for nid, v in matched[:MAX_ROWS]],
    }


ANALYSIS_TOOLS = {
    "rank": rank,
    "select": select,
    "aggregate": aggregate,
    "compare": compare,
    "connectivity": connectivity,
    "what_if_removed": what_if_removed,
    "nearest": nearest,
}
