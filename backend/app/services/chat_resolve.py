"""Match one question to the names in this model and choose the lookup.

The local 3B model was calling list_storeys or graph_summary for almost every
sentence. A room code, a door name, and a storey have to be read out of the
whole sentence together. One word does not select a tool.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.services.chat_tools import ChatContext


@dataclass
class ToolCall:
    name: str | None
    arguments: dict = field(default_factory=dict)

_GENERIC = frozenset(
    {
        "door", "doors", "stair", "stairs", "lift", "lifts", "elevator", "elevators",
        "room", "rooms", "space", "spaces", "region", "regions", "level", "levels",
        "floor", "floors", "storey", "storeys", "story", "stories", "graph", "link",
        "links", "edge", "edges", "node", "nodes", "heal", "heals", "exit", "exits",
        "path", "route", "connection", "connections", "removed", "live", "ifc",
        "what", "which", "where", "when", "how", "why", "many", "list", "show",
        "find", "tell", "about", "there", "from", "into", "with", "that", "this",
        "have", "has", "been", "are", "was", "were", "the", "and", "for", "not",
        "ground", "basement", "roof", "first", "second", "third",
    }
)

_ASKING = re.compile(r"\b(which|what|where|list|show|find|how many|tell|any|is there|are there)\b")
_COUNT_Q = re.compile(r"\b(how many|how much|any|is there|are there)\b")
_LIST_Q = re.compile(r"\b(which|what|list|show)\b")
_COLOUR = re.compile(r"\b(green|red|blue|yellow|orange|purple|pink|colou?r|circles?|shapes?)\b")
_HEAL = re.compile(r"\b(why|heals?|healed|linked|links?|connect(?:ed|s|ion)?)\b")
_PROP = re.compile(r"\b(propert(?:y|ies)|psets?|materials?|fire|width|height|thickness|ifc)\b")
_FROM_TO = re.compile(r"\bfrom\s+(?:the\s+)?(.+?)\s+to\s+(?:the\s+)?(.+?)\s*$")
_ROUTE_WORD = re.compile(r"\b(path|route)\b")
_STOREY_LIST = re.compile(r"\b(how many|list|what|which|name|there)\b")
_STOREY_WORD = re.compile(r"\b(storeys?|levels?|floors?|stories|geschoss(?:e)?)\b")
_GRAPH_COUNT = re.compile(r"\bhow many\b")
_GRAPH_WORD = re.compile(r"\b(graph|building)\b")
_CODE = re.compile(r"\d+(?:\.\d+)+")
_ORDINAL = {"first": "1", "second": "2", "third": "3", "fourth": "4", "fifth": "5"}

_FULL = re.compile(
    r"\b(list|full list|all of them|every one of them|each of them|in full|show (?:me )?(?:all|every|them all)|rank all|list all|from (?:biggest|smallest|largest|tiniest))\b"
)
_SUPERLATIVES = (
    (r"\b(most|best|highest|greatest) (?:connected|connections?|links?|linked|neighbou?rs?)\b|\bbusiest\b", "connections", "max"),
    (r"\b(least|fewest|lowest|worst) (?:connected|connections?|links?|linked|neighbou?rs?)\b", "connections", "min"),
    (r"\bwidest\b", "width", "max"),
    (r"\b(narrowest|thinnest)\b", "width", "min"),
    (r"\btallest\b", "height", "max"),
    (r"\bshortest\b", "height", "min"),
    (r"\b(largest|biggest)\b", "area", "max"),
    (r"\b(smallest|tiniest)\b", "area", "min"),
    (r"\bhighest\b", "elevation", "max"),
    (r"\blowest\b", "elevation", "min"),
)
_COMPARATIVES = (
    (r"\bmore (?:connected|connections?|links?)\b", "connections"),
    (r"\bfewer (?:connections?|links?)\b|\bless connected\b", "connections"),
    (r"\b(wider|narrower)\b", "width"),
    (r"\b(taller|shorter)\b", "height"),
    (r"\b(bigger|larger|smaller)\b", "area"),
)
_METRIC_WORDS = (
    (r"\b(connections?|links?|neighbou?rs?|degree)\b", "connections"),
    (r"\b(area|size|floor space|square met(?:er|re)s?|m2)\b", "area"),
    (r"\b(width|wide)\b", "width"),
    (r"\b(height|tall)\b", "height"),
    (r"\b(elevation)\b", "elevation"),
)
_MAX_WORD = re.compile(r"\b(max(?:imum)?|most|greatest|highest|top)\b")
_MIN_WORD = re.compile(r"\b(min(?:imum)?|least|lowest|fewest)\b")
_TOTAL = re.compile(r"\b(total|sum|combined|overall|altogether)\b")
_AVERAGE = re.compile(r"\b(average|mean|typical)\b")
_COMPARE = re.compile(r"\b(compare|comparison|versus|vs)\b")
_WHAT_IF = re.compile(r"\b(if|without|suppose|were|when)\b")
_REMOVE = re.compile(r"\b(remov\w*|clos\w*|block\w*|delet\w*|lock\w*|shut|without)\b")
_SPLIT = re.compile(r"\b(split|cut off|cuts off|disconnect\w*|isolat\w*|strand\w*|still connected|break)\b")
_NEAREST = re.compile(r"\b(nearest|closest)\b")
_REACH_PAIR = re.compile(r"\b(connected|reach|reachable|access(?:ible)?)\b")
_WHY = re.compile(r"\b(why|heal\w*|inferred)\b")
_ANY_ALL = re.compile(r"\b(all|every|each|any|which|what|how many)\b")
_TOP_N = re.compile(r"\btop\s+(\d+)\b|\b(\d+)\s+(?:most\s+|least\s+)?(?:widest|narrowest|tallest|shortest|largest|biggest|smallest|highest|lowest|connected)\b")
_DEFAULT_METRIC = {"space": "area", "door": "width", "exit": "width", "stair": "connections",
                   "lift": "connections", "storey": "elevation"}
_DEFAULT_KIND = {"area": "space", "width": "door", "height": "door", "connections": "space",
                 "elevation": "storey"}


def _target_word(low: str, section: str | None) -> str | None:
    hits = re.findall(r"\b(stairs?|exits?|lifts?|elevators?)\b", low)
    if hits:
        return _TARGET[hits[-1]]
    return _KIND.get(section or "")


def _relation(low: str, named, section, storey_arg: dict, full: dict) -> ToolCall | None:
    """Graph inferences that start from named items: removal, nearest, reach."""
    named = sorted(named, key=lambda h: low.find(_norm(h[2])) % (len(low) + 1))
    spaces = [h for h in named if h[1] == "space"]
    if named and _WHAT_IF.search(low) and _REMOVE.search(low):
        pick = next((h for h in named if h[1] in ("door", "stair", "lift")), named[0])
        return ToolCall("what_if_removed", {"ref": pick[0], "kind": "space", **storey_arg, **full})
    if named and _NEAREST.search(low):
        target = _target_word(low, section)
        if target:
            start = next((h for h in named if h[1] != target), named[0])
            return ToolCall("nearest", {"ref": start[0], "target": target, **full})
    target_hit = _REACH_TARGET.search(low)
    if target_hit and len(spaces) < 2:
        target = _TARGET[target_hit.group(2)]
        if len(named) == 1 and named[0][1] != target:
            return ToolCall("nearest", {"ref": named[0][0], "target": target, **full})
        return ToolCall("connectivity", {"kind": "space", "target": target, **storey_arg, **full})
    if len(named) >= 2 and _REACH_PAIR.search(low) and not _WHY.search(low):
        return ToolCall("connectivity", {"ref": named[0][0], "other": named[1][0]})
    if len(spaces) >= 2 and re.search(r"\bbetween\b", low):
        return ToolCall("heal_explain", {"ref": spaces[0][2], "other": spaces[1][2]})
    return None


def _metric_word(low: str) -> str | None:
    for pattern, metric in _METRIC_WORDS:
        if re.search(pattern, low):
            return metric
    return None


def _fit(kind: str | None, metric: str) -> tuple[str, str]:
    kind = kind or _DEFAULT_KIND[metric]
    if kind in ("door", "exit") and metric == "area":
        metric = "width"
    if kind in ("door", "exit") and metric == "elevation":
        metric = "height"
    return kind, metric


def _measure(low: str, named, section, storeys, storey_arg: dict, full: dict) -> ToolCall | None:
    """Set-level operations: compare, rank, total/average, connectivity."""
    kind = _KIND.get(section or "")
    if kind is None and not storeys and _STOREY_WORD.search(low):
        kind = "storey"

    if len(named) >= 2:
        comparative = next((m for p, m in _COMPARATIVES if re.search(p, low)), None)
        if comparative or _COMPARE.search(low):
            return ToolCall("compare", {"refs": [h[0] for h in named], "metric": comparative or _metric_word(low)})

    superlative = next(((m, d) for p, m, d in _SUPERLATIVES if re.search(p, low)), None)
    if superlative is None:
        metric = _metric_word(low)
        if metric and (_MAX_WORD.search(low) or _MIN_WORD.search(low)) and not _TOTAL.search(low):
            superlative = (metric, "min" if _MIN_WORD.search(low) else "max")
    if superlative:
        kind_, metric = _fit(kind, superlative[0])
        top = _TOP_N.search(low)
        args = {"kind": kind_, "metric": metric, "direction": superlative[1], **storey_arg, **full}
        place = _place(low)
        if place:
            args["place"] = place
        elif top:
            args["top"] = int(top.group(1) or top.group(2))
        if len(named) == 1:
            args["ref"] = named[0][0]
        elif kind_ == "storey" and storey_arg:
            args["ref"] = args.pop("storey")
        return ToolCall("rank", args)

    op = "total" if _TOTAL.search(low) else "average" if _AVERAGE.search(low) else None
    if op and re.search(r"\b(how many|number of|count of)\b", low):
        op = None
    if op:
        metric = _metric_word(low) or _DEFAULT_METRIC.get(kind or "")
        if metric:
            kind_, metric = _fit(kind, metric)
            return ToolCall("aggregate", {"op": op, "kind": kind_, "metric": metric, **storey_arg})

    if _GROUP.search(low) and (not named or _ANY_ALL.search(low)) and not _WHY.search(low):
        return ToolCall("connectivity", {"kind": kind if kind in ("space", "door", "stair", "lift") else "space",
                                         **storey_arg, **full})
    return None
_REACH_TARGET = re.compile(
    r"\b(reach|access|get to|lead to|leads to|path to|way to|route to)\b.*?\b(stairs?|exits?|lifts?|elevators?)\b"
)
_GROUP = re.compile(
    r"\b(connected|disconnected|reachable|unreachable|isolated|cut off|cut-off|islands?|one piece|orphan\w*|stranded|dead ends?)\b"
)
_KIND = {"region": "space", "door": "door", "stair": "stair", "lift": "lift", "exit": "exit"}
_TARGET = {"stair": "stair", "stairs": "stair", "exit": "exit", "exits": "exit", "lift": "lift", "lifts": "lift",
           "elevator": "lift", "elevators": "lift"}


_KIND_WORD = (
    (r"rooms?|spaces?|regions?", "space"),
    (r"doors?", "door"),
    (r"exits?", "exit"),
    (r"staircases?|stairways?|stairs?", "stair"),
    (r"lifts?|elevators?", "lift"),
    (r"storeys?|levels?|floors?|stories", "storey"),
    (r"windows?", "window"),
    (r"furniture|furnishings?", "furniture"),
)
_IFC_CLASS = {"window": ("IfcWindow", "window"), "furniture": ("IfcFurnishingElement", "furnishing")}
_SUBJECT = re.compile(
    r"\b(?:how many|how much|which|what|is there|are there|any)\s+(?:of\s+the\s+|a\s+|an\s+|any\s+)?([a-z]+)"
)


def _word_kind(word: str) -> str | None:
    for pattern, kind in _KIND_WORD:
        if re.fullmatch(pattern, word):
            return kind
    return None


def _other_kind(low: str, subject: str | None) -> str | None:
    for pattern, kind in _KIND_WORD:
        if kind == subject or kind in ("window", "furniture", "storey"):
            continue
        if re.search(rf"\b(?:{pattern})\b", low):
            return kind
    return None


def _comparison(low: str) -> tuple[str, float] | None:
    if re.search(r"\bmultiple\b|\bmore than one\b", low):
        return "gt", 1.0
    match = re.search(r"\b(?:more than|greater than|over|above)\s+(\d+(?:\.\d+)?)", low)
    if match:
        return "gt", float(match.group(1))
    match = re.search(r"\b(?:at least|no fewer than)\s+(\d+(?:\.\d+)?)", low)
    if match:
        return "gte", float(match.group(1))
    match = re.search(r"\b(?:fewer than|less than|under|below)\s+(\d+(?:\.\d+)?)", low)
    if match:
        return "lt", float(match.group(1))
    match = re.search(r"\bexactly\s+(\d+(?:\.\d+)?)", low)
    if match:
        return "eq", float(match.group(1))
    if re.search(r"\b(have|has|with|contain)\b", low):
        return "gt", 0.0
    return None


def _qualify(low: str, named, storey_arg: dict, full: dict, count_only: bool) -> ToolCall | None:
    """Thresholds, storey rankings, IFC class counts, and questions the file cannot measure."""
    if re.search(r"\b(space heals?|door heals?|ifc doors?)\b", low):
        return None
    if _COLOUR.search(low) and not named:
        return ToolCall(None)
    subject_match = _SUBJECT.search(low)
    subject = _word_kind(subject_match.group(1)) if subject_match else None
    if subject in _IFC_CLASS and _COUNT_Q.search(low):
        ifc_type, label = _IFC_CLASS[subject]
        exists = bool(re.search(r"\b(is there|are there|any)\b", low) and not re.search(r"\b(how many|how much)\b", low))
        rooms = [h[0] for h in named if h[1] == "space"]
        where = {"space": rooms[0]} if len(rooms) == 1 else storey_arg
        return ToolCall("ifc_count", {"ifc_type": ifc_type, "label": label, "exists": exists, **where})
    other = _other_kind(low, subject)
    most = bool(re.search(r"\b(most|fewest|least)\b", low))
    comp = _comparison(low)
    only = {"count_only": True} if count_only else {}
    if subject == "storey" and other and most:
        direction = "min" if re.search(r"\b(fewest|least)\b", low) else "max"
        return ToolCall("rank", {
            "kind": "storey", "metric": "count", "member": other, "direction": direction, **storey_arg, **full,
        })
    if subject == "storey" and other and comp and not most:
        return ToolCall("select", {
            "kind": "storey", "metric": "count", "member": other,
            "op": comp[0], "value": comp[1], **storey_arg, **full, **only,
        })
    if (
        subject in ("space", "door")
        and other in ("door", "stair")
        and most
        and not re.search(r"\b(multiple|more than|fewer than|at least|exactly)\b", low)
    ):
        return ToolCall("rank", {
            "kind": subject,
            "metric": "doors" if other == "door" else "stairs",
            "direction": "min" if re.search(r"\b(fewest|least)\b", low) else "max",
            **storey_arg,
            **full,
        })
    if most and comp == ("gt", 0.0):
        return None
    if subject == "space" and other in ("door", "stair") and comp:
        return ToolCall("select", {
            "kind": "space",
            "metric": "doors" if other == "door" else "stairs",
            "op": comp[0],
            "value": comp[1],
            **storey_arg,
            **full,
            **only,
        })
    if subject == "space" and comp and re.search(r"\b(connections?|links?)\b", low) and other is None:
        return ToolCall("select", {
            "kind": "space", "metric": "connections", "op": comp[0], "value": comp[1],
            **storey_arg, **full, **only,
        })
    return None


def resolve(ctx: ChatContext, message: str) -> ToolCall:
    low = _norm(message).rstrip("?").strip()
    if not low:
        return ToolCall(None)

    storeys = _storeys(ctx, low)
    named = _named(ctx, low)
    section = _section(low)
    pins = bool(ctx.snapshot.origin_node_id and ctx.snapshot.destination_node_id)
    full = {"full": True} if _FULL.search(low) else {}
    only = {"count_only": True} if re.search(r"\b(how many|number of|count of|any|is there|are there)\b", low) and not _LIST_Q.search(low) else {}
    storey_arg = {"storey": storeys[0].name} if len(storeys) == 1 else {}

    early = _relation(low, named, section, storey_arg, full)
    if early:
        return early

    ends = _FROM_TO.search(low)
    if ends:
        return ToolCall("route_explain", {"origin": ends.group(1).strip(), "destination": ends.group(2).strip()})
    if _ROUTE_WORD.search(low) and (pins or (not named and section is None)):
        if _COUNT_Q.search(low) and _STOREY_WORD.search(low):
            return ToolCall("route_explain", {"summary": "storeys"})
        return ToolCall("route_explain", {})

    qualified = _qualify(low, named, storey_arg, full, bool(only))
    if qualified is not None:
        return qualified

    spaces = [h for h in named if h[1] == "space"]
    if len(spaces) == 1 and section == "door" and re.search(r"\bconnect\w*\b", low):
        return ToolCall("element", {"ref": spaces[0][0], "doors_only": True, "count_only": bool(only)})

    measured = _measure(low, named, section, storeys, storey_arg, full)
    if measured:
        return measured

    if named and _HEAL.search(low) and not re.search(r"\bremoved\b", low):
        verticals = [h for h in named if h[1] in ("door", "stair", "lift")]
        spaces = [h for h in named if h[1] == "space"]
        if verticals:
            return ToolCall("heal_explain", {"ref": verticals[0][2]})
        if len(spaces) >= 2:
            return ToolCall("heal_explain", {"ref": spaces[0][2], "other": spaces[1][2]})

    if len(named) == 1 and _PROP.search(low):
        return ToolCall("ifc_props", {"ref": named[0][0]})

    prop_of = re.search(r"\b(?:ifc|propert(?:y|ies)|psets?)\b.*\bof\s+([a-z0-9_:-]+)\b", low)
    if prop_of and not named:
        return ToolCall("ifc_props", {"ref": prop_of.group(1)})

    if named and not (section and storeys):
        if len(named) == 1:
            return ToolCall("element", {"ref": named[0][0]})
        return ToolCall("records", {"refs": [h[0] for h in named]})

    if not storeys and not named and not section and _GRAPH_COUNT.search(low) and _GRAPH_WORD.search(low):
        return ToolCall("graph_summary", {})
    if not storeys and not named and _GRAPH_COUNT.search(low) and _GRAPH_WORD.search(low):
        return ToolCall("graph_summary", {})

    if section and (storeys or _ASKING.search(low)):
        storey = storeys[0].name if len(storeys) == 1 else None
        if section in ("door_heal", "space_heal", "ifc_door", "exit"):
            args = {"section": section, **full, **only}
            if section == "exit" and re.search(r"\bnot\b", low):
                args["complement"] = True
            if storey:
                args["storey"] = storey
            return ToolCall("connections", args)
        if section == "region":
            args = {**full, **only}
            if storey:
                args["storey"] = storey
            return ToolCall("find_spaces", args)
        return ToolCall("find_by_name", {"kind": section, **full, **only, **({"storey": storey} if storey else {})})

    if len(storeys) == 1 and _ASKING.search(low):
        return ToolCall("find_spaces", {"storey": storeys[0].name, **full, **only})

    if (
        not named
        and not storeys
        and section is None
        and _STOREY_WORD.search(low)
        and _STOREY_LIST.search(low)
    ):
        return ToolCall("list_storeys", {})

    if re.search(r"\b(removed|excluded)\b", low):
        return ToolCall("removed_status", {})

    token = _ifc_token(low, storeys)
    if token:
        return ToolCall("ifc_search", {"query": token})
    return ToolCall(None)


def _norm(text: str) -> str:
    text = text.strip().lower()
    for src, dst in (("ü", "u"), ("ö", "o"), ("ä", "a"), ("ß", "ss")):
        text = text.replace(src, dst)
    return text


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", _norm(text))


def _pieces(text: str) -> set[str]:
    parts = re.findall(r"[a-z0-9]+", text)
    found = set(parts)
    for raw in re.findall(r"[a-z0-9]+(?:[.\-][a-z0-9]+)*", text):
        found.add(_compact(raw))
    found.update(a + b for a, b in zip(parts, parts[1:]))
    return {p for p in found if p}


def _phrase(text: str, phrase: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", text) is not None


def _storeys(ctx: ChatContext, low: str):
    text = _norm(low)
    hits = [s for s in ctx.entities.storeys if s.name and _phrase(text, _norm(s.name))]
    if hits:
        return hits
    pieces = _pieces(text)
    partial = []
    for storey in ctx.entities.storeys:
        compact = _compact(storey.name or "")
        if len(compact) >= 2 and compact in pieces:
            partial.append(storey)
    if partial:
        return partial
    return _alias_storeys(ctx, text)


def _alias_storeys(ctx: ChatContext, text: str):
    storeys = [s for s in ctx.entities.storeys if s.name]
    if not storeys:
        return []
    by_name = {_compact(s.name): s for s in storeys}

    def named(*keys: str):
        rows = [by_name[key] for key in keys if key in by_name]
        return rows[:1]

    if re.search(r"\b(basement|cellar|keller|underground)\b", text):
        return named("kg", "keller", "basement", "cellar", "ug") or [_lowest(storeys)]
    if re.search(r"\b(ground|erdgeschoss|groundfloor)\b", text) or re.search(r"\beg\b", text):
        return named("eg", "ground", "erdgeschoss", "gf", "level0", "level1") or [_closest_to_zero(storeys)]
    if re.search(r"\b(roof|dach|attic)\b", text):
        return named("dach", "roof", "attic") or [_highest(storeys)]

    number = _floor_number(text)
    if number is None:
        return []
    keys = (f"{number}og", f"og{number}", f"level{number}", f"l{number}", f"storey{number}", number)
    return named(*keys)


def _floor_number(text: str) -> str | None:
    match = re.search(r"\b(\d+)(?:st|nd|rd|th)?\s+(?:floor|storey|story|geschoss|og)\b", text)
    if match:
        return match.group(1)
    match = re.search(r"\b(first|second|third|fourth|fifth)\s+(?:floor|storey|story|geschoss)\b", text)
    if match:
        return _ORDINAL[match.group(1)]
    match = re.search(r"\b(?:level|floor|storey|story)\s+(\d+)\b", text)
    if match:
        return match.group(1)
    return None


def _lowest(storeys):
    return min(storeys, key=lambda s: s.elevation if s.elevation is not None else 0)


def _highest(storeys):
    return max(storeys, key=lambda s: s.elevation if s.elevation is not None else 0)


def _closest_to_zero(storeys):
    return min(storeys, key=lambda s: abs(s.elevation if s.elevation is not None else 0))


def _named(ctx: ChatContext, low: str) -> list[tuple[str, str, str]]:
    text = _norm(low)
    rows = [
        (nid, kind, name)
        for nid, kind, name, _storey in ctx._catalog()
        if kind != "storey" and name and _norm(name) not in _GENERIC
    ]
    rows.sort(key=lambda row: len(row[2]), reverse=True)
    found: list[tuple[str, str, str]] = []
    used: list[str] = []
    for nid, kind, name in rows:
        phrase = _norm(name).strip()
        if not _phrase(text, phrase):
            continue
        if any(phrase in earlier for earlier in used):
            continue
        used.append(phrase)
        found.append((nid, kind, name))
    if found:
        return found
    return _code_named(text, rows) or _compact_named(text, rows)


def _code_named(text: str, rows: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    hits: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for code in _CODE.findall(text):
        matched = [row for row in rows if _phrase(_norm(row[2]), code)]
        if len(matched) != 1:
            continue
        row = matched[0]
        if row[0] not in seen:
            seen.add(row[0])
            hits.append(row)
    return hits


def _compact_named(text: str, rows: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    wanted = {
        piece
        for piece in _pieces(text)
        if piece not in _GENERIC and (any(ch.isdigit() for ch in piece) or len(piece) >= 5)
    }
    hits: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for piece in sorted(wanted, key=len, reverse=True):
        if len(piece) < 4:
            continue
        matched = [row for row in rows if _compact(row[2]) == piece]
        if len(matched) != 1:
            continue
        row = matched[0]
        if row[0] not in seen:
            seen.add(row[0])
            hits.append(row)
    return hits


_PLACE_WORD = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5}
_PLACE = re.compile(r"\b(\d+)(?:st|nd|rd|th)\b|\b(first|second|third|fourth|fifth)\b")


def _place(low: str) -> int | None:
    """The asked rank, as in '2nd biggest' or 'fifth smallest'. A bare floor name is not a rank."""
    if not re.search(r"\b(largest|biggest|smallest|tiniest|widest|narrowest|tallest|shortest|highest|lowest)\b", low):
        return None
    match = _PLACE.search(low)
    if not match:
        return None
    if match.group(1):
        return int(match.group(1))
    return _PLACE_WORD[match.group(2)]


def _section(low: str) -> str | None:
    if re.search(r"\bdoor heals?\b|\bhealed doors?\b", low):
        return "door_heal"
    if re.search(r"\bspace heals?\b", low):
        return "space_heal"
    if re.search(r"\bifc doors?\b", low):
        return "ifc_door"
    if re.search(r"\bexits?\b", low):
        return "exit"
    if re.search(r"\b(lifts?|elevators?)\b", low):
        return "lift"
    if re.search(r"\bstairs?\b|\bstaircases?\b|\bstairways?\b|\btreppen?\b", low):
        return "stair"
    if re.search(r"\bdoors?\b|\bturen?\b|\btueren?\b", low):
        return "door"
    if re.search(r"\b(rooms?|spaces?|regions?|raume?)\b", low):
        return "region"
    return None


def _ifc_token(low: str, storeys) -> str | None:
    storey_text = " ".join(_norm(s.name or "") for s in storeys)
    tokens = re.findall(r"[a-z0-9][a-z0-9_-]{2,}", low)
    for token in sorted(tokens, key=len, reverse=True):
        if token in _GENERIC or token in storey_text:
            continue
        if any(ch.isdigit() for ch in token):
            return token
    return None
