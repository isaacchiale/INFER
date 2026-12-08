"""Deterministic chat tools over derived data. Ids, names, methods, counts — never rings."""

from __future__ import annotations

import re
import threading
from collections import Counter
from dataclasses import dataclass, field
from functools import cached_property

from app.config import Settings
from app.schemas.entities import EntitiesExtract
from app.schemas.footprints import FootprintsDocument
from app.schemas.graph import ConnectivityGraph, GraphEdge, GraphNode
from app.services import storage
from app.services.graph_geometry import (
    _all_complete_spaces,
    _pick_best_space_for_stair,
    _polygon_area,
    _space_aabb,
    _stair_candidate_storeys,
    door_heal_decision,
)
from app.services.routing import RoutingError, find_shortest_path

MAX_ROWS = 40


@dataclass
class Snapshot:
    graph_variant: str = "geometry"
    excluded_node_ids: list[str] = field(default_factory=list)
    excluded_edge_ids: list[str] = field(default_factory=list)
    origin_node_id: str | None = None
    destination_node_id: str | None = None


class ChatContext:
    """Derived files for one model, loaded on first use for one request."""

    def __init__(self, settings: Settings, model_id: str, snapshot: Snapshot):
        self.settings = settings
        self.model_id = model_id
        self.snapshot = snapshot

    @cached_property
    def entities(self) -> EntitiesExtract:
        return storage.read_entities(self.settings, self.model_id)

    @cached_property
    def footprints(self) -> FootprintsDocument | None:
        try:
            return storage.read_footprints(self.settings, self.model_id)
        except storage.ModelNotFoundError:
            return None

    @cached_property
    def graph(self) -> ConnectivityGraph:
        return storage.read_graph(self.settings, self.model_id, self.snapshot.graph_variant)

    @cached_property
    def ifc_graph(self) -> ConnectivityGraph:
        return storage.read_graph(self.settings, self.model_id, "ifc")

    @cached_property
    def nodes(self) -> dict[str, GraphNode]:
        return {n.id: n for n in self.graph.nodes}

    @cached_property
    def storey_names(self) -> dict[str, str]:
        return {s.global_id: s.name for s in self.entities.storeys}

    @cached_property
    def excluded(self) -> set[str]:
        return set(self.snapshot.excluded_node_ids)

    def storey_name(self, gid: str | None) -> str | None:
        return self.storey_names.get(gid or "", gid)

    def label(self, node_id: str) -> str:
        n = self.nodes.get(node_id)
        return f"{n.name or n.global_id} ({node_id})" if n else node_id

    def _catalog(self) -> list[tuple[str, str, str, str | None]]:
        """(node_id, kind, name, storey_gid) for every graph node plus storeys."""
        rows = [(n.id, n.kind, n.name, n.storey_global_id) for n in self.graph.nodes]
        rows += [(f"storey:{s.global_id}", "storey", s.name, None) for s in self.entities.storeys]
        return rows

    def resolve(self, ref: str | None) -> tuple[str | None, list[str]]:
        """Node id for a node id, GlobalId, or name. Second value lists ambiguous matches."""
        if not ref:
            return None, []
        ref = str(ref).strip()
        rows = self._catalog()
        for nid, _, _, _ in rows:
            if nid == ref or nid.split(":", 1)[-1] == ref:
                return nid, []
        low = ref.lower()
        exact = [nid for nid, _, name, _ in rows if name and name.lower() == low]
        if len(exact) == 1:
            return exact[0], []
        hits = exact or [nid for nid, _, name, _ in rows if name and low in name.lower()]
        if len(hits) == 1:
            return hits[0], []
        return None, hits[:MAX_ROWS]


def _not_found(ref, matches: list[str]) -> dict:
    return {"found": False, "query": ref, "matches": matches}


def list_storeys(ctx: ChatContext) -> dict:
    counts = Counter(s.storey_global_id for s in ctx.entities.spaces)
    storeys = sorted(
        ctx.entities.storeys, key=lambda s: (s.elevation is None, s.elevation or 0.0)
    )
    return {
        "found": bool(storeys),
        "storeys": [
            {
                "id": s.global_id,
                "name": s.name,
                "elevation_m": s.elevation,
                "space_count": counts.get(s.global_id, 0),
            }
            for s in storeys
        ],
    }


def _resolve_storey(ctx: ChatContext, ref: str | None) -> str | None:
    if not ref:
        return None
    low = str(ref).strip().lower()
    for s in ctx.entities.storeys:
        if s.global_id == ref or (s.name or "").lower() == low:
            return s.global_id
    hits = [s.global_id for s in ctx.entities.storeys if low in (s.name or "").lower()]
    return hits[0] if len(hits) == 1 else None


ROOM_CATEGORIES = {
    "toilet": ("toilet", "wc", "w.c", "restroom", "lavator", "washroom", "bath", "shower", "sanit"),
    "kitchen": ("kitchen", "pantry"),
    "office": ("office",),
    "bedroom": ("bedroom", "bed room", "sleep"),
    "living room": ("living", "lounge"),
    "corridor": ("corridor", "hallway", "passage", "gang", "flur"),
    "lobby": ("lobby", "foyer", "vestibule", "entrance", "entry", "reception"),
    "storage": ("store", "storage", "closet", "sto"),
    "plant room": ("plant", "mech", "elect", "riser", "shaft", "chase", "service"),
    "meeting room": ("meeting", "conference", "board"),
    "classroom": ("class", "lecture", "lab", "seminar"),
    "parking": ("parking", "garage", "carlot", "car park", "bicycle"),
    "refuse room": ("refuse", "bin", "rubbish", "waste", "recycl"),
    "balcony": ("balcon", "terrace", "patio", "deck"),
}
"""Name fragments that mark a kind of room. A fragment must start a word in the room name."""


def _in_category(name: str, category: str) -> bool:
    low = (name or "").lower()
    return any(re.search(rf"(?<![a-z]){re.escape(frag)}", low) for frag in ROOM_CATEGORIES.get(category, ()))


def find_spaces(
    ctx: ChatContext,
    storey: str | None = None,
    name: str | None = None,
    full: bool = False,
    count_only: bool = False,
    live_only: bool = False,
    category: str | None = None,
) -> dict:
    storey_gid = _resolve_storey(ctx, storey)
    if storey and storey_gid is None:
        return {"found": False, "query": storey, "reason": "storey_not_found"}
    if category and category not in ROOM_CATEGORIES:
        return {"found": False, "query": category, "reason": "unknown kind of room"}
    low = (name or "").lower()
    rows = [
        s
        for s in ctx.entities.spaces
        if (storey_gid is None or s.storey_global_id == storey_gid)
        and (not low or low in (s.name or "").lower())
        and (not category or _in_category(s.name, category))
    ]
    shown = [s for s in rows if f"space:{s.global_id}" not in ctx.excluded] if live_only else rows
    return {
        "found": True if count_only or category else bool(shown),
        "storey": ctx.storey_name(storey_gid) if storey_gid else None,
        "total": len(shown),
        "among": len(rows) if live_only else None,
        "live_only": live_only,
        "category": category,
        "full": full,
        "count_only": count_only,
        "spaces": [
            {
                "node_id": f"space:{s.global_id}",
                "name": s.name,
                "removed": f"space:{s.global_id}" in ctx.excluded,
            }
            for s in shown[:MAX_ROWS]
        ],
    }


def find_by_name(
    ctx: ChatContext,
    query: str = "",
    kind: str | None = None,
    storey: str | None = None,
    full: bool = False,
    count_only: bool = False,
    live_only: bool = False,
) -> dict:
    storey_gid = _resolve_storey(ctx, storey) if storey else None
    if storey and storey_gid is None:
        return {"found": False, "query": storey, "reason": "storey_not_found"}
    low = (query or "").strip().lower()
    if not low and not kind and storey_gid is None:
        return {"found": False, "query": query}
    serving: dict[str, set[str]] = {}
    if storey_gid is not None and kind in (None, "stair", "lift"):
        from app.services.chat_overview import _serving
        serving = _serving(ctx)

    def on_storey(r) -> bool:
        return storey_gid is None or r[3] == storey_gid or storey_gid in serving.get(r[0], ())

    rows = [
        r
        for r in ctx._catalog()
        if (not kind or r[1] == kind)
        and on_storey(r)
        and (not low or low in (r[2] or "").lower())
    ]
    shown = [r for r in rows if r[0] not in ctx.excluded] if live_only else rows
    return {
        "found": True if count_only else bool(shown),
        "query": query,
        "kind": kind,
        "storey": ctx.storey_name(storey_gid) if storey_gid else None,
        "total": len(shown),
        "among": len(rows) if live_only else None,
        "live_only": live_only,
        "full": full,
        "count_only": count_only,
        "matches": [_match_row(ctx, nid, k, name, st) for nid, k, name, st in shown[:MAX_ROWS]],
    }


def _neighbor_names(ctx: ChatContext, node_id: str) -> list[str]:
    names: list[str] = []
    for edge in ctx.graph.edges:
        if node_id not in (edge.source, edge.target):
            continue
        other = edge.target if edge.source == node_id else edge.source
        node = ctx.nodes.get(other)
        label = node.name if node and node.name else other
        if label not in names:
            names.append(label)
    return names


def _match_row(ctx: ChatContext, nid: str, kind: str, name: str, storey: str | None) -> dict:
    return {
        "node_id": nid,
        "kind": kind,
        "name": name,
        "storey": ctx.storey_name(storey),
        "removed": nid in ctx.excluded,
        "connections": _neighbor_names(ctx, nid),
    }


def records(ctx: ChatContext, refs: list[str] | None = None) -> dict:
    matches = []
    for ref in refs or []:
        row = element(ctx, ref)
        if not row.get("found") or row.get("kind") == "storey":
            continue
        matches.append(
            {
                "node_id": row["node_id"],
                "kind": row["kind"],
                "name": row["name"],
                "storey": row.get("storey"),
                "removed": row["removed"],
                "connections": _neighbor_names(ctx, row["node_id"]),
            }
        )
    return {
        "found": bool(matches),
        "query": "",
        "kind": None,
        "storey": None,
        "total": len(matches),
        "full": True,
        "matches": matches,
    }


def connections(
    ctx: ChatContext,
    section: str = "",
    storey: str | None = None,
    full: bool = False,
    count_only: bool = False,
    complement: bool = False,
) -> dict:
    """Control-panel connection rows: IFC door, door heal, space heal, or exit."""
    storey_gid = _resolve_storey(ctx, storey) if storey else None
    if storey and storey_gid is None:
        return {"found": False, "query": storey, "reason": "storey_not_found"}
    labels = {
        "door_heal": "Door heal",
        "ifc_door": "IFC door",
        "space_heal": "Space heal",
        "exit": "Exit",
    }
    rows = []
    if section == "exit":
        rows = _exit_rows(ctx, storey_gid)
    else:
        for edge in ctx.graph.edges:
            if section == "door_heal" and edge.method != "geom_door_space":
                continue
            if section == "ifc_door" and edge.method != "ifc_rel_space_boundary":
                continue
            if section == "space_heal" and edge.kind != "space_space":
                continue
            if section not in ("door_heal", "ifc_door", "space_heal"):
                break
            door_id = edge.source if edge.source.startswith("door:") else edge.target if edge.target.startswith("door:") else None
            spaces = [n for n in (edge.source, edge.target) if n.startswith("space:")]
            if storey_gid and not _on_storey(ctx, storey_gid, door_id, spaces):
                continue
            title = ctx.nodes[door_id].name if door_id and door_id in ctx.nodes and ctx.nodes[door_id].name else labels[section]
            level = _level_of(ctx, door_id, spaces)
            rows.append(
                {
                    "node_id": edge.id,
                    "kind": labels[section],
                    "name": title,
                    "storey": level,
                    "removed": edge.id in ctx.snapshot.excluded_edge_ids,
                    "connections": [_node_name(ctx, n) for n in spaces] or [_node_name(ctx, edge.source), _node_name(ctx, edge.target)],
                }
            )
    result = {
        "found": True if count_only else bool(rows),
        "query": "",
        "kind": labels.get(section, section).lower(),
        "storey": ctx.storey_name(storey_gid) if storey_gid else None,
        "total": len(rows),
        "full": full,
        "count_only": count_only,
        "matches": rows[:MAX_ROWS],
    }
    if count_only and section == "exit":
        result["among"] = sum(
            1 for n in ctx.graph.nodes
            if n.kind == "door" and n.id not in ctx.excluded
            and (storey_gid is None or n.storey_global_id == storey_gid)
        )
        if complement:
            result["total"] = result["among"] - result["total"]
            result["kind"] = "door"
            result["complement"] = True
    return result


def _on_storey(ctx: ChatContext, storey_gid: str, door_id: str | None, spaces: list[str]) -> bool:
    ids = ([door_id] if door_id else []) + spaces
    for nid in ids:
        node = ctx.nodes.get(nid or "")
        if node and node.storey_global_id == storey_gid:
            return True
    return False


def _level_of(ctx: ChatContext, door_id: str | None, spaces: list[str]) -> str | None:
    for nid in ([door_id] if door_id else []) + spaces:
        node = ctx.nodes.get(nid or "")
        if node and node.storey_global_id:
            return ctx.storey_name(node.storey_global_id)
    return None


def _node_name(ctx: ChatContext, nid: str) -> str:
    node = ctx.nodes.get(nid)
    return node.name if node and node.name else nid


def _exit_rows(ctx: ChatContext, storey_gid: str | None) -> list[dict]:
    spaces_by_door: dict[str, list[str]] = {}
    for edge in ctx.graph.edges:
        if edge.kind != "space_door":
            continue
        door_id = edge.source if edge.source.startswith("door:") else edge.target if edge.target.startswith("door:") else None
        space_id = edge.source if edge.source.startswith("space:") else edge.target if edge.target.startswith("space:") else None
        if not door_id or not space_id:
            continue
        bucket = spaces_by_door.setdefault(door_id, [])
        if space_id not in bucket:
            bucket.append(space_id)
    rows = []
    for door_id, spaces in spaces_by_door.items():
        if len(spaces) != 1:
            continue
        node = ctx.nodes.get(door_id)
        if storey_gid and (node is None or node.storey_global_id != storey_gid):
            continue
        rows.append(
            {
                "node_id": door_id,
                "kind": "Exit",
                "name": node.name if node and node.name else door_id,
                "storey": ctx.storey_name(node.storey_global_id) if node else None,
                "removed": door_id in ctx.excluded,
                "connections": [_node_name(ctx, spaces[0]), "Exterior"],
            }
        )
    return rows


def _edge_row(ctx: ChatContext, e: GraphEdge, here: str) -> dict:
    other = e.target if e.source == here else e.source
    return {
        "edge_id": e.id,
        "method": e.method,
        "inferred": e.inferred,
        "to": ctx.label(other),
        "removed": e.id in ctx.snapshot.excluded_edge_ids or other in ctx.excluded,
    }


def _footprint_summary(ctx: ChatContext, kind: str, gid: str) -> dict | None:
    fp = ctx.footprints
    if fp is None:
        return None
    if kind == "space":
        for s in fp.spaces:
            if s.global_id == gid:
                return {
                    "method": s.method,
                    "incomplete": s.incomplete,
                    "area_m2": round(_polygon_area(s.polygon), 2) if len(s.polygon) >= 3 else None,
                    "hole_count": len(s.holes),
                }
    if kind == "door":
        for d in fp.doors:
            if d.global_id == gid:
                return {
                    "method": d.method,
                    "incomplete": d.incomplete,
                    "oriented": d.normal is not None,
                    "operation_type": d.operation_type,
                }
    if kind == "stair":
        for s in fp.stairs:
            if s.global_id == gid:
                zs = [p.z for p in s.walk_path]
                return {
                    "method": s.method,
                    "incomplete": s.incomplete,
                    "walk_path_method": s.walk_path_method,
                    "walk_points": len(zs),
                    "walk_z_min": round(min(zs), 3) if zs else None,
                    "walk_z_max": round(max(zs), 3) if zs else None,
                }
    return None


def element(ctx: ChatContext, ref: str = "", doors_only: bool = False, count_only: bool = False) -> dict:
    nid, matches = ctx.resolve(ref)
    if nid is None:
        return _not_found(ref, matches)
    if nid.startswith("storey:"):
        return {"found": True, "kind": "storey", "node_id": nid, **list_storeys(ctx)}
    n = ctx.nodes[nid]
    edges = [e for e in ctx.graph.edges if nid in (e.source, e.target)]
    if doors_only:
        edges = [e for e in edges if (e.target if e.source == nid else e.source).startswith("door:")]
    return {
        "found": True,
        "node_id": nid,
        "kind": n.kind,
        "name": n.name,
        "global_id": n.global_id,
        "storey": ctx.storey_name(n.storey_global_id),
        "removed": nid in ctx.excluded,
        "nested_parent": n.nested_parent,
        "variant": ctx.snapshot.graph_variant,
        "footprint": _footprint_summary(ctx, n.kind, n.global_id),
        "link_count": len(edges),
        "links": [_edge_row(ctx, e, nid) for e in edges[:MAX_ROWS]],
        "doors_only": doors_only,
        "count_only": count_only,
    }


def route_explain(
    ctx: ChatContext,
    origin: str | None = None,
    destination: str | None = None,
    summary: str | None = None,
    via: str | None = None,
    avoid: str | None = None,
) -> dict:
    from app.services.chat_paths import path_length

    o = ctx.resolve(origin)[0] if origin else ctx.snapshot.origin_node_id
    d = ctx.resolve(destination)[0] if destination else ctx.snapshot.destination_node_id
    if not o or not d:
        return {
            "found": False,
            "reason": "no_route_endpoints",
            "origin": origin or ctx.snapshot.origin_node_id,
            "destination": destination or ctx.snapshot.destination_node_id,
        }
    stop = ctx.resolve(via)[0] if via else None
    if via and stop is None:
        return {"found": False, "reason": f"no single item named {via!r}", "origin": o, "destination": d}
    skip = ctx.resolve(avoid)[0] if avoid else None
    if avoid and skip is None:
        return {"found": False, "reason": f"no single item named {avoid!r}", "origin": o, "destination": d}
    blocked = list(ctx.snapshot.excluded_node_ids) + ([skip] if skip else [])
    try:
        legs = [(o, stop), (stop, d)] if stop else [(o, d)]
        parts = [
            find_shortest_path(ctx.graph, a, b, blocked_node_ids=blocked, blocked_edge_ids=ctx.snapshot.excluded_edge_ids)
            for a, b in legs
        ]
    except RoutingError as exc:
        return {"found": False, "reason": str(exc), "origin": o, "destination": d}
    result = parts[0]
    if len(parts) == 2:
        tail = parts[1]
        result = result.model_copy(
            update={
                "found": result.found and tail.found,
                "node_ids": result.node_ids + tail.node_ids[1:] if result.found and tail.found else [],
                "edge_ids": result.edge_ids + tail.edge_ids if result.found and tail.found else [],
                "hops": result.hops + tail.hops if result.found and tail.found else 0,
                "message": tail.message if result.found else result.message,
            }
        )
    by_id = {e.id: e for e in ctx.graph.edges}
    hops = []
    for a, b, eid in zip(result.node_ids, result.node_ids[1:], result.edge_ids):
        e = by_id.get(eid)
        hops.append(
            {
                "from": ctx.label(a),
                "to": ctx.label(b),
                "edge_id": eid,
                "method": e.method if e else None,
                "inferred": e.inferred if e else None,
            }
        )
    return {
        "found": result.found,
        "variant": ctx.snapshot.graph_variant,
        "origin": ctx.label(o),
        "destination": ctx.label(d),
        "hops": result.hops,
        "node_ids": result.node_ids,
        "edge_ids": result.edge_ids,
        "hop_list": hops,
        "removed_node_count": len(result.blocked_node_ids),
        "removed_edge_count": len(result.blocked_edge_ids),
        "summary": summary,
        "storeys_on_path": _storeys_on_path(ctx, result.node_ids),
        "via": ctx.label(stop) if stop else None,
        "avoid": ctx.label(skip) if skip else None,
        "length_m": path_length(ctx, result.node_ids) if result.found else None,
        "rooms_on_path": _kinds_on_path(ctx, result.node_ids, ("space",)),
        "doors_on_path": _kinds_on_path(ctx, result.node_ids, ("door",)),
        "stairs_on_path": _kinds_on_path(ctx, result.node_ids, ("stair", "lift")),
        "message": result.message,
        "cost_rule": "every edge weighs 1; the path has the fewest hops",
    }


def _kinds_on_path(ctx: ChatContext, node_ids: list[str], kinds: tuple[str, ...]) -> list[str]:
    return [_node_name(ctx, n) for n in node_ids if n in ctx.nodes and ctx.nodes[n].kind in kinds][:MAX_ROWS]


def _storeys_on_path(ctx: ChatContext, node_ids: list[str]) -> list[str]:
    names: list[str] = []
    for nid in node_ids:
        node = ctx.nodes.get(nid)
        name = ctx.storey_name(node.storey_global_id) if node and node.storey_global_id else None
        if name and name not in names:
            names.append(name)
    return names


def _stored_links(ctx: ChatContext, nid: str, kind: str) -> list[GraphEdge]:
    return [
        e
        for e in ctx.graph.edges
        if e.kind == kind and nid in (e.source, e.target)
    ]


def _ifc_links(ctx: ChatContext, nid: str, kind: str) -> list[str]:
    out = []
    for e in ctx.ifc_graph.edges:
        if e.kind != kind or nid not in (e.source, e.target):
            continue
        if e.source in ctx.excluded or e.target in ctx.excluded:
            continue
        out.append(e.target if e.source == nid else e.source)
    return sorted(set(out))


def _usable_spaces(ctx: ChatContext):
    return [
        s
        for s in _all_complete_spaces(ctx.footprints, ctx.excluded)
        if f"space:{s.global_id}" in ctx.nodes
    ]


def _heal_door(ctx: ChatContext, nid: str) -> dict:
    gid = nid.removeprefix("door:")
    door = next((d for d in ctx.footprints.doors if d.global_id == gid), None)
    stored = _stored_links(ctx, nid, "space_door")
    out: dict = {
        "found": True,
        "target": ctx.label(nid),
        "heal": "door_space",
        "stored_links": [_edge_row(ctx, e, nid) for e in stored],
    }
    if door is None or door.incomplete or door.point is None:
        out["skip"] = "door_has_no_footprint_point"
        return out
    existing = [s for s in _ifc_links(ctx, nid, "space_door") if s.startswith("space:")]
    spaces = _usable_spaces(ctx)
    storey_spaces = [
        s
        for s in spaces
        if door.storey_global_id is None
        or s.storey_global_id in (door.storey_global_id, None)
    ]
    aabbs = {s.global_id: b for s in spaces if (b := _space_aabb(s)) is not None}
    decision = door_heal_decision(
        door, existing, storey_spaces, {s.global_id: s for s in spaces}, aabbs
    )
    chosen = sorted(f"space:{s.global_id}" for s in decision.chosen)
    stored_geom = sorted(
        (e.source if e.target == nid else e.target)
        for e in stored
        if e.method == "geom_door_space"
    )
    out.update(
        {
            "rule": decision.rule,
            "ifc_links": [ctx.label(s) for s in existing],
            "candidates": [ctx.label(f"space:{s.global_id}") for s in decision.candidates[:MAX_ROWS]],
            "winner": [ctx.label(s) for s in chosen],
            "skip": decision.skip,
            "agrees_with_stored": chosen == stored_geom,
            "stored_heal": [ctx.label(s) for s in stored_geom],
        }
    )
    return out


def _heal_stair(ctx: ChatContext, nid: str) -> dict:
    gid = nid.split(":", 1)[1]
    stair = next((s for s in ctx.footprints.stairs if s.global_id == gid), None)
    stored = _stored_links(ctx, nid, "vertical")
    out: dict = {
        "found": True,
        "target": ctx.label(nid),
        "heal": "stair_space",
        "rule": "one space per storey (own + next up), largest stair∩space plan area",
        "stored_links": [_edge_row(ctx, e, nid) for e in stored],
    }
    if stair is None or stair.incomplete or len(stair.polygon) < 3:
        out["skip"] = "stair_has_no_plan_outline"
        return out
    storeys = _stair_candidate_storeys(ctx.footprints, stair.storey_global_id)
    if storeys is None:
        out["skip"] = "stair_has_no_storey"
        return out
    ifc_linked = _ifc_links(ctx, nid, "vertical")
    spaces = _usable_spaces(ctx)
    per_storey = []
    disagree = False
    for st in sorted(storeys, key=lambda g: ctx.storey_name(g) or g):
        linked_here = [
            s for s in ifc_linked if ctx.nodes.get(s) and ctx.nodes[s].storey_global_id == st
        ]
        row: dict = {"storey": ctx.storey_name(st)}
        if linked_here:
            row["ifc_links"] = [ctx.label(s) for s in linked_here]
            row["winner"] = None
        else:
            best = _pick_best_space_for_stair(
                stair.polygon, [s for s in spaces if s.storey_global_id == st]
            )
            win = f"space:{best.global_id}" if best else None
            row["winner"] = ctx.label(win) if win else None
            stored_here = sorted(
                (e.source if e.target == nid else e.target)
                for e in stored
                if e.method == "geom_stair_space"
                and ctx.nodes.get(e.source if e.target == nid else e.target)
                and ctx.nodes[e.source if e.target == nid else e.target].storey_global_id == st
            )
            row["stored_heal"] = [ctx.label(s) for s in stored_here]
            if stored_here != ([win] if win else []):
                disagree = True
        per_storey.append(row)
    out["storeys"] = per_storey
    out["agrees_with_stored"] = not disagree
    return out


def _heal_space_pair(ctx: ChatContext, a: str, b: str) -> dict:
    links = [
        e
        for e in ctx.graph.edges
        if {e.source, e.target} == {a, b}
    ]
    shared_doors = sorted(
        {e.target if e.source == a else e.source for e in ctx.graph.edges if a in (e.source, e.target) and e.kind == "space_door"}
        & {e.target if e.source == b else e.source for e in ctx.graph.edges if b in (e.source, e.target) and e.kind == "space_door"}
    )
    return {
        "found": True,
        "heal": "space_pair",
        "target": f"{ctx.label(a)} and {ctx.label(b)}",
        "rule": "space↔space links only where two rooms share a plan interface; openings must lie on it",
        "direct_links": [
            {
                "edge_id": e.id,
                "method": e.method,
                "inferred": e.inferred,
                "has_portal": e.portal is not None,
            }
            for e in links
        ],
        "shared_doors": [ctx.label(d) for d in shared_doors],
        "agrees_with_stored": None,
    }


def heal_explain(ctx: ChatContext, ref: str = "", other: str | None = None) -> dict:
    if ctx.footprints is None:
        return {"found": False, "reason": "no_footprints"}
    nid, matches = ctx.resolve(ref)
    if nid is None:
        return _not_found(ref, matches)
    if other:
        oid, om = ctx.resolve(other)
        if oid is None:
            return _not_found(other, om)
        if nid.startswith("space:") and oid.startswith("space:"):
            return _heal_space_pair(ctx, nid, oid)
    if nid.startswith("door:"):
        return _heal_door(ctx, nid)
    if nid.startswith(("stair:", "lift:")):
        return _heal_stair(ctx, nid)
    return {"found": False, "reason": "heal_explain needs a door, a stair, or two rooms", "query": ref}


def removed_status(
    ctx: ChatContext,
    ref: str | None = None,
    kind: str | None = None,
    storey: str | None = None,
    count_only: bool = False,
    full: bool = False,
    asked: str = "removed",
) -> dict:
    if ref:
        nid, matches = ctx.resolve(ref)
        if nid is None:
            return _not_found(ref, matches)
        return {"found": True, "mode": "one", "name": _node_name(ctx, nid), "removed": nid in ctx.excluded,
                "in_graph": nid in ctx.nodes, "asked": asked}
    if kind or storey:
        storey_gid = _resolve_storey(ctx, storey) if storey else None
        if storey and storey_gid is None:
            return {"found": False, "query": storey, "reason": "storey_not_found"}
        if kind == "exit":
            pool = [r["node_id"] for r in _exit_rows(ctx, storey_gid)]
        else:
            pool = [
                n.id for n in ctx.graph.nodes
                if (not kind or n.kind == kind) and (storey_gid is None or n.storey_global_id == storey_gid)
            ]
        gone = [n for n in pool if n in ctx.excluded]
        return {
            "found": True,
            "mode": "set",
            "kind": kind,
            "storey": ctx.storey_name(storey_gid) if storey_gid else None,
            "total": len(gone),
            "among": len(pool),
            "count_only": count_only,
            "full": full,
            "names": [_node_name(ctx, n) for n in sorted(gone, key=lambda n: _node_name(ctx, n))[:MAX_ROWS]],
        }
    nodes = sorted(ctx.excluded)
    return {
        "found": True,
        "variant": ctx.snapshot.graph_variant,
        "removed_node_count": len(nodes),
        "removed_nodes": [
            {"node": ctx.label(n), "in_graph": n in ctx.nodes} for n in nodes[:MAX_ROWS]
        ],
        "removed_edge_count": len(ctx.snapshot.excluded_edge_ids),
        "removed_edges": sorted(ctx.snapshot.excluded_edge_ids)[:MAX_ROWS],
    }


def graph_summary(ctx: ChatContext) -> dict:
    g = ctx.graph
    return {
        "found": True,
        "variant": ctx.snapshot.graph_variant,
        "node_count": len(g.nodes),
        "edge_count": len(g.edges),
        "nodes_by_kind": dict(sorted(Counter(n.kind for n in g.nodes).items())),
        "edges_by_method": dict(sorted(Counter(e.method for e in g.edges).items())),
        "inferred_edges": sum(1 for e in g.edges if e.inferred),
        "nested_parents": sum(1 for n in g.nodes if n.nested_parent),
    }


_ifc_cache: dict[str, object] = {}
_ifc_lock = threading.Lock()


def _open_ifc(ctx: ChatContext):
    import ifcopenshell

    path = storage.ifc_path(ctx.settings, ctx.model_id)
    key = str(path)
    with _ifc_lock:
        if key not in _ifc_cache:
            if not path.is_file():
                return None
            _ifc_cache[key] = ifcopenshell.open(key)
        return _ifc_cache[key]


def ifc_props(ctx: ChatContext, ref: str = "") -> dict:
    nid, matches = ctx.resolve(ref)
    gid = nid.split(":", 1)[1] if nid else str(ref).strip()
    ifc = _open_ifc(ctx)
    if ifc is None:
        return {"found": False, "reason": "no_ifc_file"}
    try:
        ent = ifc.by_guid(gid)
    except RuntimeError:
        return _not_found(ref, matches)
    import ifcopenshell.util.element as eu

    psets = eu.get_psets(ent) or {}
    clean = {
        name: {k: v for k, v in props.items() if k != "id" and isinstance(v, (str, int, float, bool))}
        for name, props in list(psets.items())[:MAX_ROWS]
    }
    attributes = {}
    for key in ("OverallWidth", "OverallHeight", "Tag", "PredefinedType"):
        value = getattr(ent, key, None)
        if isinstance(value, (str, int, float, bool)):
            attributes[key] = value
    return {
        "found": True,
        "global_id": gid,
        "ifc_type": ent.is_a(),
        "name": getattr(ent, "Name", None),
        "description": getattr(ent, "Description", None),
        "object_type": getattr(ent, "ObjectType", None),
        "attributes": attributes,
        "psets": clean,
    }


def _ifc_storey_gid(ent) -> str | None:
    """The building storey that contains this element, walking up from its room.

    Rooms in this file are aggregated into the storey, which get_container does not follow.
    """
    import ifcopenshell.util.element as eu

    seen: set[int] = set()
    current = ent
    while current is not None and current.id() not in seen:
        seen.add(current.id())
        if current.is_a("IfcBuildingStorey"):
            return current.GlobalId
        parent = eu.get_container(current)
        if parent is None:
            for rel in getattr(current, "Decomposes", []) or []:
                parent = rel.RelatingObject
                break
        current = parent
    return None


def _ifc_space_gid(ent) -> str | None:
    import ifcopenshell.util.element as eu

    container = eu.get_container(ent)
    if container is not None and container.is_a("IfcSpace"):
        return container.GlobalId
    return None


def ifc_count(
    ctx: ChatContext,
    ifc_type: str = "",
    label: str = "item",
    exists: bool = False,
    storey: str | None = None,
    space: str | None = None,
) -> dict:
    """How many elements of one IFC class the file contains. A count, not a list."""
    ifc = _open_ifc(ctx)
    if ifc is None or not ifc_type:
        return {"found": False, "reason": "no_ifc_file" if ifc is None else "missing type"}
    space_id = ctx.resolve(space)[0] if space else None
    if space and (space_id is None or not space_id.startswith("space:")):
        return {"found": False, "query": space, "reason": "not_found"}
    space_gid = space_id.split(":", 1)[1] if space_id else None
    storey_gid = None if space_gid else (_resolve_storey(ctx, storey) if storey else None)
    if storey and not space_gid and storey_gid is None:
        return {"found": False, "query": storey, "reason": "storey_not_found"}
    in_schema = True
    try:
        elements = list(ifc.by_type(ifc_type))
    except RuntimeError:
        elements, in_schema = [], False  # class not in this file's schema (e.g. IfcFurniture in IFC2X3)
    if space_gid:
        elements = [ent for ent in elements if _ifc_space_gid(ent) == space_gid]
    elif storey_gid:
        elements = [ent for ent in elements if _ifc_storey_gid(ent) == storey_gid]
    room = ctx.nodes[space_id].name if space_id and space_id in ctx.nodes else None
    return {
        "found": True,
        "total": len(elements),
        "ifc_type": ifc_type,
        "schema": ifc.schema,
        "in_schema": in_schema,
        "label": label,
        "exists": exists,
        "storey": ctx.storey_name(storey_gid) if storey_gid else None,
        "space": room,
    }


def ifc_search(ctx: ChatContext, query: str = "") -> dict:
    """Elements whose IFC name or GlobalId contains the token. Used when the extract has no such name."""
    token = (query or "").strip()
    ifc = _open_ifc(ctx)
    if ifc is None or not token:
        return {"found": False, "query": token, "reason": "no_ifc_file" if ifc is None else None}
    low = token.lower()
    hits = []
    for ent in ifc.by_type("IfcProduct"):
        name = getattr(ent, "Name", None) or ""
        gid = getattr(ent, "GlobalId", None) or ""
        if low in name.lower() or low in gid.lower():
            hits.append(ent)
            if len(hits) >= 8:
                break
    if len(hits) == 1:
        return ifc_props(ctx, hits[0].GlobalId)
    if not hits:
        return {"found": False, "query": token}
    return {
        "found": True,
        "query": token,
        "total": len(hits),
        "matches": [
            {"ifc_type": ent.is_a(), "name": getattr(ent, "Name", None), "global_id": ent.GlobalId}
            for ent in hits
        ],
    }


TOOLS = {
    "list_storeys": list_storeys,
    "find_spaces": find_spaces,
    "find_by_name": find_by_name,
    "records": records,
    "connections": connections,
    "element": element,
    "route_explain": route_explain,
    "heal_explain": heal_explain,
    "removed_status": removed_status,
    "graph_summary": graph_summary,
    "ifc_props": ifc_props,
    "ifc_search": ifc_search,
    "ifc_count": ifc_count,
}


def _fn(name: str, desc: str, props: dict | None = None, required: list[str] | None = None) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": desc,
            "parameters": {
                "type": "object",
                "properties": props or {},
                "required": required or [],
            },
        },
    }


_S = {"type": "string"}
_NUM = {"type": "number"}
_KIND = {"type": "string", "enum": ["space", "door", "stair", "lift", "exit", "storey"]}
_METRIC = {
    "type": "string",
    "enum": ["area", "perimeter", "width", "height", "connections", "elevation", "doors", "stairs", "count",
             "rooms", "exit_m", "stair_m"],
}
_BOOL = {"type": "boolean"}
_IFC_CLASS = {"type": "string", "description": "IFC class such as IfcWall, IfcDoor, IfcWindow, IfcSlab, IfcColumn"}

TOOL_SCHEMAS = [
    _fn("list_storeys", "List building levels with elevation and room counts."),
    _fn(
        "find_spaces",
        "Rooms. For how many rooms, set count_only true. For rooms that are not removed, set live_only true. "
        "category finds kinds of room by name, such as toilet or office. This is the room count, not list_storeys.",
        {"storey": _S, "name": _S, "count_only": _BOOL, "full": _BOOL, "live_only": _BOOL,
         "category": {"type": "string", "enum": sorted(ROOM_CATEGORIES)}},
    ),
    _fn(
        "find_by_name",
        "Doors, stairs, or lifts. For how many doors, kind door and count_only true. live_only leaves out removed ones. Not rank.",
        {"query": _S, "kind": {"type": "string", "enum": ["space", "door", "stair", "lift", "storey"]}, "storey": _S,
         "count_only": _BOOL, "full": _BOOL, "live_only": _BOOL},
    ),
    _fn("element", "Details and links of one room, door, stair or lift by name or id.", {"ref": _S}, ["ref"]),
    _fn(
        "route_explain",
        "Explain the shortest path and why. Omit origin/destination to use the route on screen. "
        "via passes through an item; avoid keeps out of one. summary is storeys, rooms, doors, stairs, or length.",
        {"origin": _S, "destination": _S, "via": _S, "avoid": _S,
         "summary": {"type": "string", "enum": ["storeys", "rooms", "doors", "stairs", "length"]}},
    ),
    _fn("heal_explain", "Why a door or stair got its room links, or how two rooms are linked (pass other).", {"ref": _S, "other": _S}, ["ref"]),
    _fn(
        "removed_status",
        "What is removed (excluded) right now. ref asks about one item; kind and storey narrow the set.",
        {"ref": _S, "kind": _KIND, "storey": _S, "count_only": _BOOL},
    ),
    _fn(
        "graph_summary",
        "Counts of nodes and links in the whole graph. Use only when the question asks how many nodes, links, doors, stairs, or edges the graph contains.",
    ),
    _fn("ifc_props", "Raw IFC type and property sets for one element.", {"ref": _S}, ["ref"]),
    _fn(
        "rank",
        "The extreme item: largest, smallest, widest, most or fewest. Use metric count and member to rank storeys by how many of a kind they hold.",
        {"kind": _KIND, "metric": _METRIC, "direction": {"type": "string", "enum": ["max", "min"]}, "storey": _S, "member": _KIND, "top": {"type": "integer"}, "ref": _S, "full": _BOOL},
    ),
    _fn(
        "select",
        "Items that pass a comparison: more than, fewer than, at least, exactly, or multiple (more than 1). metric doors is how many doors a room has.",
        {"kind": _KIND, "metric": _METRIC, "op": {"type": "string", "enum": ["gt", "gte", "lt", "lte", "eq"]}, "value": {"type": "number"}, "member": _KIND, "storey": _S, "count_only": _BOOL},
    ),
    _fn(
        "aggregate",
        "Total or average of one measure over a set.",
        {"op": {"type": "string", "enum": ["total", "average"]}, "kind": _KIND, "metric": _METRIC, "storey": _S},
    ),
    _fn("compare", "Compare two or more named items on one measure.", {"refs": {"type": "array", "items": _S}, "metric": _METRIC}),
    _fn(
        "connectivity",
        "Whether rooms are connected or cut off. For the whole building, set kind space and omit storey and target.",
        {"kind": _KIND, "storey": _S, "ref": _S, "other": _S, "target": _KIND, "full": _BOOL},
    ),
    _fn(
        "what_if_removed",
        "Which rooms would be cut off if named items were removed. target exit or stair asks which rooms lose that instead.",
        {"ref": _S, "refs": {"type": "array", "items": _S}, "kind": _KIND, "storey": _S, "target": _KIND},
        ["ref"],
    ),
    _fn("nearest", "The nearest stair, exit, or door by hop count.", {"ref": _S, "target": _KIND}, ["ref", "target"]),
    _fn(
        "ifc_count",
        "How many elements of one IFC class (walls, windows, columns, slabs, furniture, ...) the file contains.",
        {"ifc_type": _IFC_CLASS, "label": _S, "exists": _BOOL, "storey": _S, "space": _S},
        ["ifc_type"],
    ),
    _fn(
        "connections",
        "Exit, door-heal, space-heal, or IFC-door rows.",
        {"section": {"type": "string", "enum": ["exit", "door_heal", "space_heal", "ifc_door"]}, "storey": _S, "count_only": _BOOL},
        ["section"],
    ),
    _fn("building_summary", "Overview of the whole building: storeys, rooms, doors, exits, stairs, lifts, area."),
    _fn("storey_summary", "Overview of one storey.", {"storey": _S}, ["storey"]),
    _fn("breakdown", "One row per storey: rooms, doors, exits, stairs, lifts, area.", {"kind": _S}),
    _fn("measure", "Size of one item: area, perimeter, width, height, elevation.", {"ref": _S, "metric": _S}, ["ref"]),
    _fn("locate", "Where one item is: its storey and the rooms next to it.", {"ref": _S}, ["ref"]),
    _fn("neighbors", "Rooms next to a room, or the rooms a door or stair joins.", {"ref": _S, "count_only": _BOOL}, ["ref"]),
    _fn("distance", "Walking distance in metres between two items.", {"ref": _S, "other": _S}),
    _fn("within", "Items within some metres, or rooms within some steps, of one item.",
        {"ref": _S, "metres": _NUM, "steps": {"type": "integer"}, "kind": _KIND}, ["ref"]),
    _fn("vertical_links", "Which storeys a stair or lift serves, or which stairs join two storeys.",
        {"ref": _S, "storey": _S, "other": _S, "kind": {"type": "string", "enum": ["stair", "lift"]}}),
    _fn("step_free", "Reach without stairs (lifts and doors only).", {"ref": _S, "other": _S, "storey": _S}),
    _fn("critical_points", "Doors, stairs, or rooms whose removal alone would cut rooms off.", {"kind": _KIND, "storey": _S}),
    _fn("evacuation_load", "Busiest exits, doors, or stairs if every room walks to its nearest exit.",
        {"target": _KIND, "kind": _KIND}),
    _fn("alternative_route", "A second route, and the items every route must pass.", {"origin": _S, "destination": _S}),
    _fn("room_types", "Kinds of rooms, grouped by name.", {"storey": _S}),
    _fn("data_quality", "Gaps and problems in the model data."),
    _fn("graph_diff", "Compare the IFC graph with the geometry graph."),
    _fn("model_info", "File name, size, IFC schema, project name, authoring software, units."),
    _fn("ifc_classes", "How many elements of each IFC class the file holds."),
    _fn("ifc_types", "Types of one IFC class, such as door types.", {"ifc_type": _IFC_CLASS}, ["ifc_type"]),
    _fn("ifc_materials", "Materials of one element, or of a class, or of the whole file.", {"ref": _S, "ifc_type": _IFC_CLASS}),
    _fn("ifc_filter", "Elements of one IFC class with a property, such as external walls or load-bearing walls.",
        {"ifc_type": _IFC_CLASS, "prop": _S, "value": _S, "count_only": _BOOL}, ["ifc_type", "prop"]),
    _fn("help", "What the chat can answer."),
    _fn("none", "Nothing in the building data answers this."),
]


def all_tools() -> dict:
    from app.services.chat_analysis import ANALYSIS_TOOLS
    from app.services.chat_overview import OVERVIEW_TOOLS
    from app.services.chat_paths import PATH_TOOLS

    return {**TOOLS, **ANALYSIS_TOOLS, **PATH_TOOLS, **OVERVIEW_TOOLS}


def run_tool(ctx: ChatContext, name: str | None, args: dict) -> dict | None:
    fn = all_tools().get(name or "")
    if fn is None:
        return None
    import inspect

    allowed = set(inspect.signature(fn).parameters) - {"ctx"}
    clean = {k: v for k, v in (args or {}).items() if k in allowed and v not in (None, "")}
    return fn(ctx, **clean)
