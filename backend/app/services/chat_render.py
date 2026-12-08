"""Fixed templates for tool results. No model touches this text."""

from __future__ import annotations

NO_ANSWER = "The building data does not contain an answer to that."


PREVIEW = 5


def _lines(rows: list[str]) -> str:
    return "\n".join(f"- {r}" for r in rows)


def _preview(rows: list[str], total: int, full: bool) -> str:
    """Up to PREVIEW rows unless the question asked for the whole list."""
    if full or total <= PREVIEW:
        shown = rows
        more = f"\n(showing {len(rows)} of {total})" if total > len(rows) else ""
        return _lines(shown) + more
    return _lines(rows[:PREVIEW]) + f"\n...and {total - PREVIEW} more. Ask to list them all."


def _names(names: list[str], total: int, full: bool) -> str:
    if full or total <= PREVIEW:
        tail = f" (showing {len(names)} of {total})" if total > len(names) else ""
        return ", ".join(names) + tail
    return ", ".join(names[:PREVIEW]) + f" and {total - PREVIEW} more"


def _not_found(r: dict) -> str:
    if r.get("matches"):
        return f"\"{r.get('query')}\" matches more than one item. Be more specific:\n" + _lines(r["matches"])
    if r.get("reason"):
        return f"{NO_ANSWER} ({r['reason']})"
    if not r.get("query"):
        where = f" on {r['storey']}" if r.get("storey") else ""
        return f"No {r.get('kind') or 'match'}{where} in the data."
    return f"Nothing in the data matches \"{r.get('query')}\"."


def _list_storeys(r: dict) -> str:
    rows = [
        f"{s['name'] or s['id']}: elevation {s['elevation_m'] if s['elevation_m'] is not None else 'unknown'} m, {_n(s['space_count'], 'room')}"
        for s in r["storeys"]
    ]
    return f"{len(rows)} storeys:\n" + _lines(rows)


def _find_spaces(r: dict) -> str:
    where = f" on {r['storey']}" if r.get("storey") else ""
    if r.get("live_only") and r.get("count_only"):
        n, m = r["total"], r.get("among", r["total"])
        if n == 0:
            return f"None of the {m} rooms{where} are live."
        word = "is" if n == 1 else "are"
        return f"{n} of {m} rooms{where} {word} live."
    if r.get("category"):
        noun = r["category"] if r["total"] == 1 else _plural(r["category"])
        if r["total"] == 0:
            return f"No room{where} has a name that marks it as a {r['category']}."
        head = f"{r['total']} {noun}{where}, going by room names"
        if r.get("count_only"):
            return head + "."
        rows = [f"{s['name']}{' [removed]' if s['removed'] else ''}" for s in r["spaces"]]
        return head + ":\n" + _preview(rows, r["total"], r.get("full", False))
    if r.get("count_only"):
        return _there_are(r["total"], "room", where)
    rows = [f"{s['name']} ({s['node_id']}){' [removed]' if s['removed'] else ''}" for s in r["spaces"]]
    return f"{_n(r['total'], 'room')}{where}:\n" + _preview(rows, r["total"], r.get("full", False))


def _plural(word: str) -> str:
    if word.endswith(("s", "x", "ch", "sh")):
        return word + "es"
    if word.endswith("y") and word[-2:-1] not in "aeiou":
        return word[:-1] + "ies"
    return word + "s"


def _match_line(m: dict) -> str:
    line = f"{m['kind']} {m['name']} ({m['node_id']})"
    if m.get("storey"):
        line += f", {m['storey']}"
    if "removed" in m:
        line += ", Removed" if m["removed"] else ", Live"
    if m.get("connections"):
        line += ", " + ", ".join(m["connections"])
    return line


def _find_by_name(r: dict) -> str:
    where = f" on {r['storey']}" if r.get("storey") else ""
    if r.get("live_only") and r.get("among") is not None and r.get("count_only"):
        noun = _noun(r.get("kind") or "item", r["among"])
        n = r["total"]
        if n == 0:
            return f"None of the {r['among']} {noun}{where} are live."
        return f"{n} of {r['among']} {noun}{where} {'is' if n == 1 else 'are'} live."
    if r.get("count_only"):
        if r.get("among") is not None and r.get("kind") == "exit":
            n, total = r["total"], r["among"]
            if n == 0:
                return f"None of the {total} doors are exits{where}."
            return f"{n} of {total} doors {'is an exit' if n == 1 else 'are exits'}{where}."
        if r.get("complement") and r.get("among") is not None:
            n, total = r["total"], r["among"]
            if n == 0:
                return f"None of the {total} doors are not exits{where}."
            return f"{n} of {total} doors are not exits{where}."
        kind = r.get("kind") or "match"
        return _there_are(r["total"], kind, where)
    rows = [_match_line(m) for m in r["matches"]]
    query = (r.get("query") or "").strip()
    kind = r.get("kind")
    if query:
        head = f'{r["total"]} matches for "{query}"{where}'
    elif kind:
        word = kind if kind.endswith("s") else f"{kind}s"
        head = f"{r['total']} {word}{where}"
    else:
        head = f"{r['total']} matches{where}"
    return head + ":\n" + _preview(rows, r["total"], r.get("full", True))


def _element(r: dict) -> str:
    if r.get("doors_only"):
        names = []
        for edge in r["links"]:
            if edge["to"] not in names:
                names.append(edge["to"])
        name = r["name"] or r["global_id"]
        if r.get("count_only"):
            word = "door" if len(names) == 1 else "doors"
            return f"{name} has {len(names)} {word}."
        if not names:
            return f"{name} has no doors."
        return f"{name} connects to {len(names)} doors: " + ", ".join(names) + "."
    if r.get("kind") == "storey":
        return _list_storeys(r)
    kind = {"space": "Region", "door": "Door", "stair": "Stair", "lift": "Lift"}.get(r["kind"], r["kind"])
    head = f"{kind} {r['name'] or r['global_id']} ({r['node_id']})"
    rows = []
    if r.get("storey"):
        rows.append(f"Level: {r['storey']}")
    rows.append("Routing: " + ("Removed" if r["removed"] else "Live"))
    linked = []
    for edge in r["links"]:
        if edge["to"] not in linked:
            linked.append(edge["to"])
    rows.append("Connections: " + (", ".join(linked) if linked else "None linked"))
    fp = r.get("footprint")
    if fp:
        rows.append("footprint: " + ", ".join(f"{k}={v}" for k, v in fp.items()))
    if r.get("nested_parent"):
        rows.append("contains other rooms on the same storey (nested parent)")
    rows.append(f"{r['link_count']} links in the {r['variant']} graph")
    for e in r["links"]:
        rows.append(
            f"{e['edge_id']}: {e['method']}{' (inferred)' if e['inferred'] else ''} to {e['to']}"
            + (" [removed]" if e["removed"] else "")
        )
    return head + "\n" + _lines(rows)


_WALK_TO = {"exit_m": "exit", "stair_m": "stair", "lift_m": "lift"}
_SIZE_WORDS = {
    "area": ("larger than", "smaller than", "m²"),
    "width": ("wider than", "narrower than", "m"),
    "height": ("taller than", "shorter than", "m"),
}


def _select(r: dict) -> str:
    where = f" on {r['storey']}" if r.get("storey") else ""
    unit = _noun(r["member"], 1) if r.get("metric") == "count" else {
        "doors": "door", "stairs": "stair", "connections": "connection",
        "width": "m wide", "area": "m²", "height": "m tall", "perimeter": "m of perimeter",
    }.get(r["metric"], r["metric"])
    words = {"gt": "more than", "gte": "at least", "lt": "under", "lte": "at most", "eq": "exactly"}
    verbs = ("has", "have")
    sized = _SIZE_WORDS.get(r["metric"])
    if sized:
        bigger, smaller, suffix = sized
        word = {"gt": bigger, "lt": smaller}.get(r["op"], words.get(r["op"], r["op"]))
        phrase = f"{word} {r['value']:g} {suffix}"
        verbs = ("is", "are")
    elif r["metric"] == "perimeter":
        phrase = f"a perimeter of {words.get(r['op'], r['op'])} {r['value']:g} m"
    elif r["metric"] in _WALK_TO:
        target = _WALK_TO[r["metric"]]
        phrase = f"a walk of {words.get(r['op'], r['op'])} {r['value']:g} m to the nearest {target}"
    else:
        phrase = _cmp_phrase(r["op"], r["value"], unit)
    noun = _noun(r["kind"], r["compared"])
    total = r["total"]
    note = _set_note(r)
    if total == 0 and r["op"] == "eq" and r["value"] == 0:
        head = f"Every one of the {r['compared']} {noun}{where} has at least one {unit}{note}."
    elif total == 0:
        head = f"None of the {r['compared']} {noun}{where} {verbs[1]} {phrase}{note}."
    elif total == 1:
        head = f"1 of {r['compared']} {noun}{where} {verbs[0]} {phrase}{note}."
    else:
        head = f"{total} of {r['compared']} {noun}{where} {verbs[1]} {phrase}{note}."
    if r.get("count_only") or total == 0:
        return head
    rows = [f"{m['name']}: {_select_value(r, m, unit)}" for m in r["matches"]]
    return head + "\n" + _preview(rows, total, r.get("full", False))


def _select_value(r: dict, match: dict, unit: str) -> str:
    if r["metric"] in ("area", "width", "height", "connections", "perimeter", *_WALK_TO):
        return _value(r["metric"], match["value"])
    n = int(match["value"])
    return f"{n} {unit if n == 1 else unit + 's'}"


_NO_ENDPOINTS = "No route is selected. Pick an origin and destination, or name them in the question."


def _route_summary(r: dict) -> str | None:
    kind = r.get("summary")
    if kind == "storeys":
        names = r.get("storeys_on_path") or []
        if not names:
            return "The route does not pass through a named level."
        word = "level" if len(names) == 1 else "levels"
        return f"The route passes through {len(names)} {word}: {', '.join(names)}."
    if kind == "rooms":
        names = r.get("rooms_on_path") or []
        return f"The route passes through {len(names)} {'room' if len(names) == 1 else 'rooms'}: {', '.join(names)}."
    if kind == "doors":
        names = r.get("doors_on_path") or []
        if not names:
            return "The route uses no doors."
        return f"The route uses {len(names)} {'door' if len(names) == 1 else 'doors'}: {', '.join(names)}."
    if kind == "stairs":
        names = r.get("stairs_on_path") or []
        if not names:
            return "The route uses no stairs or lifts."
        return f"The route uses {', '.join(names)}."
    if kind == "length":
        return (
            f"The route is about {r['length_m']:g} m long ({r['hops']} hops), "
            "measured through room centres and door points."
        )
    return None


def _route_explain(r: dict) -> str:
    if r.get("reason") == "no_route_endpoints":
        return _NO_ENDPOINTS
    if r.get("found") and r.get("summary"):
        short = _route_summary(r)
        if short:
            return short
    if not r.get("hop_list") and not r.get("found"):
        tail = f" {r['message']}" if r.get("message") else f" ({r.get('reason')})"
        return f"No path from {r.get('origin')} to {r.get('destination')}.{tail}"
    extra = ""
    if r.get("via"):
        extra += f" Via {r['via']}."
    if r.get("avoid"):
        extra += f" Avoiding {r['avoid']}."
    if r.get("length_m") is not None:
        extra += f" About {r['length_m']:g} m long through room centres and door points."
    head = (
        f"Shortest path on the {r['variant']} graph from {r['origin']} to {r['destination']}: "
        f"{r['hops']} hops.{extra} Rule: {r['cost_rule']}. "
        f"{r['removed_node_count']} removed nodes and {r['removed_edge_count']} removed links were excluded."
    )
    rows = [
        f"{h['from']} -> {h['to']} via {h['edge_id']} ({h['method']}{', inferred' if h['inferred'] else ''})"
        for h in r["hop_list"]
    ]
    return head + "\n" + _lines(rows)


def _heal_explain(r: dict) -> str:
    kind = r["heal"]
    if kind == "space_pair":
        rows = [
            f"{e['edge_id']}: {e['method']}{' (inferred)' if e['inferred'] else ''}"
            + (", with a portal point" if e["has_portal"] else "")
            for e in r["direct_links"]
        ] or ["no direct link between them"]
        rows += [f"shared door: {d}" for d in r["shared_doors"]]
        return f"{r['target']}. Rule: {r['rule']}.\n" + _lines(rows)

    head = f"{'Door' if kind == 'door_space' else 'Stair'} heal for {r['target']}."
    rows = [
        f"stored {e['edge_id']}: {e['method']}{' (inferred)' if e['inferred'] else ''} to {e['to']}"
        for e in r["stored_links"]
    ]
    if kind == "door_space":
        if r.get("rule"):
            rows.insert(0, f"rule: {r['rule']}")
        if r.get("ifc_links"):
            rows.append("IFC already links: " + ", ".join(r["ifc_links"]))
        if r.get("skip"):
            rows.append(f"heal skipped: {r['skip']}")
        if "candidates" in r:
            rows.append(f"{len(r['candidates'])} candidates: " + (", ".join(r["candidates"]) or "none"))
            rows.append("picker winner: " + (", ".join(r["winner"]) or "none"))
    else:
        rows.insert(0, f"rule: {r['rule']}")
        if r.get("skip"):
            rows.append(f"heal skipped: {r['skip']}")
        for s in r.get("storeys", []):
            if s.get("ifc_links"):
                rows.append(f"{s['storey']}: IFC already links {', '.join(s['ifc_links'])}")
            else:
                rows.append(
                    f"{s['storey']}: picker winner {s['winner'] or 'none'}; stored {', '.join(s['stored_heal']) or 'none'}"
                )
    agree = r.get("agrees_with_stored")
    if agree is False:
        tail = "The picker disagrees with the stored graph"
        if r.get("stored_heal") is not None:
            tail += f" (stored heal: {', '.join(r['stored_heal']) or 'none'})"
        rows.append(tail + ". The stored graph may predate the current removals; a reheal would change it.")
    elif agree is True:
        rows.append("The picker agrees with the stored graph.")
    return head + "\n" + _lines(rows)


def _removed_status(r: dict) -> str:
    if r.get("mode") == "one":
        live_asked = r.get("asked") == "live"
        if r["removed"]:
            return f"{'No' if live_asked else 'Yes'}. {r['name']} is removed in the viewer, so routes and answers leave it out."
        return f"{'Yes' if live_asked else 'No'}. {r['name']} is live."
    if r.get("mode") == "set":
        where = f" on {r['storey']}" if r.get("storey") else ""
        noun = _noun(r.get("kind") or "item", r["among"])
        n = r["total"]
        if n == 0:
            return f"None of the {r['among']} {noun}{where} are removed."
        head = f"{n} of {r['among']} {noun}{where} {'is' if n == 1 else 'are'} removed"
        if r.get("count_only"):
            return head + "."
        return head + ": " + _names(r["names"], n, r.get("full", False)) + "."
    rows = [f"{n['node']}{'' if n['in_graph'] else ' (not in this graph)'}" for n in r["removed_nodes"]]
    rows += [f"link {e}" for e in r["removed_edges"]]
    head = (
        f"{r['removed_node_count']} removed nodes and {r['removed_edge_count']} removed links "
        f"in the viewer ({r['variant']} graph)."
    )
    return head + ("\n" + _lines(rows) if rows else "")


def _graph_summary(r: dict) -> str:
    rows = [f"{k}: {v}" for k, v in r["nodes_by_kind"].items()]
    rows += [f"{k}: {v}" for k, v in r["edges_by_method"].items()]
    rows.append(f"inferred links: {r['inferred_edges']}")
    rows.append(f"nested parent rooms: {r['nested_parents']}")
    return f"The {r['variant']} graph has {r['node_count']} nodes and {r['edge_count']} links.\n" + _lines(rows)


def _ifc_search(r: dict) -> str:
    if "psets" in r:
        return _ifc_props(r)
    rows = [
        f"{m['ifc_type']} {m.get('name') or ''} ({m['global_id']})".replace("  ", " ")
        for m in r["matches"]
    ]
    return f"{r['total']} IFC elements match \"{r['query']}\":\n" + _lines(rows)


def _ifc_count(r: dict) -> str:
    place = (
        f" in {r['space']}" if r.get("space")
        else f" on {r['storey']}" if r.get("storey")
        else " in the IFC file"
    )
    if r.get("in_schema") is False:
        return (
            f"This file's schema ({r.get('schema')}) has no {r.get('ifc_type')} class, "
            f"so it holds no {r.get('label') or 'item'}s under that name."
        )
    body = _there_are(r["total"], r.get("label") or "item")[:-1] + place + "."
    if not r.get("exists"):
        return body
    return ("Yes. " if r["total"] else "No. ") + body


def _ifc_props(r: dict) -> str:
    head = f"{r['ifc_type']} {r.get('name') or ''} ({r['global_id']})".replace("  ", " ")
    rows = [f"{k}: {v}" for k, v in (r.get("attributes") or {}).items()]
    for k in ("description", "object_type"):
        if r.get(k):
            rows.append(f"{k}: {r[k]}")
    for pset, props in r["psets"].items():
        label = pset or "properties"
        rows.append(f"{label}: " + (", ".join(f"{k}={v}" for k, v in props.items()) or "(empty)"))
    return head + ("\n" + _lines(rows) if rows else "")


_NOUN = {"space": "room", "door": "door", "exit": "exit", "stair": "stair", "lift": "lift", "storey": "storey"}
_UNIT = {"area": " m²", "width": " m", "height": " m", "elevation": " m", "connections": "", "perimeter": " m",
         "exit_m": " m walk", "stair_m": " m walk", "lift_m": " m walk"}
_COUNTED = {"doors": "door", "stairs": "stair", "rooms": "room", "exits": "exit"}
_AFTER = {
    ("exit_m", "max"): "farthest from an exit",
    ("exit_m", "min"): "closest to an exit",
    ("stair_m", "max"): "farthest from a stair",
    ("stair_m", "min"): "closest to a stair",
    ("lift_m", "max"): "farthest from a lift",
    ("lift_m", "min"): "closest to a lift",
    ("doors", "max"): "with the most doors",
    ("doors", "min"): "with the fewest doors",
    ("stairs", "max"): "with the most stair links",
    ("stairs", "min"): "with the fewest stair links",
    ("rooms", "max"): "with the most rooms",
    ("rooms", "min"): "with the fewest rooms",
    ("perimeter", "max"): "with the longest perimeter",
    ("perimeter", "min"): "with the shortest perimeter",
}
"""Ranks that read as a phrase after the noun: the room farthest from an exit."""
_SUPER = {
    ("area", "max"): "largest",
    ("area", "min"): "smallest",
    ("width", "max"): "widest",
    ("width", "min"): "narrowest",
    ("height", "max"): "tallest",
    ("height", "min"): "shortest",
    ("elevation", "max"): "highest",
    ("elevation", "min"): "lowest",
    ("connections", "max"): "most connected",
    ("connections", "min"): "least connected",
}


def _noun(kind: str, n: int = 2) -> str:
    word = _NOUN.get(kind, kind)
    return word if n == 1 else f"{word}s"


def _value(metric: str, v) -> str:
    if v is None:
        return "unknown"
    if metric == "connections":
        return f"{int(v)} connection{'' if int(v) == 1 else 's'}"
    if metric in _COUNTED:
        return f"{int(v)} {_COUNTED[metric]}{'' if int(v) == 1 else 's'}"
    return f"{v:g}{_UNIT.get(metric, '')}"


def _title(metric: str, direction: str, noun: str, where: str = "") -> str:
    """'largest room on Level 1' or 'room on Level 1 farthest from an exit'."""
    after = _AFTER.get((metric, direction))
    if after:
        return f"{noun}{where} {after}"
    word = _SUPER.get((metric, direction), f"{direction} {metric}")
    return f"{word} {noun}{where}"


def _set_note(r: dict) -> str:
    notes = []
    if r.get("without_value"):
        notes.append(f"{r['without_value']} had no {r['metric']} in the data")
    if r.get("removed_left_out"):
        notes.append(f"{r['removed_left_out']} removed left out")
    return f" ({'; '.join(notes)})" if notes else ""


def _there_are(n: int, singular: str, where: str = "") -> str:
    plural = singular if singular.endswith("s") else f"{singular}s"
    if n == 0:
        return f"There are no {plural}{where}."
    if n == 1:
        return f"There is 1 {singular}{where}."
    return f"There are {n} {plural}{where}."


def _cmp_phrase(op: str, value: float, unit: str) -> str:
    number = int(value) if value == int(value) else value
    if op == "gt" and number == 0:
        return f"at least one {unit}"
    if op == "eq" and number == 0:
        return f"no {unit}s"
    words = {"gt": "more than", "gte": "at least", "lt": "fewer than", "lte": "at most", "eq": "exactly"}
    shown = f"{number:g}" if isinstance(number, float) else str(number)
    noun = unit if number == 1 else f"{unit}s"
    return f"{words.get(op, op)} {shown} {noun}"


def _nth(n: int) -> str:
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _rank(r: dict) -> str:
    if r.get("place"):
        winners = r["winners"]
        shown = _value(r["metric"], winners[0]["value"]) if winners else ""
        title = _title(r["metric"], r["direction"], _noun(r["kind"], len(winners)))
        if len(winners) == 1:
            head = f"The {_nth(r['place'])} {title} is {winners[0]['name']}: {shown}."
        else:
            names = ", ".join(w["name"] for w in winners[:-1]) + " and " + winners[-1]["name"]
            head = f"The {_nth(r['place'])} {title} are {names}, each {shown}."
        if r.get("ranking"):
            head += "\nFull ranking:\n" + _lines(
                [f"{i}. {w['name']}: {_value(r['metric'], w['value'])}" for i, w in enumerate(r["ranking"], 1)]
            )
        return head
    if r.get("ranking") and r.get("full") and not r.get("place"):
        sense = "biggest to smallest" if r["direction"] == "max" else "smallest to biggest"
        if r["metric"] != "area":
            key = (r["metric"], r["direction"])
            sense = f"{_AFTER.get(key) or _SUPER.get(key, r['metric'])} first"
        rows = [f"{i}. {w['name']}: {_value(r['metric'], w['value'])}" for i, w in enumerate(r["ranking"], 1)]
        return f"{r['compared']} {_noun(r['kind'], r['compared'])}, {sense}:\n" + _lines(rows)
    if r.get("metric") == "count":
        member = _noun(r.get("member") or "space", 2)
        word = "most" if r["direction"] == "max" else "fewest"
        winners = r["winners"]
        if len(winners) == 1:
            winner = winners[0]
            return f"{winner['name']} has the {word} {member}: {int(winner['value'])}."
        rows = [f"{w['name']}: {int(w['value'])} {member}" for w in winners]
        return f"{len(winners)} levels tie for the {word} {member}:\n" + _preview(rows, len(rows), r.get("full", False))
    where = f" on {r['storey']}" if r.get("storey") else ""
    winners = r["winners"]
    if r["top"] == 1 and len(winners) == 1:
        w = winners[0]
        head = (
            f"The {_title(r['metric'], r['direction'], _noun(r['kind'], 1), where)} is {w['name']}: "
            f"{_value(r['metric'], w['value'])}. "
            f"Compared {r['compared']} {_noun(r['kind'], r['compared'])}{_set_note(r)}."
        )
    else:
        tie = f" ({len(winners)} tied)" if r["top"] == 1 else ""
        rows = [f"{w['name']}: {_value(r['metric'], w['value'])}" for w in winners]
        head = (
            f"The {_title(r['metric'], r['direction'], _noun(r['kind']), where)}{tie}, "
            f"out of {r['compared']}{_set_note(r)}:\n"
            + _preview(rows, len(rows), r.get("full", False))
        )
    ref = r.get("ref")
    if ref:
        if ref.get("position"):
            head += f"\n{ref['name']} ranks {ref['position']} of {r['compared']}."
        else:
            head += f"\n{ref['name']} is not in this set."
    if r.get("ranking") and r["top"] == 1:
        head += "\nFull ranking:\n" + _lines(
            [f"{i}. {w['name']}: {_value(r['metric'], w['value'])}" for i, w in enumerate(r["ranking"], 1)]
        )
    return head


def _aggregate(r: dict) -> str:
    where = f" on {r['storey']}" if r.get("storey") else ""
    what = "Total" if r["op"] == "total" else "Average"
    head = (
        f"{what} {r['metric']} of the {r['count']} {_noun(r['kind'], r['count'])}{where}: "
        f"{_value(r['metric'], r['value'])}{_set_note(r)}."
    )
    return head + f" Range {_value(r['metric'], r['min'])} to {_value(r['metric'], r['max'])}."


def _compare(r: dict) -> str:
    rows = []
    for item in r["items"]:
        vals = ", ".join(
            _value(m, v) if m == "connections" or m in _COUNTED else f"{m} {_value(m, v)}"
            for m, v in item["values"].items()
        )
        rows.append(f"{item['name']}: {vals}")
    more = {"area": "larger", "width": "wider", "height": "taller", "elevation": "higher",
            "connections": "more connected", "perimeter": "longer around"}
    verdicts = []
    for metric, names in r["leaders"].items():
        one = len(names) == 1
        if len(names) == len(r["items"]):
            verdicts.append(f"they are equal on {metric}")
        elif metric in _COUNTED:
            most = "more" if len(r["items"]) == 2 else "the most"
            verdicts.append(f"{' and '.join(names)} {'has' if one else 'have'} {most} {metric}")
        else:
            word = more.get(metric, f"higher on {metric}") if len(r["items"]) == 2 else _SUPER.get((metric, "max"), metric)
            verdicts.append(f"{' and '.join(names)} {'is' if one else 'are'} {word}")
    head = (verdicts[0][0].upper() + "; ".join(verdicts)[1:] + ".") if verdicts else "No shared value to compare."
    return head + "\n" + _lines(rows)


def _connectivity(r: dict) -> str:
    links = "doors and stairs"
    if r["mode"] == "one":
        if r["removed"]:
            return f"{r['a']} is removed in the viewer, so it is cut off from everything right now."
        others = r["group_size"] - 1
        if r.get("list_group"):
            if not others:
                return f"{r['a']} cannot reach any other live room."
            head = f"From {r['a']} you can reach {_n(others, 'other live room')}"
            head += " (the whole connected building)" if r["in_main"] else ""
            return head + ":\n" + _preview(r["group"], others, r.get("full", False))
        if r["in_main"]:
            return f"Yes. {r['a']} is in the main connected group of {r['main_size']} live rooms."
        if not r["live_links"]:
            why = (
                f"all {r['link_count']} of its links lead to removed items"
                if r["link_count"]
                else "the data gives it no door, stair, or opening"
            )
            return f"No. {r['a']} has no live link at all: {why}."
        head = f"No. {r['a']} is cut off from the main group of {r['main_size']} rooms."
        if others:
            head += f" It reaches only {others} other {'room' if others == 1 else 'rooms'}: {_names(r['group'], others, False)}."
        return head
    if r["mode"] == "pair":
        if r["removed"]:
            return f"{', '.join(r['removed'])} is removed, so it cannot be reached right now."
        if r["hops"] is not None:
            return f"Yes. {r['a']} reaches {r['b']} in {r['hops']} hops through {links}."
        if r["heal_hops"] is not None:
            return (
                f"Only through a space heal. {r['a']} reaches {r['b']} in {r['heal_hops']} hops "
                f"when inferred room-to-room links count; through {links} alone it does not."
            )
        return f"No. {r['a']} cannot reach {r['b']}, even with space heals."

    where = f" on {r['storey']}" if r.get("storey") else ""
    noun = _noun(r["kind"], r["total"])
    removed = (
        f" {r['removed_left_out']} removed {_noun(r['kind'], r['removed_left_out'])} left out."
        if r.get("removed_left_out")
        else ""
    )
    scope = " Paths may pass through other storeys." if r.get("storey") else ""
    full = r.get("full", False)

    if r["mode"] == "target":
        if not r["target_count"]:
            return f"There are no live {_noun(r['target'])} in this model."
        target = ("an " if r["target"] == "exit" else "a ") + _noun(r["target"], 1)
        if not r["unreached_count"]:
            return f"Yes. Every one of the {r['total']} live {noun}{where} can reach {target} through {links}.{scope}{removed}"
        head = (
            f"No. {r['unreached_count']} of {r['total']} {noun}{where} cannot reach {target} "
            f"through {links}: {_names(r['unreached'], r['unreached_count'], full)}."
        )
        if r["via_heal"]:
            head += f" {', '.join(r['via_heal'])} would, through a space heal."
        return head + scope + removed

    joined = "doors, stairs, and openings"
    if r["pieces"] <= 1:
        return (
            f"All {r['total']} live {noun}{where} are connected through {joined}; none is cut off."
            f"{scope}{removed}"
        )
    sizes = r["piece_sizes"]
    if len(sizes) > 1 and sizes[0] == sizes[1]:
        head = (
            f"No. The {r['total']} {noun}{where} split into {r['pieces']} separate groups "
            f"that do not reach each other through {joined}:\n"
        )
        groups = [
            f"{size} {_noun(r['kind'], size)}: {_names(names, size, full)}"
            for size, names in zip(sizes, r["piece_names"])
        ]
        return (head + _preview(groups, r["pieces"], full) + "\n" + (scope + removed).strip()).rstrip()
    head = (
        f"No. {r['main_size']} of {r['total']} {noun}{where} form the main connected group through {joined}; "
        f"{r['cut_off_count']} {'is' if r['cut_off_count'] == 1 else 'are'} cut off: "
        f"{_names(r['cut_off'], r['cut_off_count'], full)}."
    )
    if r["via_heal"]:
        head += f" {', '.join(r['via_heal'])} join{'s' if len(r['via_heal']) == 1 else ''} the rest only through a space heal."
    if r["no_links"]:
        head += f" {', '.join(r['no_links'])} {'has' if len(r['no_links']) == 1 else 'have'} no door or stair link at all."
    if r["pieces"] > 2:
        head += f" There are {r['pieces']} separate groups (sizes {', '.join(map(str, r['piece_sizes']))})."
    return head + scope + removed


def _what_if_removed(r: dict) -> str:
    where = f" on {r['storey']}" if r.get("storey") else ""
    noun = _noun(r["kind"])
    gone = r.get("removed_all") or [r["removed"]]
    what = gone[0] if len(gone) == 1 else ", ".join(gone[:-1]) + " and " + gone[-1]
    note = f" {'It is' if len(gone) == 1 else 'They are'} already removed in the viewer." if r["already_removed"] else ""
    n = r["newly_cut_count"]
    names = _names(r["newly_cut"], n, r.get("full", False))
    if r.get("target"):
        target = ("an " if r["target"] == "exit" else "a ") + _noun(r["target"], 1)
        if not n:
            return f"Removing {what} does not stop any {_noun(r['kind'], 1)}{where} reaching {target}.{note}"
        return (
            f"Removing {what} leaves {n} {_noun(r['kind'], n)}{where} unable to reach {target}: {names}.{note}"
        )
    if not n:
        return (
            f"Removing {what} does not cut off any {noun}{where}. "
            f"Groups before: {r['pieces_before']}, after: {r['pieces_after']}.{note}"
        )
    return (
        f"Removing {what} cuts off {n} {_noun(r['kind'], n)}{where} "
        f"from the rooms they were joined to: {names}. "
        f"Groups before: {r['pieces_before']}, after: {r['pieces_after']}.{note}"
    )


def _nearest(r: dict) -> str:
    target = _noun(r["target"], 1)
    if not r["results"]:
        if not r["target_count"]:
            return f"There are no live {_noun(r['target'])} in this model."
        return f"No {target} can be reached from {r['from']} on the current graph."
    best = r["results"][0]
    dist = f", {best['plan_m']} m in a straight line" if best["plan_m"] is not None else ""
    level = f" on {best['storey']}" if best.get("storey") else ""
    head = f"The nearest {target} to {r['from']} is {best['name']}{level}: {best['hops']} hops{dist}."
    others = r["results"][1:]
    if others:
        head += "\nNext:\n" + _lines(
            [
                f"{o['name']}: {o['hops']} hops" + (f", {o['plan_m']} m" if o["plan_m"] is not None else "")
                for o in others
            ]
        )
    return head + "\nHops follow the route rule: every link weighs 1."


def _n(count: int, word: str) -> str:
    return f"{count} {word if count == 1 else _plural(word)}"


def _join(names: list[str]) -> str:
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _m(value) -> str:
    return f"{value:g} m" if isinstance(value, (int, float)) else "unknown"


def _building_summary(r: dict) -> str:
    c = r["counts"]
    span = f"{r['span_m']:g} m" if r.get("span_m") is not None else None
    if r.get("focus") == "height":
        if span is None:
            return "The storeys do not have enough elevations to give a height."
        return (
            f"The storey floor levels span {span}, from {r['lowest']} to {r['highest']}. "
            "IFC storeys give floor levels only, so the height above the top floor is not included."
        )
    name = r.get("file") or "This model"
    levels = f" ({r['lowest']} to {r['highest']})" if r["storey_count"] > 1 else ""
    head = (
        f"{name} has {_n(r['storey_count'], 'storey')}{levels}, {_n(c['space']['live'], 'room')}, "
        f"{_n(c['door']['live'], 'door')}, {_n(c['exit']['live'], 'exit')}, {_n(c['stair']['live'], 'stair')} "
        f"and {_n(c['lift']['live'], 'lift')}."
    )
    rows = [f"Room floor area: {r['area_m2']:g} m² across {r['area_rooms']} measured rooms."]
    if r["groups"] <= 1:
        rows.append("All live rooms are connected.")
    else:
        rows.append(f"The live rooms form {r['groups']} separate groups; the largest has {r['main_group']} rooms.")
    if span:
        rows.append(f"Floor levels span {span} from the lowest to the highest storey.")
    gone = [_n(v["removed"], {"space": "room"}.get(k, k)) for k, v in c.items() if v["removed"] and k != "exit"]
    if gone:
        rows.append("Removed in the viewer: " + ", ".join(gone) + ".")
    return head + "\n" + _lines(rows)


def _storey_summary(r: dict) -> str:
    c = r["counts"]
    elev = f", at elevation {r['elevation']:g} m" if r.get("elevation") is not None else ""
    head = f"{r['name']} is storey {r['position']} of {r['storey_count']} from the bottom{elev}."
    rows = [
        f"{_n(c['space']['live'], 'room')} ({r['area_m2']:g} m²), {_n(c['door']['live'], 'door')}, "
        f"{_n(c['exit']['live'], 'exit')}."
    ]
    if r.get("height_to_next") is not None:
        rows.append(f"Floor-to-floor height to the next storey: {r['height_to_next']:g} m.")
    rows.append(
        f"Stairs reaching it: {_names(r['stairs'], r['stair_count'], False) if r['stair_count'] else 'none'}."
    )
    if r["lift_count"]:
        rows.append(f"Lifts reaching it: {_names(r['lifts'], r['lift_count'], False)}.")
    if r.get("largest"):
        rows.append(f"Largest room: {r['largest']['name']} ({r['largest']['area']:g} m²).")
    if r["cut_off_count"]:
        rows.append(
            f"{_n(r['cut_off_count'], 'room')} here {'is' if r['cut_off_count'] == 1 else 'are'} cut off from the "
            f"building's main group: {_names(r['cut_off'], r['cut_off_count'], False)}."
        )
    if c["space"]["removed"]:
        rows.append(f"{_n(c['space']['removed'], 'room')} removed in the viewer.")
    if r.get("furniture"):
        rows.append(f"{_n(r['furniture'], 'furniture item')} drawn on the plan.")
    return head + "\n" + _lines(rows)


_FOCUS = {"space": "rooms", "region": "rooms", "door": "doors", "exit": "exits", "stair": "stairs", "lift": "lifts",
          "area": "area", "height": "height"}


def _breakdown(r: dict) -> str:
    focus = _FOCUS.get(r.get("kind") or "")
    rows = []
    for s in r["rows"]:
        parts = {
            "rooms": _n(s["space"], "room") + (f" (+{s['space_removed']} removed)" if s["space_removed"] else ""),
            "area": f"{s['area']:g} m²" + (f" ({s['share']:g}%)" if s.get("share") is not None else ""),
            "doors": _n(s["door"], "door"),
            "exits": _n(s["exit"], "exit"),
            "stairs": _n(s["stair"], "stair"),
            "lifts": _n(s["lift"], "lift"),
            "height": f"{s['height_to_next']:g} m to next storey" if s.get("height_to_next") is not None else "top storey",
        }
        order = [focus] + [k for k in parts if k != focus] if focus else list(parts)
        elev = f" ({s['elevation']:g} m)" if s.get("elevation") is not None else ""
        rows.append(f"{s['name']}{elev}: " + ", ".join(parts[k] for k in order))
    return f"Per storey, lowest first (room area total {r['total_area']:g} m²):\n" + _lines(rows)


def _vertical_links(r: dict) -> str:
    if r["mode"] == "one":
        storeys = r["storeys"]
        note = " It is removed in the viewer." if r["removed"] else ""
        if len(storeys) <= 1:
            only = f" {storeys[0]} only" if storeys else " no storey in the data"
            return f"{r['name']} reaches{only}; the data links it to no other storey.{note}"
        rows = [f"{s}: {', '.join(rooms)}" for s, rooms in r["rooms_by_storey"].items()]
        head = f"{r['name']} serves {len(storeys)} storeys: {_join(storeys)}.{note}"
        return head + ("\nRooms it lands in:\n" + _lines(rows) if rows else "")
    noun = {"stair": "stair", "lift": "lift"}.get(r.get("kind") or "", "stair or lift")
    many = {"stair": "stairs", "lift": "lifts"}.get(r.get("kind") or "", "stairs and lifts")
    rows = [
        f"{i['name']}: {_join(i['storeys'])}" + (" [removed]" if i["removed"] else "")
        for i in r["items"]
    ]
    if r["mode"] == "pair":
        if not r["total"]:
            return f"No {noun} joins {r['storey']} and {r['other']} directly."
        one = r["total"] == 1
        count = _n(r["total"], noun) if r.get("kind") else f"{r['total']} {noun if one else many}"
        head = f"{count} join{'s' if one else ''} {r['storey']} and {r['other']}"
        if r["live"] < r["total"]:
            head += f" ({r['live']} live)"
        return head + ":\n" + _preview(rows, r["total"], r.get("full", False))
    if r["mode"] == "storey":
        if not r["total"]:
            return f"No {noun} reaches {r['storey']}."
        return f"{r['total']} {many} reach {r['storey']}:\n" + _preview(rows, r["total"], r.get("full", False))
    if not r["total"]:
        return f"There are no {many} in the graph."
    head = f"{r['total']} {many} and the storeys each one serves:\n" + _preview(rows, r["total"], r.get("full", False))
    if r.get("storeys_without"):
        head += f"\nNo stair or lift reaches {_join(r['storeys_without'])}."
    return head


_MEASURE_ALIAS = {"size": "area", "big": "area", "dimensions": "width", "wide": "width", "tall": "height",
                  "high": "elevation", "long": "length"}


def _measure(r: dict) -> str:
    v = r["values"]
    name = r["name"]
    if not v:
        return f"The data holds no measurements for {name}."
    asked = _MEASURE_ALIAS.get(r.get("asked") or "", r.get("asked"))
    kind = r["kind"]
    if kind == "storey" and asked == "height":
        if v.get("height") is None:
            return f"{name} is the top storey, so the data has no storey above it to measure up to."
        return f"The floor-to-floor height from {name} to the next storey is {v['height']:g} m."
    if asked == "area" and "area" in v:
        return f"{name} has a floor area of {v['area']:g} m²."
    if asked == "perimeter" and "perimeter" in v:
        return f"{name} has a perimeter of {v['perimeter']:g} m."
    if asked == "width" and "width" in v:
        if "depth" in v:
            return f"{name} measures about {v['width']:g} m by {v['depth']:g} m on plan (its bounding box)."
        return f"{name} is {v['width']:g} m wide."
    if asked == "height" and "height" in v:
        return f"{name} is {v['height']:g} m tall."
    if asked == "elevation" and "elevation" in v:
        return f"{name} is at elevation {v['elevation']:g} m."
    if asked == "rise" and "rise" in v:
        return f"{name} rises {v['rise']:g} m."
    labels = {
        "area": lambda x: f"area {x:g} m²",
        "perimeter": lambda x: f"perimeter {x:g} m",
        "width": lambda x: f"width {x:g} m",
        "depth": lambda x: f"depth {x:g} m",
        "height": lambda x: f"height {x:g} m" if kind != "storey" else f"{x:g} m to the next storey",
        "elevation": lambda x: f"elevation {x:g} m",
        "rooms": lambda x: _n(int(x), "room"),
        "rise": lambda x: f"rise {x:g} m",
        "length": lambda x: f"walking line {x:g} m",
        "operation": lambda x: f"opens as {x}",
    }
    where = f" on {r['storey']}" if r.get("storey") else ""
    shown = ", ".join(labels[k](x) for k, x in v.items() if k in labels)
    note = " Width and depth are the plan bounding box." if kind in ("space", "stair") and "depth" in v else ""
    missing = f"The data has no {asked} for {name}. " if asked and asked not in v and asked != "dimensions" else ""
    return f"{missing}{name}{where}: {shown}.{note}"


def _via(row: dict) -> str:
    vias = row.get("open_via") or row.get("via") or []
    return f"{row['name']} (through {_join(vias)})" if vias else row["name"]


def _locate(r: dict) -> str:
    if r["kind"] == "storey":
        elev = f", at elevation {r['elevation']:g} m" if r.get("elevation") is not None else ""
        return f"{r['name']} is storey {r['position']} of {r['storey_count']} from the bottom{elev}."
    noun = {"space": "room", "door": "door", "stair": "stair", "lift": "lift"}.get(r["kind"], r["kind"])
    where = f" on {r['storey']}" if r.get("storey") else " with no storey in the data"
    head = f"{r['name']} is a {noun}{where}"
    if r.get("elevation") is not None and r.get("storey"):
        head += f" (elevation {r['elevation']:g} m)"
    head += "."
    if r["removed"]:
        head += " It is removed in the viewer."
    if r.get("exit"):
        head += " It is an exit."
    if r.get("nested_parent"):
        head += " It contains other rooms."
    near = r.get("neighbours") or []
    if r.get("neighbour_mode") == "room" and near:
        names = ", ".join(_via(x) for x in near)
        more = r["neighbour_total"] - len(near)
        head += f" It connects directly to {names}" + (f" and {more} more" if more > 0 else "") + "."
    elif near:
        head += f" It joins {_join([x['name'] for x in near])}."
    return head


def _neighbors(r: dict) -> str:
    name = r["name"]
    full = r.get("full", False)
    if r["mode"] == "item":
        rooms = r["rooms"]
        if not rooms:
            return f"{name} is not linked to any room."
        if r.get("exit"):
            return f"{name} is an exit from {rooms[0]['name']}."
        names = [f"{x['name']}" + (f" ({x['storey']})" if x.get("storey") else "") + (" [removed]" if x["removed"] else "")
                 for x in rooms]
        if r.get("count_only"):
            return f"{name} joins {_n(r['total'], 'room')}."
        return f"{name} joins {_n(r['total'], 'room')}: {_names(names, r['total'], full)}."
    if r["removed"]:
        return f"{name} is removed in the viewer, so nothing connects to it right now."
    n = r["total"]
    tail = ""
    if r["closed"]:
        tail = (
            f" {_n(r['closed'], 'more room')} {'is' if r['closed'] == 1 else 'are'} next to it but cut off by removals: "
            f"{_names(r['closed_rooms'], r['closed'], full)}."
        )
    if n == 0:
        return f"{name} has no live room next to it through a door, stair, or opening.{tail}"
    if r.get("count_only"):
        return f"{name} connects directly to {_n(n, 'room')}.{tail}"
    rows = [_via(x) for x in r["rooms"]]
    return f"{name} connects directly to {_n(n, 'room')}:\n" + _preview(rows, n, full) + (f"\n{tail.strip()}" if tail else "")


def _time(seconds: int) -> str:
    return f"{seconds} s" if seconds < 90 else f"{seconds / 60:.1f} min"


def _distance(r: dict) -> str:
    if r.get("reason") == "no_route_endpoints":
        return "No route is selected. Pick an origin and destination, or name two places in the question."
    if not r.get("found"):
        return _not_found(r)
    straight = f" In a straight line it is {r['straight_m']:g} m." if r.get("straight_m") is not None else ""
    if r["removed"]:
        return f"{_join(r['removed'])} {'is' if len(r['removed']) == 1 else 'are'} removed, so there is no walking distance right now."
    if not r["reachable"]:
        return f"{r['a']} cannot reach {r['b']} through the live links.{straight}"
    levels = f" across {_join(r['storeys'])}" if len(r.get("storeys") or []) > 1 else ""
    guessed = r.get("guessed") or 0
    placed = (
        f" {_n(guessed, 'item')} on the way {'has' if guessed == 1 else 'have'} no plan position in the data, "
        "so the middle of its neighbours was used." if guessed else ""
    )
    return (
        f"Walking from {r['a']} to {r['b']} is about {r['metres']:g} m (about {_time(r['seconds'])} at 1.2 m/s), "
        f"through {_n(r['room_count'], 'room')}{levels}.{straight} "
        f"Measured through room centres and door points, so it is an estimate.{placed}"
    )


def _within(r: dict) -> str:
    noun = _noun(r["kind"], r["total"])
    unit = "m" if r["unit"] == "m" else ("step" if r["limit"] == 1 else "steps")
    limit = f"{r['limit']:g}" if isinstance(r["limit"], float) else str(r["limit"])
    if not r["total"]:
        return f"No {_noun(r['kind'])} within {limit} {unit} of {r['from']}."
    rows = [
        f"{m['name']}: " + (f"{m['value']:g} m" if r["unit"] == "m" else _n(int(m["value"]), "step"))
        for m in r["matches"]
    ]
    note = "\nA step is one door, stair, or opening between rooms." if r["unit"] == "steps" else ""
    return f"{r['total']} {noun} within {limit} {unit} of {r['from']}:\n" + _preview(rows, r["total"], r.get("full", False)) + note


def _step_free(r: dict) -> str:
    lifts = "The model has no lifts." if not r["lift_count"] else f"The model has {_n(r['lift_count'], 'lift')}."
    full = r.get("full", False)
    if r["mode"] == "pair":
        if r["metres"] is not None:
            used = f", using {_join(r['lifts_used'])}" if r["lifts_used"] else ""
            other = (
                f" With stairs allowed it is {r['normal_m']:g} m."
                if r.get("normal_m") is not None and r["normal_m"] < r["metres"]
                else ""
            )
            return f"Yes. {r['a']} reaches {r['b']} without stairs: about {r['metres']:g} m{used}.{other}"
        if r["normal_m"] is None:
            return f"No. {r['a']} cannot reach {r['b']} at all through the live links."
        return f"No. {r['a']} reaches {r['b']} only by stairs. {lifts}"
    if r["mode"] == "from":
        head = f"From {r['from']}, without stairs you reach {_join(r['storeys_step_free'])}."
        if r["need_stairs_count"]:
            head += (
                f" {_n(r['need_stairs_count'], 'room')} need stairs: "
                f"{_names(r['need_stairs'], r['need_stairs_count'], full)}."
            )
        if r["storeys_with_stairs"] != r["storeys_step_free"]:
            head += f" With stairs you also reach {_join([s for s in r['storeys_with_stairs'] if s not in r['storeys_step_free']])}."
        return head + f" {lifts}"
    where = f" on {r['storey']}" if r.get("storey") else ""
    if r["mode"] == "exits":
        if not r["need_stairs_count"] and not r["unreachable"]:
            return f"Yes. All {r['total']} live rooms{where} reach an exit without stairs."
        head = f"{r['step_free']} of {r['total']} live rooms{where} reach an exit without stairs."
        if r["need_stairs_count"]:
            head += (
                f" {_n(r['need_stairs_count'], 'room')} need stairs: "
                f"{_names(r['need_stairs'], r['need_stairs_count'], full)}."
            )
        if r["unreachable"]:
            head += f" {_n(r['unreachable'], 'room')} cannot reach an exit at all."
        return head + f" {lifts}"
    head = "There are no exits in this model, so this checks which rooms still reach each other without stairs."
    if r["pieces"] <= 1:
        return head + f" All {r['total']} live rooms{where} still do. {lifts}"
    groups = [f"{size} {'room' if size == 1 else 'rooms'} on {_join(st) or 'no storey'}"
              for size, st in zip(r["piece_sizes"], r["piece_storeys"])]
    return head + f" Without stairs the {r['total']} rooms{where} split into {r['pieces']} groups:\n" + _preview(
        groups, r["pieces"], full) + f"\n{lifts}"


def _critical_points(r: dict) -> str:
    noun = {"door": "door", "stair": "stair", "lift": "lift", "space": "room"}.get(r.get("kind") or "", "item")
    where = f" on {r['storey']}" if r.get("storey") else ""
    if not r["total"]:
        return f"No single {noun}{where} cuts any room off on its own: every room has another way round."
    top = r["items"][0]
    level = f", {top['storey']}" if top.get("storey") else ""
    kind = {"space": "room"}.get(top["kind"], top["kind"])
    head = (
        f"{_n(r['total'], noun)}{where} would each cut rooms off on {'its' if r['total'] == 1 else 'their'} own. "
        f"The most critical is {top['name']} ({kind}{level}): removing it cuts off "
        f"{_n(r['worst_cut_count'], 'room')}: {_names(r['worst_cut'], r['worst_cut_count'], False)}."
    )
    rest = [f"{i['name']} ({ {'space': 'room'}.get(i['kind'], i['kind']) }): {_n(int(i['value']), 'room')}" for i in r["items"][1:]]
    if rest:
        head += "\nNext:\n" + _lines(rest)
        if not r.get("full") and r["total"] > len(r["items"]):
            head += f"\n...and {r['total'] - len(r['items'])} more. Ask to list them all."
    return head


def _evacuation_load(r: dict) -> str:
    target = _noun(r["target"], 1)
    if not r["target_count"]:
        return f"There are no live {_noun(r['target'])} in this model, so there is nothing to walk to."
    if not r["busiest"]:
        return f"No live room reaches any {target}."
    best = r["busiest"][0]
    if r["focus"] == r["target"]:
        head = (
            f"If every live room walks to its nearest {target}, {best['name']} serves the most: "
            f"{_n(best['rooms'], 'room')}, {best['area']:g} m² of floor."
        )
    else:
        focus = _noun(r["focus"], 1)
        head = (
            f"If every live room walks to its nearest {target}, the busiest {focus} on the way is {best['name']}: "
            f"{_n(best['rooms'], 'room')} pass through it ({best['area']:g} m² of floor)."
        )
    rest = [f"{x['name']}: {_n(x['rooms'], 'room')}, {x['area']:g} m²" for x in r["busiest"][1:]]
    if rest:
        head += "\nNext:\n" + _lines(rest)
    if r["unreached"]:
        head += f"\n{_n(r['unreached'], 'room')} cannot reach any {target}."
    return head + "\nEach room takes its shortest walk; floor area stands in for how many people it holds."


def _alternative_route(r: dict) -> str:
    if r.get("reason") == "no_route_endpoints":
        return _NO_ENDPOINTS
    if not r.get("found"):
        return _not_found(r)
    if not r["reachable"]:
        return f"There is no route from {r['origin']} to {r['destination']} right now."
    via = f" via {_join(r['first_via'])}" if r["first_via"] else ""
    first = f"the shortest route ({r['first_hops']} hops, about {_m(r['first_m'])}{via})"
    if r["second_hops"] is not None:
        alt_via = f" via {_join(r['second_via'])}" if r["second_via"] else ""
        head = (
            f"Yes. Besides {first}, another route avoids those doors and stairs: "
            f"{r['second_hops']} hops, about {_m(r['second_m'])}{alt_via}."
        )
    else:
        head = f"No. Every route from {r['origin']} to {r['destination']} shares a door or stair with {first}."
    if r["unavoidable_count"]:
        head += f" Every route must pass through {_names(r['unavoidable'], r['unavoidable_count'], False)}."
    else:
        head += " No single item is unavoidable."
    return head


def _room_types(r: dict) -> str:
    where = f" on {r['storey']}" if r.get("storey") else ""
    rows = [f"{t['name']}: {t['count']}" for t in r["types"]]
    return (
        f"{r['total']} rooms{where} fall into {_n(r['type_count'], 'name group')}, going by room names:\n"
        + _preview(rows, r["type_count"], r.get("full", False))
    )


def _data_quality(r: dict) -> str:
    issues = r["issues"]
    if r.get("check") and not issues:
        return "None found: " + "; ".join(r["clean"]) + "."
    if not issues:
        return f"No gaps found. All {len(r['clean'])} checks passed."
    rows = [
        f"{i['count']} {i['check']}" + (f" (e.g. {', '.join(map(str, i['examples']))})" if i["examples"] and not r.get("full") else "")
        for i in issues
    ]
    if r.get("full"):
        rows = [f"{i['count']} {i['check']}: {', '.join(map(str, i['examples']))}" for i in issues]
    return (
        f"{_n(len(issues), 'kind')} of gap in the data:\n" + _lines(rows)
        + f"\n{len(r['clean'])} other checks passed."
    )


def _graph_diff(r: dict) -> str:
    g = r["graphs"]
    added = ", ".join(f"{v} {k}" for k, v in r["added"].items()) or "nothing"
    rows = [
        f"{label.upper() if label == 'ifc' else 'Geometry'} graph: {g[label]['nodes']} nodes, {g[label]['edges']} links, "
        f"rooms in {_n(g[label]['room_groups'], 'group')}, {_n(g[label]['rooms_without_links'], 'room')} with no link"
        for label in ("ifc", "geometry")
    ]
    return f"The geometry graph adds {r['added_total']} links to the IFC graph: {added}.\n" + _lines(rows)


def _model_info(r: dict) -> str:
    rows = []
    for key, label in (("file", "File"), ("size", "Size"), ("uploaded", "Uploaded"), ("format", "Format"),
                       ("schema", "IFC schema"), ("project", "Project"), ("building", "Building"), ("site", "Site"),
                       ("length_unit", "Length unit")):
        if r.get(key) not in (None, ""):
            rows.append(f"{label}: {r[key]}")
    if r.get("software"):
        rows.append("Authoring software: " + "; ".join(r["software"]))
    return "About this model:\n" + _lines(rows)


def _ifc_classes(r: dict) -> str:
    rows = [f"{c['name']}: {c['count']}" for c in r["classes"]]
    return (
        f"The IFC file ({r['schema']}) holds {r['total']} elements in {r['class_count']} classes. Most common:\n"
        + _preview(rows, len(rows), True)
        + ("" if r.get("full") or r["class_count"] <= len(rows) else f"\n...and {r['class_count'] - len(rows)} more classes.")
    )


def _ifc_types(r: dict) -> str:
    if not r["in_schema"]:
        return f"This file's schema ({r['schema']}) has no {r['ifc_type']} class."
    if not r["total"]:
        return f"There are no {_plural(r['label'])} in the IFC file."
    rows = [f"{t['name']}: {t['count']}" for t in r["types"]]
    return (
        f"{r['total']} {_plural(r['label'])} in {_n(r['type_count'], 'type')}:\n"
        + _preview(rows, r["type_count"], r.get("full", False))
    )


def _ifc_materials(r: dict) -> str:
    if r["mode"] == "one":
        if not r["materials"]:
            return f"{r['name']} ({r['ifc_type']}) has no material assigned in the IFC file."
        return f"{r['name']} ({r['ifc_type']}) is made of {_join(r['materials'])}."
    of = f" to {_plural(r['label'])}" if r.get("ifc_type") else ""
    if not r["materials"]:
        return f"No materials are assigned{of} in the IFC file."
    rows = [f"{m['name']}: {_n(m['count'], 'element')}" for m in r["materials"]]
    return f"{_n(r['material_count'], 'material')} {'is' if r['material_count'] == 1 else 'are'} assigned{of}. Most used:\n" + _lines(rows)


def _ifc_filter(r: dict) -> str:
    where = f" on {r['storey']}" if r.get("storey") else ""
    label = _plural(r["label"])
    if not r["in_schema"]:
        return f"This file's schema has no {r['ifc_type']} class."
    if not r["among"]:
        return f"There are no {label}{where} in the IFC file."
    if not r["with_prop"]:
        return f"None of the {r['among']} {label}{where} carry a {r['prop']} property, so the file cannot say which are {r['flag']}."
    n = r["total"]
    head = f"{n} of {r['among']} {label}{where} {'is' if n == 1 else 'are'} {r['flag']}"
    if r["with_prop"] < r["among"]:
        head += f" ({r['with_prop']} carry the {r['prop']} property)"
    if r.get("count_only") or not n:
        return head + "."
    return head + ":\n" + _preview(r["matches"], n, r.get("full", False))


def _help(r: dict) -> str:
    rows = [f"{t['title']}: " + "; ".join(t["examples"]) for t in r["topics"]]
    return "You can ask about this building, for example:\n" + _lines(rows)


RENDERERS = {
    "building_summary": _building_summary,
    "storey_summary": _storey_summary,
    "breakdown": _breakdown,
    "vertical_links": _vertical_links,
    "measure": _measure,
    "locate": _locate,
    "neighbors": _neighbors,
    "distance": _distance,
    "within": _within,
    "step_free": _step_free,
    "critical_points": _critical_points,
    "evacuation_load": _evacuation_load,
    "alternative_route": _alternative_route,
    "room_types": _room_types,
    "data_quality": _data_quality,
    "graph_diff": _graph_diff,
    "model_info": _model_info,
    "ifc_classes": _ifc_classes,
    "ifc_types": _ifc_types,
    "ifc_materials": _ifc_materials,
    "ifc_filter": _ifc_filter,
    "help": _help,
    "rank": _rank,
    "select": _select,
    "ifc_count": _ifc_count,
    "aggregate": _aggregate,
    "compare": _compare,
    "connectivity": _connectivity,
    "what_if_removed": _what_if_removed,
    "nearest": _nearest,
    "list_storeys": _list_storeys,
    "find_spaces": _find_spaces,
    "find_by_name": _find_by_name,
    "records": _find_by_name,
    "connections": _find_by_name,
    "element": _element,
    "route_explain": _route_explain,
    "heal_explain": _heal_explain,
    "removed_status": _removed_status,
    "graph_summary": _graph_summary,
    "ifc_props": _ifc_props,
    "ifc_search": _ifc_search,
}


def render(tool: str | None, result: dict | None) -> str:
    if not tool or result is None or tool not in RENDERERS:
        return NO_ANSWER
    if tool in ("route_explain", "distance", "alternative_route"):
        return RENDERERS[tool](result)
    if not result.get("found"):
        return _not_found(result)
    return RENDERERS[tool](result)
