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
        f"{s['name'] or s['id']}: elevation {s['elevation_m'] if s['elevation_m'] is not None else 'unknown'} m, {s['space_count']} spaces"
        for s in r["storeys"]
    ]
    return f"{len(rows)} storeys:\n" + _lines(rows)


def _find_spaces(r: dict) -> str:
    where = f" on {r['storey']}" if r.get("storey") else ""
    if r.get("count_only"):
        return _there_are(r["total"], "room", where)
    rows = [f"{s['name']} ({s['node_id']}){' [removed]' if s['removed'] else ''}" for s in r["spaces"]]
    return f"{r['total']} spaces{where}:\n" + _preview(rows, r["total"], r.get("full", False))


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


def _select(r: dict) -> str:
    where = f" on {r['storey']}" if r.get("storey") else ""
    unit = _noun(r["member"], 1) if r.get("metric") == "count" else {
        "doors": "door", "stairs": "stair", "connections": "connection",
        "width": "m wide", "area": "m²", "height": "m tall",
    }.get(r["metric"], r["metric"])
    if r["metric"] in ("width", "area", "height"):
        shown = f"{r['value']:g}"
        words = {"gt": "more than", "gte": "at least", "lt": "under", "lte": "at most", "eq": "exactly"}
        phrase = f"{words.get(r['op'], r['op'])} {shown} {unit}"
    else:
        phrase = _cmp_phrase(r["op"], r["value"], unit)
    noun = _noun(r["kind"], r["compared"])
    total = r["total"]
    if total == 0:
        head = f"None of the {r['compared']} {noun}{where} have {phrase}."
    elif total == 1:
        head = f"1 of {r['compared']} {_noun(r['kind'], r['compared'])}{where} has {phrase}."
    else:
        head = f"{total} of {r['compared']} {noun}{where} have {phrase}."
    if r.get("count_only") or total == 0:
        return head
    rows = [f"{m['name']}: {_select_value(r, m, unit)}" for m in r["matches"]]
    return head + "\n" + _preview(rows, total, r.get("full", False))


def _select_value(r: dict, match: dict, unit: str) -> str:
    if r["metric"] in ("area", "width", "height", "connections"):
        return _value(r["metric"], match["value"])
    n = int(match["value"])
    return f"{n} {unit if n == 1 else unit + 's'}"


def _route_explain(r: dict) -> str:
    if r.get("reason") == "no_route_endpoints":
        return "No route is selected. Pick an origin and destination, or name them in the question."
    if r.get("summary") == "storeys" and r.get("found"):
        names = r.get("storeys_on_path") or []
        if not names:
            return "The route does not pass through a named level."
        word = "level" if len(names) == 1 else "levels"
        return f"The route passes through {len(names)} {word}: {', '.join(names)}."
    if not r.get("hop_list") and not r.get("found"):
        tail = f" {r['message']}" if r.get("message") else f" ({r.get('reason')})"
        return f"No path from {r.get('origin')} to {r.get('destination')}.{tail}"
    head = (
        f"Shortest path on the {r['variant']} graph from {r['origin']} to {r['destination']}: "
        f"{r['hops']} hops. Rule: {r['cost_rule']}. "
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
_UNIT = {"area": " m²", "width": " m", "height": " m", "elevation": " m", "connections": ""}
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
    return f"{v:g}{_UNIT.get(metric, '')}"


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
        word = _SUPER.get((r["metric"], r["direction"]), f"{r['direction']} {r['metric']}")
        winners = r["winners"]
        shown = _value(r["metric"], winners[0]["value"]) if winners else ""
        noun = _noun(r["kind"], len(winners))
        if len(winners) == 1:
            head = f"The {_nth(r['place'])} {word} {noun} is {winners[0]['name']}: {shown}."
        else:
            names = ", ".join(w["name"] for w in winners[:-1]) + " and " + winners[-1]["name"]
            head = f"The {_nth(r['place'])} {word} {noun} are {names}, each {shown}."
        if r.get("ranking"):
            head += "\nFull ranking:\n" + _lines(
                [f"{i}. {w['name']}: {_value(r['metric'], w['value'])}" for i, w in enumerate(r["ranking"], 1)]
            )
        return head
    if r.get("ranking") and r.get("full") and not r.get("place"):
        sense = "biggest to smallest" if r["direction"] == "max" else "smallest to biggest"
        if r["metric"] != "area":
            sense = f"{_SUPER.get((r['metric'], r['direction']), r['metric'])} first"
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
    word = _SUPER.get((r["metric"], r["direction"]), f"{r['direction']} {r['metric']}")
    winners = r["winners"]
    if r["top"] == 1 and len(winners) == 1:
        w = winners[0]
        head = (
            f"The {word} {_noun(r['kind'], 1)}{where} is {w['name']}: {_value(r['metric'], w['value'])}. "
            f"Compared {r['compared']} {_noun(r['kind'], r['compared'])}{_set_note(r)}."
        )
    else:
        tie = f" ({len(winners)} tied)" if r["top"] == 1 else ""
        rows = [f"{w['name']}: {_value(r['metric'], w['value'])}" for w in winners]
        head = (
            f"The {word} {_noun(r['kind'])}{where}{tie}, out of {r['compared']}{_set_note(r)}:\n"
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
            _value(m, v) if m == "connections" else f"{m} {_value(m, v)}" for m, v in item["values"].items()
        )
        rows.append(f"{item['name']}: {vals}")
    more = {"area": "larger", "width": "wider", "height": "taller", "elevation": "higher",
            "connections": "more connected"}
    verdicts = []
    for metric, names in r["leaders"].items():
        word = more.get(metric, f"higher on {metric}") if len(r["items"]) == 2 else _SUPER.get((metric, "max"), metric)
        if len(names) == len(r["items"]):
            verdicts.append(f"they are equal on {metric}")
        else:
            verdicts.append(f"{' and '.join(names)} {'is' if len(names) == 1 else 'are'} {word}")
    head = (verdicts[0][0].upper() + "; ".join(verdicts)[1:] + ".") if verdicts else "No shared value to compare."
    return head + "\n" + _lines(rows)


def _connectivity(r: dict) -> str:
    links = "doors and stairs"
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
    note = " It is already removed in the viewer." if r["already_removed"] else ""
    if not r["newly_cut_count"]:
        return (
            f"Removing {r['removed']} does not cut off any {noun}{where}. "
            f"Groups before: {r['pieces_before']}, after: {r['pieces_after']}.{note}"
        )
    return (
        f"Removing {r['removed']} cuts off {r['newly_cut_count']} {_noun(r['kind'], r['newly_cut_count'])}{where} "
        f"from the rooms they were joined to: {_names(r['newly_cut'], r['newly_cut_count'], r.get('full', False))}. "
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


RENDERERS = {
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
    if tool == "route_explain":
        return _route_explain(result)
    if not result.get("found"):
        return _not_found(result)
    return RENDERERS[tool](result)
