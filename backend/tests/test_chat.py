import hashlib
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.schemas.chat import ChatRequest
from app.schemas.entities import (
    DoorEntity,
    EntitiesExtract,
    ModelMetadata,
    SpaceEntity,
    StairEntity,
    StoreyEntity,
)
from app.schemas.footprints import (
    DoorPortal,
    FootprintsDocument,
    Point2D,
    Point3D,
    SpaceFootprint,
    StairFootprint,
    StoreyFootprintMeta,
)
from app.schemas.graph import ConnectivityGraph, GraphEdge, GraphNode
from app.services import chat as chat_service
from app.services import storage
from app.services.chat_render import NO_ANSWER, render
from app.services.chat_tools import ChatContext, Snapshot, run_tool
from app.services.graph_geometry import build_geometry_graph
from app.services.routing import find_shortest_path

MID = "chatmodel"
FIXTURE = Path(__file__).parent / "fixtures" / "minimal.ifc"


def _sq(x0, y0, x1, y1):
    return [Point2D(x=x0, y=y0), Point2D(x=x1, y=y0), Point2D(x=x1, y=y1), Point2D(x=x0, y=y1)]


def _write_model(settings) -> ConnectivityGraph:
    """L1: rooms A|B (door d1, IFC links A only) and A/E (door d2). Stair s on B, up to C on L2."""
    storage.model_dir(settings, MID).mkdir(parents=True)
    shutil.copy(FIXTURE, storage.ifc_path(settings, MID))
    storage.meta_path(settings, MID).write_text(
        ModelMetadata(
            model_id=MID,
            original_filename="m.ifc",
            size_bytes=1,
            created_at=datetime.now(timezone.utc),
            extract_status="ready",
        ).model_dump_json(),
        encoding="utf-8",
    )
    storage.entities_path(settings, MID).parent.mkdir(parents=True)
    storage.entities_path(settings, MID).write_text(
        EntitiesExtract(
            model_id=MID,
            storeys=[StoreyEntity(global_id="L1", name="Level 1", elevation=0.0),
                     StoreyEntity(global_id="L2", name="Level 2", elevation=3.0)],
            spaces=[SpaceEntity(global_id=g, name=n, storey_global_id=s) for g, n, s in
                    [("a", "Lobby", "L1"), ("b", "Office", "L1"), ("e", "Corridor", "L1"), ("c", "Roof Hall", "L2")]],
            doors=[DoorEntity(global_id="d1", name="Door 1", storey_global_id="L1"),
                   DoorEntity(global_id="d2", name="Door 2", storey_global_id="L1")],
            stairs=[StairEntity(global_id="s", name="Stair S")],
        ).model_dump_json(),
        encoding="utf-8",
    )
    fp = FootprintsDocument(
        model_id=MID,
        storeys=[StoreyFootprintMeta(global_id="L1", name="Level 1", elevation=0.0),
                 StoreyFootprintMeta(global_id="L2", name="Level 2", elevation=3.0)],
        spaces=[
            SpaceFootprint(global_id="a", name="Lobby", storey_global_id="L1", polygon=_sq(0, 0, 4, 4), method="ifc_mesh_xy_outline"),
            SpaceFootprint(global_id="b", name="Office", storey_global_id="L1", polygon=_sq(4, 0, 8, 4), method="ifc_mesh_xy_outline"),
            SpaceFootprint(global_id="e", name="Corridor", storey_global_id="L1", polygon=_sq(0, 4, 4, 8), method="ifc_mesh_xy_outline"),
            SpaceFootprint(global_id="c", name="Roof Hall", storey_global_id="L2", polygon=_sq(4, 0, 8, 4), method="ifc_mesh_xy_outline"),
            SpaceFootprint(global_id="f", name="Roof Store", storey_global_id="L2", polygon=_sq(0, 4, 4, 8), method="ifc_mesh_xy_outline"),
        ],
        doors=[
            DoorPortal(global_id="d1", storey_global_id="L1", point=Point2D(x=4, y=2),
                       segment=[Point2D(x=4, y=1.5), Point2D(x=4, y=2.5)],
                       polygon=_sq(3.95, 1.5, 4.05, 2.5), normal=Point2D(x=1, y=0),
                       method="ifc_mesh_xy_centroid"),
            DoorPortal(global_id="d2", storey_global_id="L1", point=Point2D(x=2, y=4),
                       polygon=_sq(1.5, 3.95, 2.5, 4.05), normal=Point2D(x=0, y=1),
                       method="ifc_mesh_xy_centroid"),
        ],
        stairs=[StairFootprint(global_id="s", name="Stair S", storey_global_id="L1",
                               polygon=_sq(5, 1, 7, 3), method="ifc_mesh_xy_hull",
                               walk_path=[Point3D(x=5, y=2, z=0), Point3D(x=7, y=2, z=3)],
                               walk_path_method="mesh_treads"),
                StairFootprint(global_id="s2", name="Stair T", storey_global_id="L1",
                               polygon=_sq(1, 5, 3, 7), method="ifc_mesh_xy_hull")],
    )
    storage.footprints_path(settings, MID).write_text(fp.model_dump_json(), encoding="utf-8")

    node = lambda k, g, n, s: GraphNode(id=f"{k}:{g}", kind=k, global_id=g, name=n, storey_global_id=s)
    ifc = ConnectivityGraph(
        model_id=MID,
        nodes=[node("space", "a", "Lobby", "L1"), node("space", "b", "Office", "L1"),
               node("space", "e", "Corridor", "L1"), node("space", "c", "Roof Hall", "L2"),
               node("door", "d1", "Door 1", "L1"), node("door", "d2", "Door 2", "L1"),
               node("stair", "s", "Stair S", "L1"), node("stair", "s2", "Stair T", "L1"),
               node("space", "f", "Roof Store", "L2"), node("door", "d3", "Door 3", "L2")],
        edges=[
            GraphEdge(id="i1", kind="space_door", source="space:a", target="door:d1", method="ifc_rel_space_boundary"),
            GraphEdge(id="i2", kind="space_door", source="space:a", target="door:d2", method="ifc_rel_space_boundary"),
            GraphEdge(id="i3", kind="space_door", source="space:e", target="door:d2", method="ifc_rel_space_boundary"),
            GraphEdge(id="i4", kind="vertical", source="space:e", target="stair:s2", method="vertical_storey_link"),
            GraphEdge(id="i5", kind="space_door", source="space:c", target="door:d3", method="ifc_rel_space_boundary"),
            GraphEdge(id="i6", kind="space_door", source="space:f", target="door:d3", method="ifc_rel_space_boundary"),
        ],
    )
    storage.save_graph(settings, ifc, "ifc")
    geo = build_geometry_graph(ifc, fp)
    storage.save_graph(settings, geo, "geometry")
    return geo


@pytest.fixture()
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CHAT_OLLAMA_URL", "http://127.0.0.1:1")
    get_settings.cache_clear()
    s = get_settings()
    _write_model(s)
    yield s
    get_settings.cache_clear()


@pytest.fixture()
def client(settings):
    with TestClient(create_app()) as c:
        yield c


def _ctx(settings, **snap):
    return ChatContext(settings, MID, Snapshot(**snap))


def _walk(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def test_lookups_never_carry_rings_or_walk_polylines(settings):
    ctx = _ctx(settings)
    for tool, args in [("list_storeys", {}), ("find_spaces", {"storey": "Level 1"}),
                       ("find_by_name", {"query": "o"}), ("element", {"ref": "Stair S"}),
                       ("element", {"ref": "Office"}), ("element", {"ref": "door:d1"})]:
        r = run_tool(ctx, tool, args)
        assert r["found"], tool
        keys = set(_walk(r))
        assert not keys & {"polygon", "holes", "parts", "walk_path", "segment", "x", "y"}, tool
    stair = run_tool(ctx, "element", {"ref": "Stair S"})
    assert stair["footprint"]["walk_path_method"] == "mesh_treads"
    assert (stair["footprint"]["walk_z_min"], stair["footprint"]["walk_z_max"]) == (0, 3)


def test_route_hops_equal_route_api(settings, client):
    snap = dict(graph_variant="geometry", excluded_node_ids=["space:e"],
                origin_node_id="space:a", destination_node_id="space:c")
    r = run_tool(_ctx(settings, **snap), "route_explain", {})
    api = client.post(f"/models/{MID}/route", json={
        "origin_node_id": "space:a", "destination_node_id": "space:c",
        "graph_variant": "geometry", "blocked_node_ids": ["space:e"]}).json()
    assert r["node_ids"] == api["node_ids"] and r["edge_ids"] == api["edge_ids"]
    assert "space:e" not in r["node_ids"]
    reply = render("route_explain", r)
    for h in r["hop_list"]:
        assert h["edge_id"] in reply and h["method"] in reply
    assert f"{r['hops']} hops" in reply


def test_removed_room_changes_the_route_through_chat(settings, client):
    body = {"message": "why this path", "graph_variant": "geometry",
            "origin_node_id": "space:a", "destination_node_id": "space:c"}
    open_path = client.post(f"/models/{MID}/chat", json=body).json()["result"]["node_ids"]
    removed = client.post(f"/models/{MID}/chat", json={**body, "excluded_node_ids": ["space:b"]}).json()
    assert "space:b" in open_path
    assert "space:b" not in removed["result"]["node_ids"]
    assert removed["result"]["node_ids"] == find_shortest_path(
        storage.read_graph(settings, MID, "geometry"), "space:a", "space:c",
        blocked_node_ids=["space:b"]).node_ids


def test_door_heal_winner_matches_stored_edge(settings):
    r = run_tool(_ctx(settings), "heal_explain", {"ref": "Door 1"})
    assert r["rule"] == "oriented_ray"
    assert r["winner"] == ["Office (space:b)"]
    assert r["agrees_with_stored"] is True
    assert "agrees" in render("heal_explain", r)


def test_door_heal_disagreement_is_reported_not_overwritten(settings):
    geo = storage.read_graph(settings, MID, "geometry")
    geo.edges = [e for e in geo.edges if e.method != "geom_door_space"]
    storage.save_graph(settings, geo, "geometry")
    before = storage.graph_path(settings, MID, "geometry").read_bytes()
    r = run_tool(_ctx(settings), "heal_explain", {"ref": "door:d1"})
    assert r["agrees_with_stored"] is False
    assert "disagrees" in render("heal_explain", r)
    assert storage.graph_path(settings, MID, "geometry").read_bytes() == before


def test_stair_heal_and_space_pair(settings):
    r = run_tool(_ctx(settings), "heal_explain", {"ref": "Stair S"})
    rows = {s["storey"]: s for s in r["storeys"]}
    assert rows["Level 1"]["winner"] == "Office (space:b)"
    assert rows["Level 2"]["winner"] == "Roof Hall (space:c)"
    assert r["agrees_with_stored"] is True
    t = run_tool(_ctx(settings), "heal_explain", {"ref": "Stair T"})
    assert {s["storey"]: s for s in t["storeys"]}["Level 1"]["ifc_links"] == ["Corridor (space:e)"]
    pair = run_tool(_ctx(settings), "heal_explain", {"ref": "Lobby", "other": "Office"})
    assert pair["heal"] == "space_pair" and pair["shared_doors"] == ["Door 1 (door:d1)"]


def test_no_tool_or_empty_result_says_no_answer(settings):
    assert render(None, None) == NO_ANSWER
    resp = chat_service.answer_with_tool(settings, MID, ChatRequest(message="weather?"), "none", {})
    assert resp.reply == NO_ANSWER and resp.tool is None
    miss = run_tool(_ctx(settings), "element", {"ref": "zzz"})
    assert "Nothing in the data" in render("element", miss)


def test_the_question_selects_the_specific_records(client):
    doors = client.post(f"/models/{MID}/chat", json={"message": "which doors are on level 1?"}).json()
    assert doors["tool"] == "find_by_name"
    assert doors["reply"].startswith("2 doors on Level 1")
    assert "Door 1" in doors["reply"] and "Door 2" in doors["reply"]
    assert "Lobby" in doors["reply"]
    assert "Door 3" not in doors["reply"] and "Level 2" not in doors["reply"]

    rooms = client.post(f"/models/{MID}/chat", json={"message": "what rooms are on level 1?"}).json()
    assert rooms["tool"] == "find_spaces"
    assert "Lobby" in rooms["reply"] and "Office" in rooms["reply"]
    assert "Roof Hall" not in rooms["reply"]

    office = client.post(f"/models/{MID}/chat", json={"message": "tell me about the office"}).json()
    assert office["tool"] == "element"
    assert "Level: Level 1" in office["reply"]
    assert "Routing: Live" in office["reply"]
    assert "Door 1" in office["reply"]
    assert not office["reply"].startswith("2 storeys")

    door = client.post(f"/models/{MID}/chat", json={"message": "why is door 1 linked?"}).json()
    assert door["tool"] == "heal_explain"
    assert "Office" in door["reply"]

    route = client.post(
        f"/models/{MID}/chat",
        json={"message": "how do I get from the lobby to the roof hall?"},
    ).json()
    assert route["tool"] == "route_explain"
    assert route["result"]["found"] is True

    ground = client.post(f"/models/{MID}/chat", json={"message": "which doors are on the ground floor?"}).json()
    assert ground["tool"] == "find_by_name"
    assert "Door 1" in ground["reply"] and "Door 2" in ground["reply"]

    storeys = client.post(f"/models/{MID}/chat", json={"message": "how many storeys are there?"}).json()
    assert storeys["tool"] == "list_storeys"
    assert "Level 1" in storeys["reply"] and "Level 2" in storeys["reply"]


def test_graph_summary_is_not_a_stand_in_answer(client):
    counts = client.post(f"/models/{MID}/chat", json={"message": "how many doors are in the graph?"})
    assert counts.json()["tool"] == "graph_summary"
    assert "door" in counts.json()["reply"]

    specific = client.post(f"/models/{MID}/chat", json={"message": "which doors are on level 1?"})
    assert specific.status_code == 200
    assert specific.json()["tool"] == "find_by_name"
    assert "Door 1" in specific.json()["reply"]


def test_unknown_question_is_not_a_dump(client):
    r = client.post(f"/models/{MID}/chat", json={"message": "what is the weather like today"})
    assert r.status_code == 200
    assert r.json()["tool"] is None
    assert r.json()["reply"] == NO_ANSWER


def test_chat_leaves_ifc_and_derived_files_unchanged(settings, client):
    files = [storage.ifc_path(settings, MID), *storage.entities_path(settings, MID).parent.iterdir()]
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    for message in (
        "how do I get from the lobby to the roof hall?",
        "why is door 1 linked?",
        "how many nodes are in the graph?",
        "what is removed?",
        "ifc properties of zzz",
    ):
        r = client.post(f"/models/{MID}/chat", json={"message": message, "excluded_node_ids": ["space:e"]})
        assert r.status_code == 200, r.text
    assert {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in files} == before


def _ask(client, message, **body):
    return client.post(f"/models/{MID}/chat", json={"message": message, **body}).json()


def test_list_them_all_expands_the_previous_question(client):
    alone = _ask(client, "list them all")
    assert alone["tool"] is None and alone["reply"] == NO_ANSWER

    followed = _ask(client, "list them all", prior_message="are all the rooms connected?")
    assert followed["tool"] == "connectivity"
    assert followed["arguments"].get("full") is True
    assert followed["reply"].startswith("All 5 live rooms")
    assert "Ask to list them all" not in followed["reply"]

    dotted = _ask(client, "show them all.", prior_message="are all the rooms connected?")
    assert dotted["tool"] == "connectivity" and dotted["arguments"].get("full") is True

    ignored = _ask(client, "how many rooms are there?", prior_message="are all the rooms connected?")
    assert ignored["reply"] == "There are 4 rooms."

    named = _ask(client, "list all the connected groups of rooms")
    assert named["tool"] == "connectivity" and named["arguments"].get("full") is True


def test_connectivity_is_a_conclusion_not_a_list(client):
    whole = _ask(client, "are all the rooms connected?")
    assert whole["tool"] == "connectivity"
    assert whole["reply"].startswith("All 5 live rooms") and "none is cut off" in whole["reply"]

    cut = _ask(client, "which rooms are cut off?", excluded_node_ids=["door:d1", "door:d2"])
    assert cut["reply"].startswith("No.") and "Lobby" in cut["reply"]

    stair = _ask(client, "can every room on level 1 reach a stair?")
    assert stair["tool"] == "connectivity" and stair["arguments"]["target"] == "stair"
    assert stair["reply"].startswith("Yes.")

    pair = _ask(client, "is the lobby connected to the roof hall?")
    assert pair["reply"].startswith("Yes. Lobby reaches Roof Hall")


def test_removal_what_if_reports_newly_cut_rooms(client):
    r = _ask(client, "what if door 2 is removed?", excluded_node_ids=["door:d1"])
    assert r["tool"] == "what_if_removed"
    assert "cuts off" in r["reply"] and "Lobby" in r["reply"]
    assert r["result"]["pieces_after"] > r["result"]["pieces_before"]


def test_rank_aggregate_compare_and_nearest(client):
    most = _ask(client, "which room has the most connections?")
    assert most["tool"] == "rank" and {w["name"] for w in most["result"]["winners"]} == {"Office", "Corridor"}

    total = _ask(client, "total area of rooms on level 1")
    assert total["tool"] == "aggregate" and total["result"]["value"] == 48

    top = _ask(client, "what is the highest storey?")
    assert top["reply"].startswith("The highest storey is Level 2")

    cmp = _ask(client, "is the office bigger than the lobby?")
    assert cmp["tool"] == "compare" and "equal on area" in cmp["reply"]

    near = _ask(client, "nearest stair to the lobby")
    assert near["tool"] == "nearest" and near["reply"].startswith("The nearest stair to Lobby is")


def test_thresholds_counts_and_unmeasured_questions(client):
    rooms = _ask(client, "how many rooms have more than 1 door connected?")
    assert rooms["tool"] == "select"
    assert rooms["reply"].startswith("1 of 5 rooms has more than 1 door")

    which = _ask(client, "which rooms have multiple doors?")
    assert which["tool"] == "select"
    assert "Lobby" in which["reply"]
    assert not which["reply"].startswith("3 doors")

    stairs = _ask(client, "how many staircases are there?")
    assert stairs["reply"] == "There are 2 stairs."

    heals = _ask(client, "any space heals?")
    assert heals["tool"] == "connections"
    assert heals["reply"].startswith("There is") or heals["reply"].startswith("There are")

    doors = _ask(client, "any door heals?")
    assert "door heal" in doors["reply"]

    level = _ask(client, "which level has the most rooms?")
    assert level["reply"].startswith("Level 1 has the most rooms")

    have = _ask(client, "how many levels have doors?")
    assert have["reply"].startswith("2 of 2 storeys have at least one door")

    green = _ask(client, "which level has the most green?")
    assert green["tool"] is None and green["reply"] == NO_ANSWER

    windows = _ask(client, "how many windows are there?")
    assert windows["tool"] == "ifc_count"
    assert "window" in windows["reply"] and windows["reply"] != NO_ANSWER

    exits = _ask(client, "how many of the doors are exits?")
    assert exits["reply"] == "None of the 3 doors are exits."

    counted = _ask(client, "how many rooms are there?")
    assert counted["reply"] == "There are 4 rooms."

    route = _ask(
        client,
        "how many levels does the route pass through?",
        origin_node_id="space:a",
        destination_node_id="space:c",
    )
    assert route["reply"].startswith("The route passes through 2 levels")
    assert "hops" not in route["reply"]


def test_lists_are_previewed_unless_asked_for(settings):
    rows = [{"kind": "door", "name": f"D{i}", "node_id": f"door:{i}"} for i in range(8)]
    base = {"found": True, "query": "", "kind": "door", "storey": None, "total": 8, "matches": rows}
    short = render("find_by_name", {**base, "full": False})
    assert "D4" in short and "D5" not in short and "3 more" in short
    assert "D7" in render("find_by_name", {**base, "full": True})


def test_live_rooms_on_a_level_leave_out_removed(client):
    live = _ask(client, "how many live rooms are on level 1?", excluded_node_ids=["space:b"])
    assert live["tool"] == "find_spaces"
    assert live["arguments"].get("live_only") is True
    assert live["result"]["total"] == 2
    assert live["result"]["among"] == 3
    assert live["reply"] == "2 of 3 rooms on Level 1 are live."

    whole = _ask(client, "how many rooms are on level 1?", excluded_node_ids=["space:b"])
    assert whole["tool"] == "find_spaces"
    assert whole["arguments"].get("live_only") is not True
    assert whole["result"]["total"] == 3


def test_storey_counts_exits_and_doors_on_a_room(client):
    doors = _ask(client, "how many doors are there on level 1?")
    assert doors["tool"] == "find_by_name"
    assert doors["reply"].startswith("There are") and "no doors" not in doors["reply"]

    exits = _ask(client, "how many exits are there?")
    assert exits["tool"] == "connections"
    assert "exits" in exits["reply"] and "width" not in exits["reply"]

    total = _ask(client, "what is the total number of exits?")
    assert total["tool"] == "connections"
    assert "width" not in total["reply"]

    linked = _ask(client, "what doors are connected to the lobby?")
    assert linked["tool"] == "element"
    assert "separate groups" not in linked["reply"]
    assert "connects to" in linked["reply"] and "Door" in linked["reply"]
    assert "footprint" not in linked["reply"]

    counted = _ask(client, "how many doors are connected to the lobby?")
    assert counted["reply"].endswith("doors.") or counted["reply"].endswith("door.")
    assert "footprint" not in counted["reply"]

    kept = _ask(client, "how many doors are not exits on level 1?")
    assert "are not exits" in kept["reply"]
    assert "are exits" not in kept["reply"].split("not")[0]


def test_ollama_storey_query_and_exit_kind_are_corrected(settings):
    class _Resp:
        status_code = 200

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    class _Client:
        def __init__(self, call):
            self.call = call

        def post(self, url, json):
            return _Resp({"message": {"tool_calls": [{"function": self.call}]}})

        def close(self):
            pass

    doors = chat_service.answer(
        settings,
        MID,
        ChatRequest(message="how many doors are there on level 1?"),
        _Client({"name": "find_by_name", "arguments": {"kind": "door", "storey": "Level 1", "query": "level 1", "count_only": True}}),
    )
    assert "no doors" not in doors.reply
    assert doors.reply.startswith("There are")

    exits = chat_service.answer(
        settings,
        MID,
        ChatRequest(message="how many exits are there?"),
        _Client({"name": "find_by_name", "arguments": {"kind": "exit", "count_only": True}}),
    )
    assert exits.tool == "connections"
    assert exits.reply != "There are no exits."

    level = chat_service.answer(
        settings,
        MID,
        ChatRequest(message="how much furniture is on level 1?"),
        _Client({"name": "ifc_count", "arguments": {"ifc_type": "IfcFurnishingElement", "label": "item", "exists": False}}),
    )
    assert level.tool == "ifc_count"
    assert level.arguments.get("storey") == "Level 1"
    assert level.arguments.get("label") == "furnishing"

    room = chat_service.answer(
        settings,
        MID,
        ChatRequest(message="how much furniture is there in the lobby?"),
        _Client({"name": "ifc_count", "arguments": {"ifc_type": "IfcFurnishingElement", "label": "item"}}),
    )
    assert room.arguments.get("space") == "Lobby"

    ranked = chat_service.answer(
        settings,
        MID,
        ChatRequest(message="rank all the rooms from biggest to smallest"),
        _Client({"name": "rank", "arguments": {"kind": "space", "metric": "area", "direction": "max", "top": 1}}),
    )
    assert ranked.arguments.get("full") is True
    assert "biggest to smallest" in ranked.reply
    assert ranked.reply.count("\n- ") > 1


def test_list_them_all_uses_the_previous_question(settings):
    reply = chat_service.answer(
        settings,
        MID,
        ChatRequest(message="list them all", prior_message="are all the rooms connected?"),
    )
    assert reply.tool == "connectivity"
    assert reply.source == "fallback"
    assert reply.arguments.get("full") is True
    assert reply.reply.startswith("All 5 live rooms")


def test_ifc_props_reads_one_element(settings):
    import ifcopenshell

    gid = ifcopenshell.open(str(FIXTURE)).by_type("IfcRoot")[0].GlobalId
    before = storage.ifc_path(settings, MID).read_bytes()
    r = run_tool(_ctx(settings), "ifc_props", {"ref": gid})
    assert r["found"] and r["global_id"] == gid and r["ifc_type"]
    assert storage.ifc_path(settings, MID).read_bytes() == before


def test_new_operations_answer_from_rules(client):
    summary = _ask(client, "give me an overview of the building")
    assert summary["tool"] == "building_summary" and summary["source"] == "rules"
    assert "2 storeys" in summary["reply"] and "2 stairs" in summary["reply"]

    level = _ask(client, "summarise level 1")
    assert level["tool"] == "storey_summary"
    assert "3 rooms" in level["reply"] and "Stair S" in level["reply"]

    storeys = _ask(client, "how many storeys does the building have?")
    assert storeys["tool"] == "list_storeys" and storeys["reply"].startswith("2 storeys")

    breakdown = _ask(client, "what percentage of the area is on level 1?")
    assert breakdown["tool"] == "breakdown" and "60%" in breakdown["reply"]

    stairs = _ask(client, "how many stairs are there on level 2?")
    assert stairs["result"]["total"] == 2


def test_place_questions(client):
    where = _ask(client, "which level is the roof hall on?")
    assert where["tool"] == "locate" and "Level 2" in where["reply"]

    near = _ask(client, "neighbours of the corridor")
    assert near["tool"] == "neighbors"
    assert {"Lobby", "Office", "Roof Store"} <= {m["name"] for m in near["result"]["rooms"]}

    border = _ask(client, "what rooms border the roof hall?")
    assert border["tool"] == "neighbors"

    size = _ask(client, "how big is the lobby?")
    assert size["tool"] == "measure" and "16 m²" in size["reply"]

    missing = _ask(client, "how tall is door 1?")
    assert missing["reply"].startswith("The data has no height for Door 1.")

    reach = _ask(client, "which rooms can i reach from the lobby?")
    assert reach["tool"] == "connectivity" and reach["result"]["group_size"] == 5
    assert "Roof Store" in reach["reply"]


def test_walking_distance_and_within(client):
    far = _ask(client, "how far is the lobby from the roof store?")
    assert far["tool"] == "distance" and far["result"]["reachable"]
    assert far["result"]["metres"] >= far["result"]["straight_m"]

    pinned = _ask(client, "how far is it?", origin_node_id="space:a", destination_node_id="space:c")
    assert pinned["tool"] == "distance" and pinned["result"]["b"] == "Roof Hall"

    steps = _ask(client, "how many rooms can be reached from the lobby within 1 step?")
    assert steps["tool"] == "within"
    assert {m["name"] for m in steps["result"]["matches"]} == {"Office", "Corridor"}


def test_vertical_and_step_free(client):
    serves = _ask(client, "which floors does stair s serve?")
    assert serves["tool"] == "vertical_links"
    assert "Level 1" in serves["reply"] and "Level 2" in serves["reply"]

    between = _ask(client, "how do i get from level 1 to level 2?")
    assert between["tool"] == "vertical_links"

    no_stairs = _ask(client, "can i get from the lobby to the roof hall without stairs?")
    assert no_stairs["tool"] == "step_free"
    assert no_stairs["result"]["metres"] is None and no_stairs["result"]["normal_m"]


def test_weak_points_and_removal(client):
    none = _ask(client, "which doors are critical?")
    assert none["tool"] == "critical_points" and none["result"]["total"] == 0

    weak = _ask(client, "which doors are critical?", excluded_node_ids=["door:d1"])
    assert [p["name"] for p in weak["result"]["items"]] == ["Door 2"]
    assert "Lobby" in weak["reply"]

    stair = _ask(client, "what if stair s is removed, can every room reach a stair?")
    assert stair["tool"] == "what_if_removed" and stair["arguments"]["target"] == "stair"

    live = _ask(client, "is door 3 open?")
    assert live["reply"] == "Yes. Door 3 is live."
    gone = _ask(client, "is the office removed?", excluded_node_ids=["space:b"])
    assert gone["reply"].startswith("Yes. Office is removed")

    removed = _ask(client, "how many stairs are removed?")
    assert removed["reply"] == "None of the 2 stairs are removed."


def test_route_extras(client):
    pins = dict(origin_node_id="space:a", destination_node_id="space:c")
    alt = _ask(client, "is there another route?", **pins)
    assert alt["tool"] == "alternative_route"
    assert "Stair T" in alt["result"]["second_via"]

    avoid = _ask(client, "route from the lobby to the roof hall avoiding stair s")
    assert avoid["tool"] == "route_explain" and avoid["arguments"]["avoid"]
    assert "stair:s" not in avoid["result"]["node_ids"]

    via = _ask(client, "route from the lobby to the roof hall via the corridor")
    assert "space:e" in via["result"]["node_ids"]

    stairs = _ask(client, "which stairs does the route use?", **pins)
    assert stairs["reply"] == "The route uses Stair S."


def test_select_wording_and_names(client):
    no_doors = _ask(client, "which rooms have no doors?")
    assert no_doors["tool"] == "select"
    assert no_doors["reply"] == "Every one of the 5 rooms has at least one door."

    big = _ask(client, "rooms on level 1 larger than 10 m2")
    assert big["reply"].startswith("3 of 3 rooms on Level 1 are larger than 10 m²")

    narrow = _ask(client, "which doors are narrower than 90 cm?")
    assert "narrower than 0.9 m" in narrow["reply"] and "had no width" in narrow["reply"]

    halls = _ask(client, "which rooms are corridors?")
    assert halls["tool"] == "find_spaces" and [s["name"] for s in halls["result"]["spaces"]] == ["Corridor"]

    kinds = _ask(client, "what kinds of rooms are there?")
    assert kinds["tool"] == "room_types" and "Lobby: 1" in kinds["reply"]


def test_warm_and_cool_schedule_a_hold(client, monkeypatch):
    from app.services import chat_llm

    calls: list[int] = []
    monkeypatch.setattr(chat_llm, "schedule", lambda _settings, keep, model_id=None: calls.append(keep))
    assert client.post("/chat/warm").status_code == 202
    assert client.post("/chat/cool").status_code == 202
    assert calls == [chat_llm.HOLD_S, 0]


def test_cool_keeps_the_model_while_another_tab_is_open(client, monkeypatch):
    from app.services import chat_llm

    chat_llm._tabs.clear()
    calls: list[int] = []
    monkeypatch.setattr(chat_llm, "schedule", lambda _settings, keep, model_id=None: calls.append(keep))
    assert client.post("/chat/warm", json={"model_id": "m", "tab_id": "tab-a"}).status_code == 202
    assert client.post("/chat/warm", json={"model_id": "m", "tab_id": "tab-b"}).status_code == 202
    held = client.post("/chat/cool", json={"tab_id": "tab-a"})
    assert held.status_code == 202 and held.json()["status"] == "held"
    assert calls == [chat_llm.HOLD_S, chat_llm.HOLD_S]
    cooled = client.post("/chat/cool", json={"tab_id": "tab-b"})
    assert cooled.json()["status"] == "cooling"
    assert calls == [chat_llm.HOLD_S, chat_llm.HOLD_S, 0]
    chat_llm._tabs.clear()


def test_a_stale_tab_does_not_keep_the_model(client, monkeypatch):
    import time

    from app.services import chat_llm

    chat_llm._tabs.clear()
    calls: list[int] = []
    monkeypatch.setattr(chat_llm, "schedule", lambda _settings, keep, model_id=None: calls.append(keep))
    assert client.post("/chat/warm", json={"model_id": "m", "tab_id": "live"}).status_code == 202
    chat_llm._tabs["ghost"] = time.monotonic() - chat_llm.TAB_STALE_S - 1
    cooled = client.post("/chat/cool", json={"tab_id": "live"})
    assert cooled.json()["status"] == "cooling"
    assert calls == [chat_llm.HOLD_S, 0]
    assert "ghost" not in chat_llm._tabs
    chat_llm._tabs.clear()


def test_hold_loads_without_a_prompt_and_chat_keeps_the_same_window(settings):
    import json

    import httpx

    from app.services import chat_llm

    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append({"url": str(request.url), "body": json.loads(request.content)})
        if request.url.path.endswith("/api/chat"):
            return httpx.Response(200, json={"message": {"tool_calls": [
                {"function": {"name": "list_storeys", "arguments": {}}}
            ]}})
        return httpx.Response(200, json={"done": True})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    chat_llm.hold(settings, 0, client=client)
    chat_llm.hold(settings, chat_llm.HOLD_S, client=client)
    call = chat_llm.pick_tool(settings, "how many storeys", client=client)
    assert call.name == "list_storeys"
    assert seen[0]["url"].endswith("/api/generate")
    assert seen[0]["body"] == {"model": settings.chat_model, "keep_alive": 0, "stream": False}
    assert seen[1]["body"]["keep_alive"] == chat_llm.HOLD_S
    assert "prompt" not in seen[1]["body"]
    assert "tools" not in seen[2]["body"]
    assert seen[2]["body"]["keep_alive"] == chat_llm.HOLD_S
    assert seen[2]["body"]["options"]["num_predict"] == chat_llm.PICK_TOKENS
    assert len(seen[2]["body"]["messages"][0]["content"]) < 8000


def test_schedule_applies_the_latest_hold(settings, monkeypatch):
    import time

    from app.services import chat_llm

    seen: list[int] = []
    monkeypatch.setattr(chat_llm, "hold", lambda _settings, keep, client=None: seen.append(keep))
    chat_llm.schedule(settings, chat_llm.HOLD_S)
    chat_llm.schedule(settings, 0)
    deadline = time.time() + 5
    while time.time() < deadline and (not seen or seen[-1] != 0):
        time.sleep(0.02)
    assert seen and seen[-1] == 0


def test_chat_status_is_loading_until_the_tool_list_is_read(settings, monkeypatch):
    import threading
    import time

    from app.services import chat_llm

    release = threading.Event()
    monkeypatch.setattr(chat_llm, "prime", lambda *_args, **_kwargs: release.wait(2))
    monkeypatch.setattr(chat_llm, "hold", lambda *_args, **_kwargs: None)
    chat_llm.schedule(settings, chat_llm.HOLD_S, "model-a")
    assert chat_llm.chat_status()["state"] == "loading"
    release.set()
    deadline = time.time() + 2
    while time.time() < deadline and chat_llm.chat_status()["state"] != "ready":
        time.sleep(0.02)
    ready = chat_llm.chat_status()
    assert ready["state"] == "ready" and ready["model_id"] == "model-a" and ready["progress"] == 100
    chat_llm.schedule(settings, chat_llm.HOLD_S, "model-a")
    assert chat_llm.chat_status()["state"] == "ready"
    chat_llm.schedule(settings, 0)
    assert chat_llm.chat_status()["state"] == "idle"


def test_a_second_warm_does_not_restart_the_bar(settings, monkeypatch):
    import threading

    from app.services import chat_llm

    release = threading.Event()
    monkeypatch.setattr(chat_llm, "prime", lambda *_args, **_kwargs: release.wait(2))
    monkeypatch.setattr(chat_llm, "hold", lambda *_args, **_kwargs: None)
    chat_llm.schedule(settings, 0)
    chat_llm.schedule(settings, chat_llm.HOLD_S, "model-a")
    started = chat_llm._status["started"]
    chat_llm.schedule(settings, chat_llm.HOLD_S, "model-a")
    assert chat_llm.chat_status()["state"] == "loading"
    assert chat_llm._status["started"] == started
    release.set()
    chat_llm.schedule(settings, 0)
    assert chat_llm.chat_status()["state"] == "idle"


def test_chat_status_endpoint(client, monkeypatch):
    from app.services import chat_llm

    monkeypatch.setattr(chat_llm, "chat_status", lambda: {"state": "ready", "model_id": "m"})
    assert client.get("/chat/status").json()["state"] == "ready"


def test_picker_prompt_is_much_smaller_than_the_schemas():
    import json

    from app.services.chat_llm import picker_prompt
    from app.services.chat_tools import TOOL_SCHEMAS

    assert len(picker_prompt(["Level 1"])) < len(json.dumps(TOOL_SCHEMAS)) // 2


def test_json_tool_reply_parses():
    from app.services.chat_llm import _parse_json_call

    call = _parse_json_call('{"name":"find_spaces","arguments":{"count_only":true}}')
    assert call.name == "find_spaces" and call.arguments["count_only"] is True


def test_model_questions(client):
    quality = _ask(client, "which rooms have no name?")
    assert quality["tool"] == "data_quality" and quality["reply"].startswith("None found")

    diff = _ask(client, "how does the geometry graph differ from the ifc graph?")
    assert diff["tool"] == "graph_diff"

    info = _ask(client, "what schema is this file?")
    assert info["tool"] == "model_info" and "IFC" in info["reply"]

    helped = _ask(client, "what can i ask?")
    assert helped["tool"] == "help" and "Lobby" in helped["reply"]
