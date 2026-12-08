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
    (r"\b(farthest|furthest|most remote|most distant)\b", "exit_m", "max"),
    (r"\b(closest|nearest) to (?:an? |the )?(?:nearest )?(?:exits?|stairs?|staircases?|lifts?|elevators?)\b", "exit_m", "min"),
    (r"\b(longest|largest|biggest) perimeter\b", "perimeter", "max"),
    (r"\b(shortest|smallest) perimeter\b", "perimeter", "min"),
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
    (r"\bperimeter\b", "perimeter"),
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
                 "elevation": "storey", "perimeter": "space"}
_WALK_METRIC = {"exit": "exit_m", "stair": "stair_m", "lift": "lift_m"}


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
        items = [h for h in named if h[1] in ("door", "stair", "lift")] or named[:1]
        args = {"ref": items[0][0], "kind": "space", **storey_arg, **full}
        if len(items) > 1:
            args["refs"] = [h[0] for h in items[1:]]
        target = re.search(r"\b(?:reach|get to|access)\b.*\b(stairs?|exits?|lifts?|elevators?)\b", low)
        if target:
            args["target"] = _TARGET[target.group(1)]
        return ToolCall("what_if_removed", args)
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
        if superlative[0] == "exit_m":
            kind_, metric = "space", _WALK_METRIC.get(_target_word(low, None) or "exit", "exit_m")
        else:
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
    r"\b(connected|disconnected|reachable|unreachable|isolated|cut off|cut-off|islands?|one piece|orphan\w*|stranded|dead ends?"
    r"|no (?:connections?|links?))\b"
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
)
_IFC_WORDS = (
    (r"curtain ?walls?", "IfcCurtainWall", "curtain wall"),
    (r"walls?", "IfcWall", "wall"),
    (r"windows?", "IfcWindow", "window"),
    (r"doors?", "IfcDoor", "door"),
    (r"columns?|pillars?", "IfcColumn", "column"),
    (r"beams?|girders?", "IfcBeam", "beam"),
    (r"slabs?|floor slabs?", "IfcSlab", "slab"),
    (r"roofs", "IfcRoof", "roof"),
    (r"railings?|handrails?|balustrades?|guardrails?", "IfcRailing", "railing"),
    (r"ramps?", "IfcRamp", "ramp"),
    (r"staircases?|stairs?", "IfcStair", "stair"),
    (r"furniture|furnishings?", "IfcFurnishingElement", "furnishing"),
    (r"coverings?|ceilings?", "IfcCovering", "covering"),
    (r"plates?|panels?", "IfcPlate", "plate"),
    (r"members?|studs?|mullions?", "IfcMember", "member"),
    (r"footings?|foundations?", "IfcFooting", "footing"),
    (r"piles?", "IfcPile", "pile"),
    (r"openings?|voids?", "IfcOpeningElement", "opening"),
    (r"light fixtures?|lights?|lamps?|luminaires?", "IfcLightFixture", "light fixture"),
    (r"pipes?|pipe segments?", "IfcPipeSegment", "pipe segment"),
    (r"ducts?|duct segments?", "IfcDuctSegment", "duct segment"),
    (r"proxies|proxy elements?", "IfcBuildingElementProxy", "proxy element"),
    (r"chimneys?", "IfcChimney", "chimney"),
    (r"shading devices?|sunshades?", "IfcShadingDevice", "shading device"),
)
"""Words for IFC classes. Doors and stairs also live in the graph, so counts of those use the graph."""
_GRAPH_CLASSES = frozenset({"IfcDoor", "IfcStair"})
_LIVE_ROOM = re.compile(r"\blive\b|\bremaining\b|\bstill (?:on|there)\b|\bnot removed\b")
_SUBJECT = re.compile(
    r"\b(?:how many|how much|which|what|is there|are there|any|list|show(?: me)?|find|count)\s+"
    r"(?:of\s+the\s+|a\s+|an\s+|any\s+|the\s+|all\s+(?:of\s+)?(?:the\s+)?)?([a-z]+)(?:\s+([a-z]+))?"
)


def _word_kind(word: str) -> str | None:
    for pattern, kind in _KIND_WORD:
        if re.fullmatch(pattern, word):
            return kind
    return None


def _ifc_word(*words: str | None) -> tuple[str, str] | None:
    """IFC class for one or two words, as in 'curtain walls' or 'columns'."""
    tries = [" ".join(w for w in words if w)] + [w for w in words[:1] if w]
    for text in tries:
        for pattern, cls, label in _IFC_WORDS:
            if re.fullmatch(pattern, text):
                return cls, label
    return None


def _ifc_class_in(low: str) -> tuple[str, str] | None:
    for pattern, cls, label in _IFC_WORDS:
        if re.search(rf"\b(?:{pattern})\b", low):
            return cls, label
    return None


def _other_kind(low: str, subject: str | None) -> str | None:
    for pattern, kind in _KIND_WORD:
        if kind == subject or kind == "storey":
            continue
        if re.search(rf"\b(?:{pattern})\b", low):
            return kind
    return None


_MEASURED = re.compile(
    r"\b(larger|bigger|greater|more|over|above|at least|smaller|less|under|below|at most|narrower|wider|"
    r"taller|shorter|higher|lower|longer)\s+(?:than\s+)?(\d+(?:\.\d+)?)\s*"
    r"(m2|m²|sq ?m|sqm|square met(?:er|re)s?|cm|mm|met(?:er|re)s?|m)?(?![a-z0-9])"
)
_UP = {"larger", "bigger", "greater", "more", "over", "above", "wider", "taller", "higher", "longer"}


def _measured_comparison(low: str) -> tuple[str, float, str] | None:
    """A threshold on a measured column: 'over 20 m2', 'narrower than 90 cm', 'more than 30 m from an exit'."""
    match = _MEASURED.search(low)
    if not match:
        return None
    word, value, unit = match.group(1), float(match.group(2)), (match.group(3) or "").replace(" ", "")
    walk = re.search(
        r"\b(?:from|to|away from)\s+(?:an?\s+|the\s+)?(?:nearest\s+)?(exits?|stairs?|staircases?|lifts?|elevators?)\b",
        low[match.end():],
    )
    said = _metric_word(low)
    if walk:
        metric = _WALK_METRIC[_TARGET.get(walk.group(1), "stair")]
    elif unit in ("m2", "m²", "sqm", "sqm") or unit.startswith("square") or word in ("larger", "bigger", "smaller") or said == "area":
        metric = "area"
    elif word in ("narrower", "wider") or said == "width" or re.search(r"\bwide\b", low):
        metric = "width"
    elif word in ("taller", "shorter") or said == "height" or re.search(r"\b(tall|high)\b", low):
        metric = "height"
    elif said == "perimeter":
        metric = "perimeter"
    else:
        return None
    scale = {"cm": 0.01, "mm": 0.001}.get(unit, 1.0)
    op = "gte" if word == "at least" else "lte" if word == "at most" else "gt" if word in _UP else "lt"
    return op, round(value * scale, 4), metric


def _comparison(low: str) -> tuple[str, float] | None:
    if re.search(
        r"\b(?:no|zero|0|without(?: any)?|lacking)\s+(?:\w+\s+)?(?:doors?|stairs?|staircases?|connections?|links?|exits?|lifts?)\b",
        low,
    ):
        return "eq", 0.0
    if re.search(r"\b(?:only|just)\s+(?:one|1|a single)\b|\bexactly one\b|\ba single\b", low):
        return "eq", 1.0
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
    ifc = _ifc_word(subject_match.group(1), subject_match.group(2)) if subject_match and subject is None else None
    if ifc and ifc[0] not in _GRAPH_CLASSES and _COUNT_Q.search(low):
        ifc_type, label = ifc
        exists = bool(re.search(r"\b(is there|are there|any)\b", low) and not re.search(r"\b(how many|how much)\b", low))
        rooms = [h[0] for h in named if h[1] == "space"]
        where = {"space": rooms[0]} if len(rooms) == 1 else storey_arg
        return ToolCall("ifc_count", {"ifc_type": ifc_type, "label": label, "exists": exists, **where})
    other = _other_kind(low, subject)
    most = bool(re.search(r"\b(most|fewest|least)\b", low))
    comp = _comparison(low)
    only = {"count_only": True} if count_only else {}
    measured = _measured_comparison(low)
    who = subject or _other_kind(low, None)
    if measured and who in ("space", "door", "exit", None) and not named:
        op, value, metric = measured
        if metric in ("width", "height"):
            kind = "exit" if who == "exit" else "door"
        else:
            kind = "space"
        return ToolCall("select", {"kind": kind, "metric": metric, "op": op, "value": value, **storey_arg, **full, **only})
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


_HELP = re.compile(
    r"^(?:help|what can (?:you|i) (?:do|ask|answer)|what (?:questions|kinds? of questions|sorts? of questions) can i ask|"
    r"how do i use (?:this|you|the chat)|what do you know|what are you able to do|what can you tell me)\b"
)
_MODEL_INFO = re.compile(
    r"\b(?:file ?name|file size|size of (?:the|this) file|uploaded|upload date|ifc (?:schema|version)|schema|authoring|"
    r"software|application|exported (?:from|by|with)|(?:created|made|modell?ed) (?:with|in|using)|project name|site name|"
    r"building name|what is (?:this|the) (?:building|project|model|file|site) called|"
    r"name of (?:the|this) (?:building|project|model|file|site)|length units?|what units|which units|units? of measure)\b"
)
_GRAPH_DIFF = re.compile(
    r"\b(?:ifc graph|geometry graph|both graphs|two graphs|the graphs)\b.*\b(?:differ\w*|vs|versus|compar\w*|chang\w*)\b"
    r"|\b(?:differ\w*|compar\w*)\b.*\b(?:ifc|geometry) graphs?\b"
    r"|\bwhat (?:did|does) (?:the )?(?:heal\w*|geometry graph) add\b|\bhow many links did (?:the )?heal\w* add\b"
)
_QUALITY = re.compile(
    r"\b(?:data quality|model quality|quality|problems?|issues?|errors?|incomplete|unnamed|"
    r"(?:no|without (?:a )?|missing) names?|missing (?:geometry|outlines?|footprints?|elevations?|data)|broken|warnings?|"
    r"sanity|validat\w*|check the (?:model|data|file)|anything wrong|what'?s wrong|gaps? in the data)\b"
)
_QUALITY_FOCUS = (
    (r"\bnames?\b|\bunnamed\b", "name"),
    (r"\b(?:outlines?|footprints?|geometry)\b", "outline"),
    (r"\belevations?\b", "elevation"),
    (r"\bwalking line|walk(?:ing)? paths?\b", "walking"),
    (r"\bnested\b", "nested"),
)
_IFC_CLASSES = re.compile(
    r"\b(?:what|which) (?:kinds? of |types? of |sorts? of )?(?:elements|objects|ifc classes|ifc types|classes|entities|"
    r"products|components)\b|\bwhat(?:'s| is) in (?:the|this) (?:file|model|ifc)\b|\bifc (?:classes|class counts|element counts)\b"
    r"|\b(?:counts?|breakdown) of (?:all )?(?:the )?(?:elements|objects|ifc classes)\b"
)
_TYPES_WORD = re.compile(r"\b(?:types?|kinds?|styles?|sorts?|families|variet(?:y|ies))\b")
_MATERIAL = re.compile(r"\bmaterials?\b|\bmade (?:of|from|out of)\b|\b(?:constructed|built) (?:of|from)\b")
_IFC_FLAGS = (
    (r"\bnon[- ]?load[- ]?bearing\b|\bnon[- ]?structural\b", "LoadBearing", False, "not load-bearing"),
    (r"\bload[- ]?bearing\b|\bstructural\b", "LoadBearing", True, "load-bearing"),
    (r"\b(?:external|exterior)\b", "IsExternal", True, "external"),
    (r"\b(?:internal|interior)\b", "IsExternal", False, "internal"),
    (r"\bfire[- ]?(?:rated|ratings?|resistan\w*|proof|doors?|walls?)\b", "FireRating", None, "fire-rated"),
    (r"\bacoustic\w*\b|\bsound[- ]?(?:rated|ratings?)\b", "AcousticRating", None, "acoustically rated"),
    (r"\bu[- ]?values?\b|\bthermal transmittance\b", "ThermalTransmittance", None, "given a U-value"),
)
_STEP_FREE = re.compile(
    r"\b(?:step[- ]?free|wheelchair|barrier[- ]?free|disabled|mobility|"
    r"without (?:using |taking |climbing )?(?:the |any )?stairs?|avoid(?:ing)? (?:the |all )?stairs?|"
    r"(?:route|path|way) with no stairs|"
    r"not using (?:the )?stairs?|lifts? only|only (?:by|using|the) (?:lifts?|elevators?)|by (?:lift|elevator) only)\b"
)
_CRITICAL = re.compile(
    r"\b(?:critical|bottlenecks?|choke ?points?|pinch ?points?|single points? of failure|weak (?:points?|spots?|links?)|"
    r"articulation|most important|essential|vital)\b|\b(?:would|could|will) cut off (?:the )?most\b|\bcuts? off the most\b"
    r"|\bif (?:closed|removed|blocked),? (?:would )?(?:cut|isolate|strand|disconnect)"
)
_EVAC = re.compile(
    r"\b(?:evacuat\w*|traffic|crowd\w*|congest\w*|footfall|people flow|most used|heaviest use|"
    r"busiest (?:exits?|doors?|stairs?|staircases?|lifts?))\b"
)
_ESCAPE = re.compile(r"\b(?:escape|get out|way out|evacuat\w*)\b")
_ALT = re.compile(
    r"\b(?:alternative|alternate|another|other|second|different|backup|spare|fallback|shorter|quicker|faster|better)"
    r"\s+(?:route|path|way)s?\b"
    r"|\b(?:unavoidable|must pass through|have to (?:go|pass) through|only way)\b"
)
_VERT_SUBJECT = re.compile(r"\b(?:which|what|list|how many|any|are there)\s+(?:the\s+)?(stairs?|staircases?|stairways?|lifts?|elevators?)\b")
_VERT_VERB = re.compile(
    r"\b(?:serve|serves|serving|reach|reaches|go(?:es)? (?:to|up|down|between)|lead(?:s)? (?:to|up)|connect\w*|join\w*|"
    r"between|run(?:s)? (?:to|between)|span\w*|stop(?:s)? (?:at|on))\b"
)
_FLOORS_Q = re.compile(r"\b(?:which|what|how many)\s+(?:floors|levels|storeys|stories)\b")
_SERVE_VERB = re.compile(r"\b(?:serve|serves|served|reach|reaches|go|goes|stop|stops|span|spans|run|runs|access\w*)\b")
_EACH_STOREY = re.compile(
    r"\b(?:per|each|every|by|for each|for every|on each|on every|across)\s+(?:the\s+)?(?:levels?|floors?|storeys?|stories)\b"
    r"|\b(?:levels?|floors?|storeys?) by (?:levels?|floors?|storeys?)\b|\bbreak ?down\b"
)
_SUMMARY = re.compile(
    r"\b(?:summar\w*|overview|describe|description|tell me about|key facts|stats|statistics|at a glance|rundown)\b"
)
_WHATS_ON = re.compile(r"^what(?:'s| is| are)? (?:there )?(?:on|in)\b")
_BUILDING_HEIGHT = re.compile(
    r"\b(?:how (?:tall|high) is (?:the|this) (?:building|model)|(?:building|total|overall) height|"
    r"height of (?:the|this) building)\b"
)
_ROOM_TYPES = re.compile(
    r"\b(?:types?|kinds?|sorts?|categor\w*|uses|functions) of (?:rooms?|spaces?)\b|\broom (?:types?|kinds?|categor\w*|names)\b"
    r"|\bwhat (?:are )?(?:the )?rooms? (?:used for|called)\b"
)
_ROOM_CATEGORY_WORDS = (
    (r"toilets?|wcs?|restrooms?|lavator(?:y|ies)|washrooms?|bathrooms?|loos?", "toilet"),
    (r"kitchens?|pantr(?:y|ies)|kitchenettes?", "kitchen"),
    (r"offices", "office"),
    (r"bedrooms?", "bedroom"),
    (r"living rooms?|lounges?", "living room"),
    (r"corridors?|hallways?|passages?", "corridor"),
    (r"lobb(?:y|ies)|foyers?|vestibules?|receptions?", "lobby"),
    (r"storerooms?|store rooms?|storage(?: rooms?)?|closets?", "storage"),
    (r"plant rooms?|mechanical rooms?|electrical rooms?|risers?|shafts?", "plant room"),
    (r"meeting rooms?|conference rooms?|board ?rooms?", "meeting room"),
    (r"classrooms?|lecture (?:rooms?|halls?)|labs?|laborator(?:y|ies)", "classroom"),
    (r"parking|car ?parks?|garages?", "parking"),
    (r"refuse (?:rooms?|chutes?)|bin (?:rooms?|stores?)|rubbish rooms?|waste rooms?", "refuse room"),
    (r"balcon(?:y|ies)|terraces?|patios?", "balcony"),
)
_DEAD_END = re.compile(r"\bdead[- ]ends?\b|\bonly one way (?:in|out)\b|\bone way in\b")
_WITHIN = re.compile(r"\bwithin\s+(\d+(?:\.\d+)?)\s*(m|metres?|meters?|steps?|doors?|rooms?|hops?|moves?)\b")
_NEIGHBOUR = re.compile(
    r"\b(?:next to|adjacent|adjoin\w*|neighbou?r\w*|beside|border\w*|surrounding|share a wall with)\b"
)
_REACH_FROM = re.compile(r"\b(?:reach|get to|access|go to)\b.*\bfrom\b|\breachable from\b")
_STOREY_COUNT = re.compile(
    r"^how many (?:storeys|stories|floors|levels)(?: are there| does (?:the|this) (?:building|model) have"
    r"| (?:are )?(?:in|does) (?:the|this) (?:building|model)(?: have)?| (?:has|have) (?:the|this) (?:building|model))?$"
)
_ORDER_END = re.compile(
    r"(?:the )?(?:(?:biggest|largest|smallest|tiniest|highest|lowest|widest|narrowest|tallest|shortest|longest|"
    r"most|least|fewest|top|bottom|first|last)\b|[a-z]$)"
)
_SHARE = re.compile(r"\b(?:percent\w*|share|proportion|fraction)\b")
_ROOMS_JOINED = re.compile(
    r"\b(?:which|what|how many|list)\s+(?:other\s+)?(?:rooms?|spaces?)\b.*\b(?:connect\w*|link\w*|join\w*|attached|"
    r"lead\w*|open\w*|adjoin\w*)\b"
)
_WHERE = re.compile(
    r"^where(?:'s| is| are| can i find| do i find)\b|\b(?:which|what) (?:level|floor|storey|story) (?:is|are|does)\b"
    r"|\bon (?:which|what) (?:level|floor|storey)\b"
)
_IS_REMOVED = re.compile(
    r"^(?:is|are|was|has)\b.*\b(?:removed|excluded|blocked|closed|deleted|live|still (?:open|live|there|on|in)|open|"
    r"active|available|usable)\b"
)
_REMOVED_WORD = re.compile(r"\b(?:removed|excluded|blocked|closed|deleted)\b")
_DIST = re.compile(
    r"\b(?:how far|distance|how many met(?:er|re)s|walking (?:distance|time)|how long (?:a|is the) walk|"
    r"how long would it take|how long does it take)\b"
)
_GROUP_ONE = re.compile(r"\b(?:connected|disconnected|cut off|cut-off|isolated|stranded|reachable|unreachable|orphan\w*|islands?)\b")
_MEASURE_Q = re.compile(
    r"\b(?:area|size|how big|how large|how small|square met\w*|m2|perimeter|dimensions?|how wide|width|how tall|height|"
    r"how high|elevation|rise|how deep|depth)\b"
)
_MEASURE_WORDS = (
    (r"\bperimeter\b", "perimeter"),
    (r"\b(?:area|size|how big|how large|how small|square met\w*|m2)\b", "area"),
    (r"\bdimensions?\b|\bhow deep\b|\bdepth\b", "dimensions"),
    (r"\b(?:how wide|width)\b", "width"),
    (r"\belevation\b", "elevation"),
    (r"\bhow high\b", "high"),
    (r"\b(?:how tall|height)\b", "height"),
    (r"\brise\b", "rise"),
)


def _superlative_said(low: str) -> bool:
    return any(re.search(p, low) for p, _m, _d in _SUPERLATIVES) or bool(
        re.search(r"\b(?:largest|biggest|smallest|widest|narrowest|tallest|most|least|fewest)\b", low)
    )


def _category(low: str) -> str | None:
    for pattern, key in _ROOM_CATEGORY_WORDS:
        if re.search(rf"\b(?:{pattern})\b", low):
            return key
    return None


def _ifc_flag(low: str):
    for pattern, prop, value, label in _IFC_FLAGS:
        if re.search(pattern, low):
            return prop, value, label
    return None


def _route_extras(text: str) -> tuple[str, str | None, str | None]:
    via = avoid = None
    match = re.search(r"\s+(?:avoiding|avoid|without going through|not through|bypassing|but not (?:through|via)|except)\s+(?:the\s+)?(.+)$", text)
    if match:
        avoid, text = match.group(1).strip(), text[: match.start()]
    match = re.search(r"\s+(?:via|through|passing through|by way of)\s+(?:the\s+)?(.+)$", text)
    if match:
        via, text = match.group(1).strip(), text[: match.start()]
    return text.strip(), via, avoid


def _route_summary_word(low: str) -> str | None:
    if _STOREY_WORD.search(low) and re.search(r"\b(how many|which|what|list)\b", low):
        return "storeys"
    if re.search(r"\bdoors?\b", low):
        return "doors"
    if re.search(r"\b(?:rooms?|spaces?)\b", low):
        return "rooms"
    if re.search(r"\b(?:stairs?|staircases?|lifts?|elevators?)\b", low):
        return "stairs"
    if re.search(r"\b(?:how long|length|how far|met(?:er|re)s)\b", low):
        return "length"
    return None


def _explore(ctx, low, named, storeys, section, storey_arg, full, only, pins) -> ToolCall | None:
    """Questions with a clear phrase for one operation: summaries, distances, access, weak points, IFC breakdowns."""
    named = sorted(named, key=lambda h: low.find(_norm(h[2])) % (len(low) + 1))
    one = named[0][0] if len(named) == 1 else None
    kind = _KIND.get(section or "")
    counting = {"count_only": True} if re.search(r"\bhow many\b|\bnumber of\b", low) else {}

    if _HELP.search(low):
        return ToolCall("help", {})
    if not named and _MODEL_INFO.search(low):
        return ToolCall("model_info", {})
    if _GRAPH_DIFF.search(low):
        return ToolCall("graph_diff", {})
    if not named and _QUALITY.search(low):
        check = next((key for pattern, key in _QUALITY_FOCUS if re.search(pattern, low)), None)
        return ToolCall("data_quality", {**({"check": check} if check else {}), **full})

    ifc = _ifc_class_in(low)
    if not named and _IFC_CLASSES.search(low):
        return ToolCall("ifc_classes", {**full})
    if _MATERIAL.search(low):
        if one:
            return ToolCall("ifc_materials", {"ref": one})
        return ToolCall("ifc_materials", {**({"ifc_type": ifc[0], "label": ifc[1]} if ifc else {}), **full})
    flag = _ifc_flag(low)
    if flag and ifc and not named:
        prop, value, label = flag
        return ToolCall("ifc_filter", {
            "ifc_type": ifc[0], "label": ifc[1], "prop": prop, "value": value, "flag": label,
            **storey_arg, **only, **full,
        })
    if ifc and not named and _TYPES_WORD.search(low) and re.search(r"\b(what|which|list|how many|show|any)\b", low):
        return ToolCall("ifc_types", {"ifc_type": ifc[0], "label": ifc[1], **full})

    if _STEP_FREE.search(low) and not (_FROM_TO.search(low) and any(h[1] == "stair" for h in named)):
        places = [h for h in named if h[1] != "stair"]
        if len(places) >= 2:
            return ToolCall("step_free", {"ref": places[0][0], "other": places[1][0]})
        if places:
            return ToolCall("step_free", {"ref": places[0][0], **full})
        return ToolCall("step_free", {**storey_arg, **full})

    if named and _ESCAPE.search(low) and not _NEAREST.search(low):
        return ToolCall("nearest", {"ref": named[0][0], "target": "exit", **full})
    if _CRITICAL.search(low):
        if named:
            return ToolCall("what_if_removed", {"ref": named[0][0], "kind": "space", **full})
        pick = {"kind": kind} if kind in ("door", "stair", "lift", "space") else {}
        return ToolCall("critical_points", {**pick, **storey_arg, **full})
    if _EVAC.search(low) and not named:
        target = "stair" if re.search(r"\bto (?:the |a )?(?:nearest )?stairs?\b", low) else "exit"
        focus = {"kind": kind} if kind in ("door", "stair", "lift", "exit") else {}
        return ToolCall("evacuation_load", {"target": target, **focus, **full})
    if _ALT.search(low):
        ends = _FROM_TO.search(low)
        if ends:
            return ToolCall("alternative_route", {"origin": ends.group(1).strip(), "destination": ends.group(2).strip()})
        if len(named) >= 2:
            return ToolCall("alternative_route", {"origin": named[0][0], "destination": named[1][0]})
        return ToolCall("alternative_route", {})

    verticals = [h for h in named if h[1] in ("stair", "lift")]
    if (
        len(named) == 1 and verticals and not _WHY.search(low)
        and (_FLOORS_Q.search(low) or _SERVE_VERB.search(low))
        and not (_WHAT_IF.search(low) and _REMOVE.search(low))
    ):
        return ToolCall("vertical_links", {"ref": one})
    asked = _VERT_SUBJECT.search(low)
    if not named and asked and _VERT_VERB.search(low):
        args = {"kind": "lift" if re.match(r"lift|elevator", asked.group(1)) else "stair", **full}
        if len(storeys) >= 2:
            args.update(storey=storeys[0].name, other=storeys[1].name)
        elif len(storeys) == 1:
            args["storey"] = storeys[0].name
        return ToolCall("vertical_links", args)
    if not named and _FLOORS_Q.search(low) and _SERVE_VERB.search(low):
        lift = re.search(r"\b(lifts?|elevators?)\b", low)
        stair = re.search(r"\b(stairs?|staircases?|stairways?)\b", low)
        if lift or stair:
            return ToolCall("vertical_links", {"kind": "lift" if lift and not stair else "stair", **full})

    if not named and _STOREY_COUNT.search(low):
        return ToolCall("list_storeys", {})
    if not named and (_EACH_STOREY.search(low) or (_SHARE.search(low) and (storeys or _STOREY_WORD.search(low)))):
        focus = kind or ("area" if _metric_word(low) == "area" else "height" if re.search(r"\bheights?\b", low) else None)
        return ToolCall("breakdown", {"kind": focus} if focus else {})
    if not named and _BUILDING_HEIGHT.search(low):
        return ToolCall("building_summary", {"focus": "height"})
    if not named and _SUMMARY.search(low) and not _ROUTE_WORD.search(low):
        if len(storeys) == 1:
            return ToolCall("storey_summary", {"storey": storeys[0].name})
        if not storeys and section is None:
            return ToolCall("building_summary", {})
    if not named and len(storeys) == 1 and section is None and _WHATS_ON.search(low):
        return ToolCall("storey_summary", {"storey": storeys[0].name})

    if not named and _ROOM_TYPES.search(low):
        return ToolCall("room_types", {**storey_arg, **full})
    category = _category(low) if not named and not _superlative_said(low) else None
    if category and (_ASKING.search(low) or only):
        return ToolCall("find_spaces", {"category": category, **storey_arg, **full, **only})
    if not named and _DEAD_END.search(low):
        return ToolCall("select", {"kind": "space", "metric": "connections", "op": "eq", "value": 1,
                                   **storey_arg, **full, **only})

    within = _WITHIN.search(low)
    if within and named:
        unit = within.group(2)
        args = {"ref": named[0][0], **full}
        if unit.startswith("m"):
            args["metres"] = float(within.group(1))
            if kind in ("door", "stair", "lift", "exit"):
                args["kind"] = kind
        else:
            args["steps"] = int(float(within.group(1)))
        return ToolCall("within", args)
    if one and not _superlative_said(low) and (_NEIGHBOUR.search(low) or _ROOMS_JOINED.search(low)):
        return ToolCall("neighbors", {"ref": one, **full, **counting})
    if one and named[0][1] == "space" and _REACH_FROM.search(low) and not _REACH_TARGET.search(low):
        listing = {"list_group": True} if re.search(r"\b(?:which|what|list|show|how many)\b", low) else {}
        return ToolCall("connectivity", {"ref": one, **listing, **full})
    if one and _WHERE.search(low) and not _NEAREST.search(low):
        return ToolCall("locate", {"ref": one})
    if not named and len(storeys) == 1 and section is None and re.search(r"^where(?:'s| is)\b", low):
        return ToolCall("locate", {"ref": storeys[0].name})
    if one and _IS_REMOVED.search(low) and not _WHAT_IF.search(low):
        return ToolCall("removed_status", {"ref": one, **({} if _REMOVED_WORD.search(low) else {"asked": "live"})})
    if (
        one and named[0][1] == "space" and section in (None, "region")
        and _GROUP_ONE.search(low) and not _REACH_TARGET.search(low)
    ):
        return ToolCall("connectivity", {"ref": one})
    if not named and _REMOVED_WORD.search(low) and not _LIVE_ROOM.search(low) and not _WHAT_IF.search(low):
        if kind or storeys:
            return ToolCall("removed_status", {**({"kind": kind} if kind else {}), **storey_arg, **only, **full})
    if _LIVE_ROOM.search(low) and section in ("door", "stair", "lift"):
        return ToolCall("find_by_name", {"kind": section, "live_only": True, **storey_arg, **full, **only})
    if _DIST.search(low) and not _NEAREST.search(low):
        if len(named) >= 2:
            return ToolCall("distance", {"ref": named[0][0], "other": named[1][0]})
        if pins and not named:
            return ToolCall("distance", {})
    return None


def _late_measure(low, named, storeys, section) -> ToolCall | None:
    """The size of one named room, door, stair, or storey."""
    if not _MEASURE_Q.search(low) or _superlative_said(low) or _TOTAL.search(low) or _AVERAGE.search(low):
        return None
    if len(named) == 1:
        ref = named[0][0]
    elif not named and len(storeys) == 1 and section is None:
        ref = storeys[0].name
    else:
        return None
    metric = next((m for p, m in _MEASURE_WORDS if re.search(p, low)), None)
    return ToolCall("measure", {"ref": ref, **({"metric": metric} if metric else {})})


_NEW_OPS = frozenset({
    "building_summary", "storey_summary", "breakdown", "vertical_links", "measure", "locate", "neighbors",
    "distance", "within", "step_free", "critical_points", "evacuation_load", "alternative_route", "room_types",
    "data_quality", "graph_diff", "model_info", "ifc_classes", "ifc_types", "ifc_materials", "ifc_filter", "help",
})


def rule_first(call: ToolCall) -> bool:
    """True when a phrase rule picked an operation or mode the local model does not choose reliably."""
    a = call.arguments
    name = call.name
    if name in _NEW_OPS or name == "list_storeys":
        return True
    if name == "route_explain":
        return bool(a.get("via") or a.get("avoid") or a.get("summary") in ("rooms", "doors", "stairs", "length"))
    if name == "removed_status":
        return bool(a.get("ref") or a.get("kind") or a.get("storey"))
    if name == "select":
        return a.get("metric") in ("exit_m", "stair_m", "lift_m", "perimeter", "area", "width", "height") or (
            a.get("op") == "eq" and a.get("value") in (0, 1)
        )
    if name == "rank":
        return a.get("metric") in ("exit_m", "stair_m", "lift_m", "perimeter") or (
            a.get("kind") == "storey" and a.get("metric") in ("area", "rooms", "doors")
        )
    if name == "find_spaces":
        return bool(a.get("category"))
    if name == "find_by_name":
        return bool(a.get("live_only"))
    if name == "what_if_removed":
        return bool(a.get("refs") or a.get("target"))
    if name == "connectivity":
        return bool(a.get("ref")) and not a.get("other")
    if name == "ifc_count":
        return a.get("ifc_type") not in ("IfcWindow", "IfcFurnishingElement")
    return False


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

    early = _explore(ctx, low, named, storeys, section, storey_arg, full, only, pins)
    if early:
        return early
    early = _relation(low, named, section, storey_arg, full)
    if early:
        return early

    ends = _FROM_TO.search(low)
    if ends and _ORDER_END.match(ends.group(1).strip()) and _ORDER_END.match(ends.group(2).strip()):
        ends = None
    if ends:
        origin, via_a, avoid_a = _route_extras(ends.group(1).strip())
        destination, via_b, avoid_b = _route_extras(ends.group(2).strip())
        a_storeys, b_storeys = _storeys(ctx, origin), _storeys(ctx, destination)
        if (
            len(a_storeys) == 1 and len(b_storeys) == 1 and a_storeys[0] is not b_storeys[0]
            and not _named(ctx, origin) and not _named(ctx, destination)
        ):
            return ToolCall("vertical_links", {"storey": a_storeys[0].name, "other": b_storeys[0].name})
        args = {"origin": origin, "destination": destination}
        if via_a or via_b:
            args["via"] = via_a or via_b
        if avoid_a or avoid_b:
            args["avoid"] = avoid_a or avoid_b
        summary = _route_summary_word(low[: ends.start()])
        if summary:
            args["summary"] = summary
        return ToolCall("route_explain", args)
    if _ROUTE_WORD.search(low) and (pins or (not named and section is None)):
        summary = _route_summary_word(low)
        if summary == "storeys" and not _COUNT_Q.search(low) and not re.search(r"\b(which|what|list)\b", low):
            summary = None
        return ToolCall("route_explain", {"summary": summary} if summary else {})

    qualified = _qualify(low, named, storey_arg, full, bool(only))
    if qualified is not None:
        return qualified

    spaces = [h for h in named if h[1] == "space"]
    if len(spaces) == 1 and section == "door" and re.search(r"\bconnect\w*\b", low):
        return ToolCall("element", {"ref": spaces[0][0], "doors_only": True, "count_only": bool(only)})

    if len(storeys) >= 2 and not named and (
        _COMPARE.search(low) or any(re.search(p, low) for p, _m in _COMPARATIVES) or re.search(r"\b(?:more|fewer) (?:rooms|doors|exits)\b", low)
    ):
        said = re.search(r"\b(?:more|fewer) (rooms|doors)\b", low)
        metric = said.group(1) if said else next((m for p, m in _COMPARATIVES if re.search(p, low)), None)
        return ToolCall("compare", {"refs": [s.name for s in storeys], **({"metric": metric} if metric else {})})

    measured = _measure(low, named, section, storeys, storey_arg, full)
    if measured:
        return measured

    sized = _late_measure(low, named, storeys, section)
    if sized:
        return sized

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

    if _LIVE_ROOM.search(low) and re.search(r"\brooms?|spaces?\b", low):
        return ToolCall("find_spaces", {"live_only": True, **storey_arg, **full, **only})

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
    if re.search(r"\bexits?\b|\b(?:lead|leads|go|goes|open|opens)\s+(?:to\s+the\s+)?outside\b|\bways? out\b", low):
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
