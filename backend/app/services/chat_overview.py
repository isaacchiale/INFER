"""Building and storey summaries, single measurements, data quality, and IFC breakdowns.

Each answer is counted from the derived files or read from the IFC file.
Removed items in the viewer are counted apart from live ones.
"""

from __future__ import annotations

import math
import re
from collections import Counter

from app.services import storage
from app.services.chat_analysis import (
    ALL_KINDS,
    _adjacency,
    _components,
    _door_size,
    _groups,
    _members,
    _name,
    _space_areas,
    _storey_filter,
)
from app.services.chat_tools import (
    MAX_ROWS,
    ChatContext,
    _ifc_storey_gid,
    _open_ifc,
    _resolve_storey,
)
from app.services.graph_geometry import _polygon_area


def _ordered_storeys(ctx: ChatContext):
    return sorted(ctx.entities.storeys, key=lambda s: (s.elevation is None, s.elevation or 0.0))


def _height_to_next(ctx: ChatContext, gid: str) -> float | None:
    ordered = [s for s in _ordered_storeys(ctx) if s.elevation is not None]
    for here, above in zip(ordered, ordered[1:]):
        if here.global_id == gid:
            return round(above.elevation - here.elevation, 3)
    return None


def _serving(ctx: ChatContext) -> dict[str, set[str]]:
    """Stair or lift node -> storeys it reaches: its own, plus every room it links to."""
    out: dict[str, set[str]] = {
        n.id: ({n.storey_global_id} if n.storey_global_id else set())
        for n in ctx.graph.nodes
        if n.kind in ("stair", "lift")
    }
    for e in ctx.graph.edges:
        if e.kind != "vertical":
            continue
        for item, other in ((e.source, e.target), (e.target, e.source)):
            node = ctx.nodes.get(other)
            if item in out and node is not None and node.kind == "space" and node.storey_global_id:
                out[item].add(node.storey_global_id)
    return out


def _area_of(ctx: ChatContext, ids: list[str]) -> tuple[float, int]:
    areas = _space_areas(ctx)
    values = [areas[ctx.nodes[n].global_id] for n in ids if n in ctx.nodes and ctx.nodes[n].global_id in areas]
    return round(sum(values), 2), len(values)


def _main_group(ctx: ChatContext) -> tuple[list[list[str]], set[str]]:
    rooms, _ = _members(ctx, "space", None)
    groups = _groups(rooms, _components(_adjacency(ctx, ALL_KINDS)))
    return groups, set(groups[0]) if groups else set()


def building_summary(ctx: ChatContext, focus: str | None = None) -> dict:
    storeys = _ordered_storeys(ctx)
    counts = {}
    for kind in ("space", "door", "exit", "stair", "lift"):
        live, removed = _members(ctx, kind, None)
        counts[kind] = {"live": len(live), "removed": removed}
    rooms, _ = _members(ctx, "space", None)
    area, measured = _area_of(ctx, rooms)
    groups, _main = _main_group(ctx)
    levels = [s.elevation for s in storeys if s.elevation is not None]
    try:
        filename = storage.read_meta(ctx.settings, ctx.model_id).original_filename
    except Exception:
        filename = None
    return {
        "found": True,
        "focus": focus,
        "file": filename,
        "storey_count": len(storeys),
        "storeys": [s.name for s in storeys],
        "lowest": storeys[0].name if storeys else None,
        "highest": storeys[-1].name if storeys else None,
        "span_m": round(max(levels) - min(levels), 3) if len(levels) >= 2 else None,
        "counts": counts,
        "area_m2": area,
        "area_rooms": measured,
        "groups": len(groups),
        "main_group": len(groups[0]) if groups else 0,
    }


def storey_summary(ctx: ChatContext, storey: str = "") -> dict:
    gid, missing = _storey_filter(ctx, storey)
    if missing or gid is None:
        return missing or {"found": False, "query": storey, "reason": "name a storey"}
    level = next(s for s in ctx.entities.storeys if s.global_id == gid)
    counts = {}
    for kind in ("space", "door", "exit"):
        live, removed = _members(ctx, kind, gid)
        counts[kind] = {"live": len(live), "removed": removed}
    serving = _serving(ctx)
    stairs = [n for n, st in serving.items() if gid in st and ctx.nodes[n].kind == "stair"]
    lifts = [n for n, st in serving.items() if gid in st and ctx.nodes[n].kind == "lift"]
    rooms, _ = _members(ctx, "space", gid)
    area, measured = _area_of(ctx, rooms)
    areas = _space_areas(ctx)
    sized = [(n, areas[ctx.nodes[n].global_id]) for n in rooms if ctx.nodes[n].global_id in areas]
    largest = max(sized, key=lambda r: r[1]) if sized else None
    _groups_, main = _main_group(ctx)
    cut = [n for n in rooms if n not in main]
    furniture = sum(1 for f in (ctx.footprints.furniture if ctx.footprints else []) if f.storey_global_id == gid)
    ordered = _ordered_storeys(ctx)
    return {
        "found": True,
        "name": level.name,
        "elevation": level.elevation,
        "position": next(i for i, s in enumerate(ordered, 1) if s.global_id == gid),
        "storey_count": len(ordered),
        "height_to_next": _height_to_next(ctx, gid),
        "counts": counts,
        "stairs": sorted(_name(ctx, n) for n in stairs)[:MAX_ROWS],
        "stair_count": len(stairs),
        "lifts": sorted(_name(ctx, n) for n in lifts)[:MAX_ROWS],
        "lift_count": len(lifts),
        "area_m2": area,
        "area_rooms": measured,
        "largest": {"name": _name(ctx, largest[0]), "area": largest[1]} if largest else None,
        "cut_off": [_name(ctx, n) for n in cut[:MAX_ROWS]],
        "cut_off_count": len(cut),
        "furniture": furniture,
    }


def breakdown(ctx: ChatContext, kind: str | None = None) -> dict:
    """One row per storey: rooms, doors, exits, stairs, lifts, floor area, and storey height."""
    serving = _serving(ctx)
    rows = []
    total_area = 0.0
    for s in _ordered_storeys(ctx):
        live, removed = _members(ctx, "space", s.global_id)
        area, _measured = _area_of(ctx, live)
        total_area += area
        rows.append(
            {
                "name": s.name,
                "elevation": s.elevation,
                "height_to_next": _height_to_next(ctx, s.global_id),
                "space": len(live),
                "space_removed": removed,
                "door": len(_members(ctx, "door", s.global_id)[0]),
                "exit": len(_members(ctx, "exit", s.global_id)[0]),
                "stair": sum(1 for n, st in serving.items() if s.global_id in st and ctx.nodes[n].kind == "stair"),
                "lift": sum(1 for n, st in serving.items() if s.global_id in st and ctx.nodes[n].kind == "lift"),
                "area": area,
            }
        )
    for row in rows:
        row["share"] = round(100 * row["area"] / total_area, 1) if total_area else None
    return {"found": bool(rows), "kind": kind, "rows": rows[:MAX_ROWS], "total_area": round(total_area, 2)}


def vertical_links(
    ctx: ChatContext,
    ref: str | None = None,
    storey: str | None = None,
    other: str | None = None,
    kind: str | None = None,
    full: bool = False,
) -> dict:
    """Which storeys each stair or lift reaches, and which ones join two storeys."""
    serving = _serving(ctx)
    order = {s.global_id: i for i, s in enumerate(_ordered_storeys(ctx))}

    def names(gids) -> list[str]:
        return [ctx.storey_name(g) for g in sorted(gids, key=lambda g: order.get(g, 1_000_000))]

    if ref:
        nid, matches = ctx.resolve(ref)
        if nid is None:
            return {"found": False, "query": ref, "matches": matches}
        if nid not in serving:
            return {"found": False, "query": ref, "reason": "that is not a stair or lift"}
        rooms_by: dict[str, list[str]] = {}
        for e in ctx.graph.edges:
            if e.kind == "vertical" and nid in (e.source, e.target):
                room = ctx.nodes.get(e.target if e.source == nid else e.source)
                if room and room.kind == "space":
                    rooms_by.setdefault(ctx.storey_name(room.storey_global_id) or "?", []).append(room.name or room.id)
        return {
            "found": True,
            "mode": "one",
            "name": _name(ctx, nid),
            "kind": ctx.nodes[nid].kind,
            "removed": nid in ctx.excluded,
            "storeys": names(serving[nid]),
            "rooms_by_storey": rooms_by,
        }
    items = [n for n in serving if kind is None or ctx.nodes[n].kind == kind]
    a = _resolve_storey(ctx, storey) if storey else None
    b = _resolve_storey(ctx, other) if other else None
    if (storey and a is None) or (other and b is None):
        return {"found": False, "query": storey if a is None else other, "reason": "storey_not_found"}
    if a and b:
        hits, mode = [n for n in items if {a, b} <= serving[n]], "pair"
    elif a:
        hits, mode = [n for n in items if a in serving[n]], "storey"
    else:
        hits, mode = items, "all"
    hits.sort(key=lambda n: _name(ctx, n))
    reached = set().union(*serving.values()) if serving else set()
    return {
        "found": True,
        "mode": mode,
        "kind": kind,
        "storey": ctx.storey_name(a) if a else None,
        "other": ctx.storey_name(b) if b else None,
        "total": len(hits),
        "live": sum(1 for n in hits if n not in ctx.excluded),
        "items": [
            {"name": _name(ctx, n), "kind": ctx.nodes[n].kind, "storeys": names(serving[n]), "removed": n in ctx.excluded}
            for n in hits[:MAX_ROWS]
        ],
        "storeys_without": [s.name for s in _ordered_storeys(ctx) if s.global_id not in reached] if mode == "all" else [],
        "full": full,
    }


def _bbox(poly) -> tuple[float, float]:
    xs, ys = [p.x for p in poly], [p.y for p in poly]
    return round(max(xs) - min(xs), 2), round(max(ys) - min(ys), 2)


def _perimeter(poly) -> float:
    return round(sum(math.hypot(b.x - a.x, b.y - a.y) for a, b in zip(poly, poly[1:] + poly[:1])), 2)


def measure(ctx: ChatContext, ref: str = "", metric: str | None = None) -> dict:
    """Size of one item: room area and perimeter, door width and height, storey elevation and height."""
    nid, matches = ctx.resolve(ref)
    if nid is None:
        return {"found": False, "query": ref, "matches": matches}
    values: dict[str, object] = {}
    if nid.startswith("storey:"):
        gid = nid.split(":", 1)[1]
        level = next(s for s in ctx.entities.storeys if s.global_id == gid)
        rooms, _ = _members(ctx, "space", gid)
        area, _n = _area_of(ctx, rooms)
        values = {"elevation": level.elevation, "height": _height_to_next(ctx, gid), "area": area, "rooms": len(rooms)}
        return {"found": True, "kind": "storey", "name": level.name, "storey": None, "asked": metric, "values": values}
    node = ctx.nodes[nid]
    fp = ctx.footprints
    gid = node.global_id
    if node.kind == "space" and fp is not None:
        space = next((s for s in fp.spaces if s.global_id == gid), None)
        if space is not None and len(space.polygon) >= 3:
            w, d = _bbox(space.polygon)
            values = {
                "area": round(_polygon_area(space.polygon), 2),
                "perimeter": _perimeter(space.polygon),
                "width": w,
                "depth": d,
            }
    elif node.kind == "door":
        values = {"width": _door_size(ctx, gid, "width"), "height": _door_size(ctx, gid, "height")}
        door = next((d for d in fp.doors if d.global_id == gid), None) if fp else None
        if door is not None and door.operation_type:
            values["operation"] = door.operation_type
    elif node.kind == "stair" and fp is not None:
        stair = next((s for s in fp.stairs if s.global_id == gid), None)
        if stair is not None:
            if len(stair.polygon) >= 3:
                values["width"], values["depth"] = _bbox(stair.polygon)
            zs = [p.z for p in stair.walk_path]
            if zs:
                values["rise"] = round(max(zs) - min(zs), 3)
                values["length"] = round(
                    sum(math.dist((a.x, a.y, a.z), (b.x, b.y, b.z)) for a, b in zip(stair.walk_path, stair.walk_path[1:])),
                    2,
                )
    values = {k: v for k, v in values.items() if v is not None}
    return {
        "found": True,
        "kind": node.kind,
        "name": _name(ctx, nid),
        "storey": ctx.storey_name(node.storey_global_id) if node.storey_global_id else None,
        "asked": metric,
        "values": values,
    }


_STEM = re.compile(r"[\s:_\-#.]*[0-9][0-9A-Za-z.:_\-]*$")


def _stem(name: str) -> str:
    text = (name or "").strip()
    if not text:
        return "(no name)"
    stem = _STEM.sub("", text).strip(" :-_")
    return stem if stem else "(number only)"


def room_types(ctx: ChatContext, storey: str | None = None, full: bool = False) -> dict:
    """Group rooms by the name with its trailing number removed, e.g. BATHROOM:1717909 -> BATHROOM."""
    gid, missing = _storey_filter(ctx, storey)
    if missing:
        return missing
    spaces = [s for s in ctx.entities.spaces if gid is None or s.storey_global_id == gid]
    shown: dict[str, str] = {}
    counts: Counter = Counter()
    for s in spaces:
        stem = _stem(s.name)
        shown.setdefault(stem.lower(), stem)
        counts[stem.lower()] += 1
    rows = [(shown[k], v) for k, v in counts.most_common()]
    return {
        "found": bool(rows),
        "storey": ctx.storey_name(gid) if gid else None,
        "total": len(spaces),
        "type_count": len(rows),
        "types": [{"name": k, "count": v} for k, v in rows[:MAX_ROWS]],
        "full": full,
    }


def data_quality(ctx: ChatContext, check: str | None = None, full: bool = False) -> dict:
    """Gaps in the model that limit what the graph and route can do. check keeps the rows whose label has that word."""
    fp = ctx.footprints
    graph = ctx.graph
    linked: Counter = Counter()
    door_rooms: dict[str, set[str]] = {}
    for e in graph.edges:
        linked[e.source] += 1
        linked[e.target] += 1
        if e.kind == "space_door":
            door = e.source if e.source.startswith("door:") else e.target
            room = e.target if door == e.source else e.source
            door_rooms.setdefault(door, set()).add(room)
    storey_ids = {s.global_id for s in ctx.entities.storeys}
    space_fp = {s.global_id: s for s in (fp.spaces if fp else [])}
    door_fp = {d.global_id: d for d in (fp.doors if fp else [])}
    stair_fp = {s.global_id: s for s in (fp.stairs if fp else [])}
    nodes = graph.nodes

    def label(n) -> str:
        return n.name or n.id

    spaces = [n for n in nodes if n.kind == "space"]
    doors = [n for n in nodes if n.kind == "door"]
    stairs = [n for n in nodes if n.kind == "stair"]
    named = Counter((n.storey_global_id, (n.name or "").strip().lower()) for n in spaces if (n.name or "").strip())
    checks = [
        ("rooms without a name", [n.id for n in spaces if not (n.name or "").strip()]),
        ("rooms sharing a name with another room on the same storey",
         [label(n) for n in spaces if (n.name or "").strip() and named[(n.storey_global_id, n.name.strip().lower())] > 1]),
        ("rooms without a storey", [label(n) for n in spaces if n.storey_global_id not in storey_ids]),
        ("rooms without a usable plan outline",
         [label(n) for n in spaces if (s := space_fp.get(n.global_id)) is None or s.incomplete or len(s.polygon) < 3]),
        ("rooms with no link at all", [label(n) for n in spaces if not linked[n.id]]),
        ("rooms that contain other rooms (nested parents)", [label(n) for n in spaces if n.nested_parent]),
        ("doors without a plan position",
         [label(n) for n in doors if (d := door_fp.get(n.global_id)) is None or d.incomplete or d.point is None]),
        ("doors linked to no room", [label(n) for n in doors if not door_rooms.get(n.id)]),
        ("doors linked to 3 or more rooms", [label(n) for n in doors if len(door_rooms.get(n.id, ())) >= 3]),
        ("stairs without a plan outline",
         [label(n) for n in stairs if (s := stair_fp.get(n.global_id)) is None or s.incomplete or len(s.polygon) < 3]),
        ("stairs without a walking line", [label(n) for n in stairs if (s := stair_fp.get(n.global_id)) is None or not s.walk_path]),
        ("stairs linked to no room", [label(n) for n in stairs if not linked[n.id]]),
        ("storeys without an elevation", [s.name or s.global_id for s in ctx.entities.storeys if s.elevation is None]),
        ("storeys with no rooms",
         [s.name or s.global_id for s in ctx.entities.storeys if not any(n.storey_global_id == s.global_id for n in spaces)]),
    ]
    if check:
        checks = [(c, items) for c, items in checks if check.lower() in c] or checks
    rows = [{"check": c, "count": len(items), "examples": items[: MAX_ROWS if full else 3]} for c, items in checks]
    return {
        "found": True,
        "check": check,
        "variant": ctx.snapshot.graph_variant,
        "issues": [r for r in rows if r["count"]],
        "clean": [r["check"] for r in rows if not r["count"]],
        "full": full,
    }


def _room_groups(graph) -> tuple[int, int]:
    adj: dict[str, set[str]] = {n.id: set() for n in graph.nodes}
    for e in graph.edges:
        if e.kind in ALL_KINDS and e.source in adj and e.target in adj:
            adj[e.source].add(e.target)
            adj[e.target].add(e.source)
    comp = _components(adj)
    rooms = [n.id for n in graph.nodes if n.kind == "space"]
    groups = _groups(rooms, comp)
    return len(groups), sum(1 for r in rooms if not adj[r])


def graph_diff(ctx: ChatContext) -> dict:
    """The IFC graph against the geometry graph, ignoring removals in the viewer."""
    try:
        ifc = storage.read_graph(ctx.settings, ctx.model_id, "ifc")
        geo = storage.read_graph(ctx.settings, ctx.model_id, "geometry")
    except storage.ModelNotFoundError:
        return {"found": False, "reason": "both graphs are needed"}
    rows = {}
    for label, g in (("ifc", ifc), ("geometry", geo)):
        groups, lonely = _room_groups(g)
        rows[label] = {
            "nodes": len(g.nodes),
            "edges": len(g.edges),
            "room_groups": groups,
            "rooms_without_links": lonely,
            "by_method": dict(sorted(Counter(e.method for e in g.edges).items())),
        }
    ifc_ids = {e.id for e in ifc.edges}
    added = Counter(e.method for e in geo.edges if e.id not in ifc_ids)
    return {"found": True, "graphs": rows, "added": dict(sorted(added.items())), "added_total": sum(added.values())}


def _size(n: int) -> str:
    if n >= 1_048_576:
        return f"{n / 1_048_576:.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n} bytes"


def model_info(ctx: ChatContext) -> dict:
    try:
        meta = storage.read_meta(ctx.settings, ctx.model_id)
    except Exception:
        meta = None
    out: dict = {
        "found": True,
        "file": meta.original_filename if meta else None,
        "size": _size(meta.size_bytes) if meta else None,
        "uploaded": meta.created_at.date().isoformat() if meta else None,
        "format": meta.source_format if meta else None,
    }
    ifc = _open_ifc(ctx) if not meta or meta.source_format == "ifc" else None
    if ifc is None:
        return out
    out["schema"] = ifc.schema

    def first_name(cls: str) -> str | None:
        try:
            ent = next(iter(ifc.by_type(cls)), None)
        except RuntimeError:
            return None
        if ent is None:
            return None
        return getattr(ent, "LongName", None) or getattr(ent, "Name", None)

    out["project"] = first_name("IfcProject")
    out["site"] = first_name("IfcSite")
    out["building"] = first_name("IfcBuilding")
    apps = []
    try:
        for app in ifc.by_type("IfcApplication"):
            name = " ".join(str(x) for x in (app.ApplicationFullName, app.Version) if x)
            if name and name not in apps:
                apps.append(name)
    except RuntimeError:
        pass
    try:
        system = ifc.header.file_name.originating_system
        if system and system not in apps:
            apps.append(str(system))
    except Exception:
        pass
    out["software"] = apps[:3]
    try:
        import ifcopenshell.util.unit as unit

        length = unit.get_project_unit(ifc, "LENGTHUNIT")
        if length is not None:
            prefix = getattr(length, "Prefix", None) or ""
            out["length_unit"] = f"{prefix}{getattr(length, 'Name', '')}".lower() or None
    except Exception:
        pass
    return out


def _by_type(ifc, cls: str):
    try:
        return list(ifc.by_type(cls)), True
    except RuntimeError:
        return [], False


def ifc_classes(ctx: ChatContext, top: int = 15, full: bool = False) -> dict:
    ifc = _open_ifc(ctx)
    if ifc is None:
        return {"found": False, "reason": "no_ifc_file"}
    counts = Counter(e.is_a() for e in ifc.by_type("IfcProduct"))
    rows = counts.most_common()
    limit = MAX_ROWS if full else max(1, int(top))
    return {
        "found": bool(rows),
        "schema": ifc.schema,
        "total": sum(counts.values()),
        "class_count": len(rows),
        "classes": [{"name": k, "count": v} for k, v in rows[:limit]],
        "full": full,
    }


def _type_name(ent) -> str:
    import ifcopenshell.util.element as eu

    kind = eu.get_type(ent)
    name = getattr(kind, "Name", None) if kind is not None else None
    return name or getattr(ent, "ObjectType", None) or "(no type)"


def ifc_types(ctx: ChatContext, ifc_type: str = "IfcDoor", label: str = "", full: bool = False) -> dict:
    ifc = _open_ifc(ctx)
    if ifc is None:
        return {"found": False, "reason": "no_ifc_file"}
    elements, known = _by_type(ifc, ifc_type)
    counts = Counter(_type_name(e) for e in elements)
    rows = counts.most_common()
    return {
        "found": True,
        "ifc_type": ifc_type,
        "label": label or ifc_type.removeprefix("Ifc").lower(),
        "schema": ifc.schema,
        "in_schema": known,
        "total": len(elements),
        "type_count": len(rows),
        "types": [{"name": k, "count": v} for k, v in rows[:MAX_ROWS]],
        "full": full,
    }


def _material_names(mat) -> list[str]:
    if mat is None:
        return []
    if mat.is_a("IfcMaterial"):
        return [mat.Name or "(unnamed material)"]
    for attr in ("ForLayerSet", "ForProfileSet"):
        inner = getattr(mat, attr, None)
        if inner is not None:
            return _material_names(inner)
    out: list[str] = []
    for attr in ("MaterialLayers", "MaterialProfiles", "MaterialConstituents", "Materials"):
        for part in getattr(mat, attr, None) or []:
            for name in _material_names(part if part.is_a("IfcMaterial") else getattr(part, "Material", None)):
                if name not in out:
                    out.append(name)
    if not out and hasattr(mat, "Material"):
        out = _material_names(mat.Material)
    return out


def ifc_materials(ctx: ChatContext, ref: str | None = None, ifc_type: str | None = None,
                  label: str = "", full: bool = False) -> dict:
    """Materials of one element, or how many elements use each material."""
    ifc = _open_ifc(ctx)
    if ifc is None:
        return {"found": False, "reason": "no_ifc_file"}
    if ref:
        nid, matches = ctx.resolve(ref)
        gid = nid.split(":", 1)[1] if nid else str(ref).strip()
        if nid is None and matches:
            return {"found": False, "query": ref, "matches": matches}
        try:
            ent = ifc.by_guid(gid)
        except RuntimeError:
            label = _name(ctx, nid) if nid else ref
            return {"found": False, "query": label, "reason": f"{label} is not in the IFC file"}
        import ifcopenshell.util.element as eu

        names = _material_names(eu.get_material(ent))
        return {"found": True, "mode": "one", "name": getattr(ent, "Name", None) or gid,
                "ifc_type": ent.is_a(), "materials": names}
    counts: Counter = Counter()
    for rel in ifc.by_type("IfcRelAssociatesMaterial"):
        names = _material_names(rel.RelatingMaterial)
        objects = [o for o in rel.RelatedObjects or [] if not ifc_type or o.is_a(ifc_type)]
        for name in names:
            counts[name] += len(objects)
    rows = [(k, v) for k, v in counts.most_common() if v]
    return {
        "found": True,
        "mode": "all",
        "ifc_type": ifc_type,
        "label": label or (ifc_type.removeprefix("Ifc").lower() if ifc_type else "element"),
        "material_count": len(rows),
        "materials": [{"name": k, "count": v} for k, v in rows[: MAX_ROWS if full else 10]],
        "full": full,
    }


def _truthy(value) -> bool:
    return value not in (None, "", False) and str(value).strip().lower() not in ("false", "no", "none", "n/a", "-")


def ifc_filter(
    ctx: ChatContext,
    ifc_type: str = "IfcWall",
    prop: str = "",
    value: bool | str | None = None,
    label: str = "",
    flag: str = "",
    storey: str | None = None,
    count_only: bool = False,
    full: bool = False,
) -> dict:
    """Elements of one IFC class whose property set value matches, e.g. IsExternal true."""
    ifc = _open_ifc(ctx)
    if ifc is None:
        return {"found": False, "reason": "no_ifc_file"}
    if not prop:
        return {"found": False, "reason": "missing property"}
    gid = _resolve_storey(ctx, storey) if storey else None
    if storey and gid is None:
        return {"found": False, "query": storey, "reason": "storey_not_found"}
    import ifcopenshell.util.element as eu

    key = re.sub(r"[\s_]", "", prop).lower()
    elements, known = _by_type(ifc, ifc_type)
    if gid:
        elements = [e for e in elements if _ifc_storey_gid(e) == gid]
    want = value if isinstance(value, bool) or value is None else str(value).strip().lower()
    if isinstance(want, str) and want in ("true", "yes"):
        want = True
    elif isinstance(want, str) and want in ("false", "no"):
        want = False
    hits, with_prop = [], 0
    for ent in elements:
        found = [
            v
            for props in (eu.get_psets(ent) or {}).values()
            for k, v in props.items()
            if re.sub(r"[\s_]", "", k).lower() == key
        ]
        if not found:
            continue
        with_prop += 1
        if want is None:
            ok = any(_truthy(v) for v in found)
        elif isinstance(want, bool):
            ok = any((v is want) or (isinstance(v, str) and v.strip().lower() == str(want).lower()) for v in found)
        else:
            ok = any(want in str(v).lower() for v in found)
        if ok:
            hits.append(ent)
    return {
        "found": True,
        "ifc_type": ifc_type,
        "label": label or ifc_type.removeprefix("Ifc").lower(),
        "flag": flag or prop,
        "prop": prop,
        "value": value,
        "in_schema": known,
        "storey": ctx.storey_name(gid) if gid else None,
        "among": len(elements),
        "with_prop": with_prop,
        "total": len(hits),
        "count_only": count_only,
        "matches": [getattr(e, "Name", None) or e.GlobalId for e in hits[:MAX_ROWS]],
        "full": full,
    }


HELP_TOPICS = [
    ("Overview", ["summarise the building", "tell me about {storey}", "rooms and area per floor", "how tall is the building"]),
    ("Find things", ["which rooms are on {storey}", "where is {room}", "how many toilets are there", "what kinds of rooms are there"]),
    ("One item", ["how big is {room}", "how wide is {door}", "what is next to {room}", "which floors does {stair} serve"]),
    ("Routes and distance", ["route from {room} to {room2}", "how far is {room} from {room2}",
                             "is there another route", "rooms within 10 m of {room}"]),
    ("Exits and access", ["nearest exit to {room}", "can every room reach an exit", "which room is farthest from an exit",
                          "can I get from {room} to {room2} without stairs"]),
    ("What if", ["what if {door} is removed", "which doors would cut off the most rooms", "busiest exit in an evacuation",
                 "what is removed right now"]),
    ("Graph and data", ["are all the rooms connected", "any problems with the model", "compare the IFC and geometry graphs",
                        "why is {door} linked"]),
    ("IFC file", ["what software made this file", "how many walls are there", "what types of doors are there",
                  "which walls are load-bearing", "materials of {door}", "IFC properties of {door}"]),
]


def help_topics(ctx: ChatContext) -> dict:
    """Example questions, filled with names from this model."""

    def pick(kind: str, skip: str = "") -> str:
        names = sorted({n.name for n in ctx.graph.nodes if n.kind == kind and n.name and n.name != skip})
        return names[0] if names else f"a {kind if kind != 'space' else 'room'}"

    room = pick("space")
    fill = {
        "room": room,
        "room2": pick("space", room),
        "door": pick("door"),
        "stair": pick("stair"),
        "storey": next((s.name for s in _ordered_storeys(ctx) if s.name), "a storey"),
    }
    return {
        "found": True,
        "topics": [{"title": t, "examples": [e.format(**fill) for e in ex]} for t, ex in HELP_TOPICS],
    }


OVERVIEW_TOOLS = {
    "building_summary": building_summary,
    "storey_summary": storey_summary,
    "breakdown": breakdown,
    "vertical_links": vertical_links,
    "measure": measure,
    "room_types": room_types,
    "data_quality": data_quality,
    "graph_diff": graph_diff,
    "model_info": model_info,
    "ifc_classes": ifc_classes,
    "ifc_types": ifc_types,
    "ifc_materials": ifc_materials,
    "ifc_filter": ifc_filter,
    "help": help_topics,
}
