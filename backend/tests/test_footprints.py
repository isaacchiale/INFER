"""Footprints API tests: incomplete sparse IFC + placement happy path."""

from __future__ import annotations

import hashlib
from pathlib import Path

import ifcopenshell
import ifcopenshell.api
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.schemas.footprints import StoreyFootprintMeta
from app.services import footprints as footprints_service

FIXTURE = Path(__file__).parent / "fixtures" / "minimal.ifc"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    yield TestClient(create_app())
    get_settings.cache_clear()


def _upload(client: TestClient, path: Path) -> str:
    payload = path.read_bytes()
    resp = client.post(
        "/models",
        files={"file": (path.name, payload, "application/octet-stream")},
    )
    assert resp.status_code == 201
    return resp.json()["model_id"]


def test_footprints_incomplete_on_sparse_fixture(client):
    model_id = _upload(client, FIXTURE)
    payload = FIXTURE.read_bytes()

    built = client.post(f"/models/{model_id}/footprints")
    assert built.status_code == 200
    doc = built.json()
    assert doc["schema_version"] == "1.0"
    assert doc["coordinate_system"] == "ifc_world_xy_metres"
    assert any(s["global_id"] for s in doc["storeys"])
    assert "stairs" in doc
    assert isinstance(doc["stairs"], list)
    assert len(doc["spaces"]) >= 1
    assert all(s["incomplete"] for s in doc["spaces"])
    assert all(len(s["polygon"]) == 0 for s in doc["spaces"])
    assert len(doc["doors"]) >= 1
    assert all(d["incomplete"] for d in doc["doors"])
    assert "openings" in doc
    assert isinstance(doc["openings"], list)

    fetched = client.get(f"/models/{model_id}/footprints")
    assert fetched.status_code == 200
    assert fetched.json()["model_id"] == model_id

    stored = (get_settings().data_path / "models" / model_id / "model.ifc").read_bytes()
    assert hashlib.sha256(stored).hexdigest() == hashlib.sha256(payload).hexdigest()


def test_footprints_opening_unfilled_and_door_filled(tmp_path):
    """Opening extract: bare opening + door-filled opening via IfcRelFillsElement."""
    ifc_path = tmp_path / "openings.ifc"
    f = ifcopenshell.file(schema="IFC4")
    project = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcProject", name="T")
    ifcopenshell.api.run("unit.assign_unit", f, length={"is_metric": True, "raw": "METERS"})
    site = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcSite", name="S")
    building = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuilding", name="B")
    storey = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcBuildingStorey", name="L1"
    )
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=project, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=site, products=[building])
    ifcopenshell.api.run(
        "aggregate.assign_object", f, relating_object=building, products=[storey]
    )

    bare = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcOpeningElement", name="Void"
    )
    filled_op = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcOpeningElement", name="DoorVoid"
    )
    door = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcDoor", name="D1")
    ifcopenshell.api.run(
        "spatial.assign_container", f, relating_structure=storey, products=[bare, filled_op, door]
    )
    ifcopenshell.api.run(
        "geometry.edit_object_placement",
        f,
        product=bare,
        matrix=[[1, 0, 0, 1], [0, 1, 0, 2], [0, 0, 1, 0], [0, 0, 0, 1]],
        is_si=True,
    )
    ifcopenshell.api.run(
        "geometry.edit_object_placement",
        f,
        product=filled_op,
        matrix=[[1, 0, 0, 3], [0, 1, 0, 2], [0, 0, 1, 0], [0, 0, 0, 1]],
        is_si=True,
    )
    f.create_entity(
        "IfcRelFillsElement",
        GlobalId=ifcopenshell.guid.new(),
        RelatingOpeningElement=filled_op,
        RelatedBuildingElement=door,
    )

    f.write(str(ifc_path))
    doc = footprints_service.build_footprints("test-openings", str(ifc_path))
    assert len(doc.openings) == 2
    by_name = {o.name: o for o in doc.openings}
    assert by_name["Void"].incomplete is False
    assert by_name["Void"].point is not None
    assert by_name["Void"].filled_by_door_global_id is None
    assert by_name["DoorVoid"].filled_by_door_global_id == door.GlobalId


def test_footprints_placement_bbox_happy_path(tmp_path):
    """Space/door with ObjectPlacement → non-incomplete footprints without mesh."""
    ifc_path = tmp_path / "placed.ifc"
    f = ifcopenshell.file(schema="IFC4")
    project = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcProject", name="T")
    ifcopenshell.api.run("unit.assign_unit", f, length={"is_metric": True, "raw": "METERS"})
    context = ifcopenshell.api.run("context.add_context", f, context_type="Model")
    site = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcSite", name="S")
    building = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuilding", name="B")
    storey = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcBuildingStorey", name="L1"
    )
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=project, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=site, products=[building])
    ifcopenshell.api.run(
        "aggregate.assign_object", f, relating_object=building, products=[storey]
    )

    space = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcSpace", name="Room")
    door = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcDoor", name="D1")
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=storey, products=[space])
    ifcopenshell.api.run(
        "spatial.assign_container", f, relating_structure=storey, products=[door]
    )

    ifcopenshell.api.run(
        "geometry.edit_object_placement",
        f,
        product=space,
        matrix=[[1, 0, 0, 5], [0, 1, 0, 3], [0, 0, 1, 0], [0, 0, 0, 1]],
        is_si=True,
    )

    ifcopenshell.api.run(
        "geometry.edit_object_placement",
        f,
        product=door,
        matrix=[[1, 0, 0, 7], [0, 1, 0, 3], [0, 0, 1, 0], [0, 0, 0, 1]],
        is_si=True,
    )

    f.write(str(ifc_path))

    doc = footprints_service.build_footprints("test-model", str(ifc_path))
    assert len(doc.spaces) == 1
    space_fp = doc.spaces[0]
    assert space_fp.incomplete is False
    assert space_fp.method == "ifc_placement_bbox"
    assert len(space_fp.polygon) == 4
    # Default 1×1 m bbox centred on placement (5, 3)
    xs = [p.x for p in space_fp.polygon]
    ys = [p.y for p in space_fp.polygon]
    assert min(xs) == pytest.approx(4.5)
    assert max(xs) == pytest.approx(5.5)
    assert min(ys) == pytest.approx(2.5)
    assert max(ys) == pytest.approx(3.5)

    assert len(doc.doors) == 1
    door_fp = doc.doors[0]
    assert door_fp.incomplete is False
    assert door_fp.point is not None
    assert door_fp.point.x == pytest.approx(7.0)
    assert door_fp.point.y == pytest.approx(3.0)


def test_footprints_placement_bbox_converts_millimetres(tmp_path):
    """A meshless element in a millimetre file still lands in metres.

    get_local_placement returns file units. Leaving them unscaled puts a
    site coordinate of ~26e6 mm onto the plan as 26 million metres.
    """
    ifc_path = tmp_path / "placed-mm.ifc"
    f = ifcopenshell.file(schema="IFC4")
    project = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcProject", name="T")
    ifcopenshell.api.run("unit.assign_unit", f, length={"is_metric": True, "raw": "MILLIMETERS"})
    ifcopenshell.api.run("context.add_context", f, context_type="Model")
    site = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcSite", name="S")
    building = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuilding", name="B")
    storey = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcBuildingStorey", name="L1"
    )
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=project, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=site, products=[building])
    ifcopenshell.api.run(
        "aggregate.assign_object", f, relating_object=building, products=[storey]
    )

    wall = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcWall", name="CW-003")
    ifcopenshell.api.run(
        "spatial.assign_container", f, relating_structure=storey, products=[wall]
    )
    ifcopenshell.api.run(
        "geometry.edit_object_placement",
        f,
        product=wall,
        matrix=[[1, 0, 0, 26255.387], [0, 1, 0, 29788.573], [0, 0, 1, 152.65], [0, 0, 0, 1]],
        is_si=True,
    )
    f.write(str(ifc_path))

    doc = footprints_service.build_footprints("test-mm", str(ifc_path))
    assert len(doc.walls) == 1
    wall_fp = doc.walls[0]
    assert wall_fp.method == "ifc_placement_bbox"
    xs = [p.x for p in wall_fp.polygon]
    ys = [p.y for p in wall_fp.polygon]
    assert min(xs) == pytest.approx(26254.887)
    assert max(xs) == pytest.approx(26255.887)
    assert min(ys) == pytest.approx(29788.073)
    assert max(ys) == pytest.approx(29789.073)


def test_footprints_furniture_placement_bbox_and_tiny_items_dropped(tmp_path, monkeypatch):
    """IfcFurnishingElement/IfcFurniture keep a mesh occupancy path, but the
    placement-bbox fallback requires real OverallWidth+OverallDepth (no
    invented 1×1 m square). Undimensioned IFC4 furnishings and sub-threshold
    measured meshes are dropped."""
    ifc_path = tmp_path / "furniture.ifc"
    f = ifcopenshell.file(schema="IFC4")
    project = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcProject", name="T")
    ifcopenshell.api.run("unit.assign_unit", f, length={"is_metric": True, "raw": "METERS"})
    site = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcSite", name="S")
    building = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuilding", name="B")
    storey = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcBuildingStorey", name="L1"
    )
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=project, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=site, products=[building])
    ifcopenshell.api.run(
        "aggregate.assign_object", f, relating_object=building, products=[storey]
    )

    desk = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcFurnishingElement", name="Desk"
    )
    furniture_typed = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcFurniture", name="Cabinet"
    )
    ifcopenshell.api.run(
        "spatial.assign_container", f, relating_structure=storey, products=[desk, furniture_typed]
    )
    ifcopenshell.api.run(
        "geometry.edit_object_placement",
        f,
        product=desk,
        matrix=[[1, 0, 0, 4], [0, 1, 0, 6], [0, 0, 1, 0], [0, 0, 0, 1]],
        is_si=True,
    )
    ifcopenshell.api.run(
        "geometry.edit_object_placement",
        f,
        product=furniture_typed,
        matrix=[[1, 0, 0, 9], [0, 1, 0, 1], [0, 0, 1, 0], [0, 0, 0, 1]],
        is_si=True,
    )

    f.write(str(ifc_path))

    # IfcFurnishingElement has no OverallWidth/Depth → skipped (avoids fake 1×1).
    doc = footprints_service.build_footprints("test-furniture", str(ifc_path))
    assert doc.furniture == []

    # Pretend the desk has a 1×1 m plan size → kept via placement bbox.
    monkeypatch.setattr(
        footprints_service, "_furniture_plan_size_m", lambda element: (1.0, 1.0)
    )
    kept = footprints_service._furniture_footprint({}, f, desk, [])
    assert kept is not None
    assert kept.method == "ifc_placement_bbox"
    xs = [p.x for p in kept.polygon]
    ys = [p.y for p in kept.polygon]
    assert min(xs) == pytest.approx(3.5)
    assert max(xs) == pytest.approx(4.5)
    assert min(ys) == pytest.approx(5.5)
    assert max(ys) == pytest.approx(6.5)

    # IfcFurniture subtype is also accepted by the same extractor when sized.
    cabinet = footprints_service._furniture_footprint({}, f, furniture_typed, [])
    assert cabinet is not None
    assert cabinet.method == "ifc_placement_bbox"

    # Tiny plan size under _MIN_FURNITURE_AREA_M2 is dropped on the mesh path.
    tiny_hull_xy = [(0.0, 0.0), (0.05, 0.0), (0.05, 0.05), (0.0, 0.05)]
    monkeypatch.setattr(footprints_service, "_mesh_xy_points", lambda index, element: tiny_hull_xy)
    assert footprints_service._furniture_footprint({}, f, desk, []) is None


def test_railing_sliced_per_storey_not_cloned_or_dilated(monkeypatch):
    """Multi-storey railing → one hull per walk band from that band's mesh only."""
    # Continuous vertical slab from L1 into L2 (same XY). Plus a separate
    # panel only in the L2 band at x=2..3 — proves we don't clone the L1 plan.
    verts = [
        # Tall face x=0..1, y=0..0.05, z=0.5..4.5 (spans both walk bands)
        (0.0, 0.0, 0.5),
        (1.0, 0.0, 0.5),
        (1.0, 0.05, 0.5),
        (0.0, 0.05, 0.5),
        (0.0, 0.0, 4.5),
        (1.0, 0.0, 4.5),
        (1.0, 0.05, 4.5),
        (0.0, 0.05, 4.5),
        # L2-only panel
        (2.0, 0.0, 3.5),
        (3.0, 0.0, 3.5),
        (3.0, 0.05, 3.5),
        (2.0, 0.05, 3.5),
        (2.0, 0.0, 4.5),
        (3.0, 0.0, 4.5),
        (3.0, 0.05, 4.5),
        (2.0, 0.05, 4.5),
    ]
    faces = [
        # Side quads of tall slab (as tris) — verts outside a band must not
        # inflate that band's hull via unclipped face corners.
        (0, 1, 5),
        (0, 5, 4),
        (1, 2, 6),
        (1, 6, 5),
        (2, 3, 7),
        (2, 7, 6),
        (3, 0, 4),
        (3, 4, 7),
        (8, 9, 10),
        (8, 10, 11),
        (12, 13, 14),
        (12, 14, 15),
    ]
    storeys = [
        StoreyFootprintMeta(global_id="S1", name="L1", elevation=0.0),
        StoreyFootprintMeta(global_id="S2", name="L2", elevation=3.1),
    ]

    class _Rail:
        GlobalId = "RAIL1"
        Name = "Guard"

    monkeypatch.setattr(
        footprints_service,
        "_mesh_verts_faces",
        lambda index, element: (verts, faces),
    )
    monkeypatch.setattr(
        footprints_service,
        "_furniture_z_extent_m",
        lambda index, ifc, item: (0.5, 4.5),
    )
    fps = footprints_service._railing_footprints({}, None, _Rail(), storeys)

    assert len(fps) == 2
    by_storey = {fp.storey_global_id: fp for fp in fps}
    assert set(by_storey) == {"S1", "S2"}
    xs1 = [p.x for p in by_storey["S1"].polygon]
    xs2 = [p.x for p in by_storey["S2"].polygon]
    assert max(xs1) < 1.5  # L1: tall slab only
    assert max(xs2) > 2.5  # L2: slab + L2 panel
    assert min(xs2) < 0.5
    # Not dilated — still ~5 cm deep on L1.
    ys1 = [p.y for p in by_storey["S1"].polygon]
    assert max(ys1) - min(ys1) < 0.2


def test_mesh_xy_z_band_clips_tall_faces():
    """Verts above the band must not enter the plan sample."""
    # One triangle: base at z=0.5 (in L1 band), tip at z=4 (above L1 band).
    verts = [
        (0.0, 0.0, 0.5),
        (1.0, 0.0, 0.5),
        (10.0, 0.0, 4.0),  # far XY only at high Z
    ]
    faces = [(0, 1, 2)]
    # L1 walk band ≈ [0.15, 2.10]
    xy = footprints_service._mesh_xy_in_z_band(verts, faces, 0.15, 2.10)
    assert xy
    assert max(p[0] for p in xy) < 6.0  # clipped, not the tip at x=10


def test_furniture_outline_preserves_l_shape_concavity(tmp_path, monkeypatch):
    """Furniture mesh outline must keep L indents — not fill them with a hull."""
    ifc_path = tmp_path / "l_desk.ifc"
    f = ifcopenshell.file(schema="IFC4")
    project = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcProject", name="T")
    ifcopenshell.api.run("unit.assign_unit", f, length={"is_metric": True, "raw": "METERS"})
    site = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcSite", name="S")
    building = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuilding", name="B")
    storey = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcBuildingStorey", name="L1"
    )
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=project, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=site, products=[building])
    ifcopenshell.api.run(
        "aggregate.assign_object", f, relating_object=building, products=[storey]
    )
    desk = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcFurnishingElement", name="L-Desk"
    )
    ifcopenshell.api.run(
        "spatial.assign_container", f, relating_structure=storey, products=[desk]
    )
    f.write(str(ifc_path))

    # Flat L: vertical bar 0..2 x 0..6 + horizontal 2..6 x 0..2 (same as outline unit test).
    verts = [
        (0.0, 0.0, 0.0),
        (2.0, 0.0, 0.0),
        (2.0, 2.0, 0.0),
        (0.0, 2.0, 0.0),
        (2.0, 6.0, 0.0),
        (0.0, 6.0, 0.0),
        (6.0, 0.0, 0.0),
        (6.0, 2.0, 0.0),
    ]
    faces = [
        (0, 1, 2),
        (0, 2, 3),
        (3, 2, 4),
        (3, 4, 5),
        (1, 6, 7),
        (1, 7, 2),
    ]
    monkeypatch.setattr(
        footprints_service, "_mesh_verts_faces", lambda index, element: (verts, faces)
    )

    fp = footprints_service._furniture_footprint({}, f, desk, [])
    assert fp is not None
    assert fp.method == "ifc_mesh_xy_outline"
    exterior = [(p.x, p.y) for p in fp.polygon]
    # Inner corner of the L near (2,2) on the outline; convex hull would fill (4,4).
    assert footprints_service._point_in_ring(1.0, 4.0, exterior)
    assert footprints_service._point_in_ring(4.0, 1.0, exterior)
    assert not footprints_service._point_in_ring(4.0, 4.0, exterior)


def test_furniture_thin_desk_top_survives_same_z_bucket(tmp_path, monkeypatch):
    """Desk top + underside ~2 cm apart must still yield the worksurface.

    Trapelo Floor 1/3 Abak desks vanished on the plan when top and underside
    rounded into one 0.1 m Z bucket and edge-counting cancelled every plan
    edge; Floor 2 only looked right because its absolute Z straddled the
    rounding boundary. Privacy-screen cubicles elsewhere must still keep the
    chair well empty (no full-mesh hull).
    """
    ifc_path = tmp_path / "thin_desk.ifc"
    f = ifcopenshell.file(schema="IFC4")
    project = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcProject", name="T")
    ifcopenshell.api.run("unit.assign_unit", f, length={"is_metric": True, "raw": "METERS"})
    site = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcSite", name="S")
    building = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuilding", name="B")
    storey = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcBuildingStorey", name="L1"
    )
    storey.Elevation = 0.0
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=project, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=site, products=[building])
    ifcopenshell.api.run(
        "aggregate.assign_object", f, relating_object=building, products=[storey]
    )
    desk = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcFurnishingElement", name="ThinDesk"
    )
    ifcopenshell.api.run(
        "spatial.assign_container", f, relating_structure=storey, products=[desk]
    )
    f.write(str(ifc_path))

    # Top at z=0.75, underside at z=0.73 — same decimetre bucket (0.8).
    # Both wind with +Z so a sign-only split cannot save them either.
    verts = [
        (0.0, 0.0, 0.75),
        (2.0, 0.0, 0.75),
        (2.0, 1.0, 0.75),
        (0.0, 1.0, 0.75),
        (0.0, 0.0, 0.73),
        (2.0, 0.0, 0.73),
        (2.0, 1.0, 0.73),
        (0.0, 1.0, 0.73),
    ]
    faces = [
        (0, 1, 2),
        (0, 2, 3),
        (4, 5, 6),
        (4, 6, 7),
    ]
    monkeypatch.setattr(
        footprints_service, "_mesh_verts_faces", lambda index, element: (verts, faces)
    )

    from app.schemas.footprints import StoreyFootprintMeta

    storeys = [StoreyFootprintMeta(global_id=storey.GlobalId, name="L1", elevation=0.0)]
    fp = footprints_service._furniture_footprint({}, f, desk, storeys)
    assert fp is not None
    rings = [(fp.polygon, fp.holes)] + [(part, []) for part in fp.parts]
    total = 0.0
    for exterior, _holes in rings:
        poly = [(p.x, p.y) for p in exterior]
        total += abs(footprints_service._signed_area(poly))
    assert total > 1.5, f"desk worksurface missing after Z-bucket cancel, area={total:.3f}"
    assert footprints_service._point_in_ring(1.0, 0.5, [(p.x, p.y) for p in fp.polygon]) or any(
        footprints_service._point_in_ring(1.0, 0.5, [(p.x, p.y) for p in part])
        for part in fp.parts
    )


def test_furniture_cubicle_screens_keep_true_occupancy(tmp_path, monkeypatch):
    """Desk top + a separate privacy-screen cap must both draw. Convex hull
    of all mesh XY would fill the chair well at (1, 1.4); true occupancy
    must not."""
    ifc_path = tmp_path / "cubicle.ifc"
    f = ifcopenshell.file(schema="IFC4")
    project = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcProject", name="T")
    ifcopenshell.api.run("unit.assign_unit", f, length={"is_metric": True, "raw": "METERS"})
    site = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcSite", name="S")
    building = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuilding", name="B")
    storey = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcBuildingStorey", name="L1"
    )
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=project, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=site, products=[building])
    ifcopenshell.api.run(
        "aggregate.assign_object", f, relating_object=building, products=[storey]
    )
    desk = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcFurnishingElement", name="Cubicle"
    )
    ifcopenshell.api.run(
        "spatial.assign_container", f, relating_structure=storey, products=[desk]
    )
    f.write(str(ifc_path))

    # Horizontal desk 0..2 x 0..1, plus a disjoint screen cap at x=2..2.1, y=0..1.5.
    verts = [
        (0.0, 0.0, 0.0),
        (2.0, 0.0, 0.0),
        (2.0, 1.0, 0.0),
        (0.0, 1.0, 0.0),
        (2.0, 0.0, 1.2),
        (2.1, 0.0, 1.2),
        (2.1, 1.5, 1.2),
        (2.0, 1.5, 1.2),
    ]
    faces = [
        (0, 1, 2),
        (0, 2, 3),
        (4, 5, 6),
        (4, 6, 7),
    ]
    monkeypatch.setattr(
        footprints_service, "_mesh_verts_faces", lambda index, element: (verts, faces)
    )

    fp = footprints_service._furniture_footprint({}, f, desk, [])
    assert fp is not None
    assert fp.method == "ifc_mesh_xy_outline"

    def in_furniture(x: float, y: float) -> bool:
        if footprints_service._point_in_ring(x, y, [(p.x, p.y) for p in fp.polygon]):
            for hole in fp.holes:
                if footprints_service._point_in_ring(x, y, [(p.x, p.y) for p in hole]):
                    return False
            return True
        for part in fp.parts:
            if footprints_service._point_in_ring(x, y, [(p.x, p.y) for p in part]):
                return True
        return False

    assert in_furniture(1.0, 0.5)
    assert in_furniture(2.05, 1.4)
    assert not in_furniture(1.0, 1.4)


def test_furniture_with_no_geometry_at_all_warns_and_is_dropped(tmp_path, caplog):
    """A furniture item with neither mesh geometry nor a resolvable placement
    (both waterfall stages fail) must be told apart from a deliberately-tiny
    measured item: it's dropped from the obstacle set either way (routing
    can't avoid geometry it doesn't have), but this case is a real IFC
    extraction failure and has to say so loudly, not vanish into a
    logger.debug call nobody enables — see the ingest performance/furniture
    -avoidance investigation on the navmesh-pathfinding branch, 2026-09-22."""
    ifc_path = tmp_path / "furniture_no_geometry.ifc"
    f = ifcopenshell.file(schema="IFC4")
    project = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcProject", name="T")
    ifcopenshell.api.run("unit.assign_unit", f, length={"is_metric": True, "raw": "METERS"})
    site = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcSite", name="S")
    building = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuilding", name="B")
    storey = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcBuildingStorey", name="L1"
    )
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=project, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=site, products=[building])
    ifcopenshell.api.run(
        "aggregate.assign_object", f, relating_object=building, products=[storey]
    )

    # Deliberately no Representation and no ObjectPlacement assigned — neither
    # extraction stage in _hull_or_bbox_footprint has anything to work with.
    ghost_chair = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcFurnishingElement", name="GhostChair"
    )
    ifcopenshell.api.run(
        "spatial.assign_container", f, relating_structure=storey, products=[ghost_chair]
    )

    f.write(str(ifc_path))

    with caplog.at_level("WARNING", logger="app.services.footprints"):
        doc = footprints_service.build_footprints("test-ghost-furniture", str(ifc_path))

    assert not any(ff.global_id == ghost_chair.GlobalId for ff in doc.furniture)
    assert any(
        "no extractable footprint" in record.message and ghost_chair.GlobalId in record.message
        for record in caplog.records
    )


def test_overlaps_walk_band_basic():
    # Floor at 0: band is [0.15, 2.10]
    assert footprints_service._overlaps_walk_band(0.0, 0.8, 0.0)
    assert footprints_service._overlaps_walk_band(1.0, 1.5, 0.0)
    assert not footprints_service._overlaps_walk_band(2.5, 2.8, 0.0)  # ceiling
    # Floor at 3.0: band [3.15, 5.10] — L1 ceiling light must not count as L2 desk
    assert not footprints_service._overlaps_walk_band(2.6, 2.9, 3.0)
    assert footprints_service._overlaps_walk_band(3.0, 3.9, 3.0)


def test_furniture_walk_band_drops_ceiling_keeps_desk(tmp_path, monkeypatch):
    """Ceiling fixtures (Z above walk band) are dropped; floor desks kept.

    Mirrors Trapelo: an L1 ceiling light whose Z is nearer L2 elevation used
    to land on the upper plan via nearest-storey / containment — walk-band
    filter removes it from furniture obstacles entirely.
    """
    from app.schemas.footprints import StoreyFootprintMeta

    ifc_path = tmp_path / "walk_band_furniture.ifc"
    f = ifcopenshell.file(schema="IFC4")
    project = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcProject", name="T")
    ifcopenshell.api.run("unit.assign_unit", f, length={"is_metric": True, "raw": "METERS"})
    site = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcSite", name="S")
    building = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuilding", name="B")
    storey_l1 = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcBuildingStorey", name="L1"
    )
    storey_l2 = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcBuildingStorey", name="L2"
    )
    storey_l1.Elevation = 0.0
    storey_l2.Elevation = 3.0
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=project, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=site, products=[building])
    ifcopenshell.api.run(
        "aggregate.assign_object", f, relating_object=building, products=[storey_l1, storey_l2]
    )

    desk = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcFurnishingElement", name="Desk"
    )
    light = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcFurnishingElement", name="CeilingLight"
    )
    # Mis-tag the light onto L2 (Trapelo-style); desk correctly on L1.
    ifcopenshell.api.run(
        "spatial.assign_container", f, relating_structure=storey_l1, products=[desk]
    )
    ifcopenshell.api.run(
        "spatial.assign_container", f, relating_structure=storey_l2, products=[light]
    )
    f.write(str(ifc_path))

    storeys = [
        StoreyFootprintMeta(global_id=storey_l1.GlobalId, name="L1", elevation=0.0),
        StoreyFootprintMeta(global_id=storey_l2.GlobalId, name="L2", elevation=3.0),
    ]

    desk_verts = [
        (0.0, 0.0, 0.0),
        (1.2, 0.0, 0.0),
        (1.2, 0.7, 0.0),
        (0.0, 0.7, 0.0),
        (0.0, 0.0, 0.75),
        (1.2, 0.0, 0.75),
        (1.2, 0.7, 0.75),
        (0.0, 0.7, 0.75),
    ]
    light_verts = [
        (0.0, 0.0, 2.7),
        (0.4, 0.0, 2.7),
        (0.4, 0.4, 2.7),
        (0.0, 0.4, 2.7),
        (0.0, 0.0, 2.85),
        (0.4, 0.0, 2.85),
        (0.4, 0.4, 2.85),
        (0.0, 0.4, 2.85),
    ]
    faces = [
        (0, 1, 2),
        (0, 2, 3),
        (4, 5, 6),
        (4, 6, 7),
    ]

    def fake_mesh(_index, element):
        if element is desk:
            return desk_verts, faces
        if element is light:
            return light_verts, faces
        return [], []

    monkeypatch.setattr(footprints_service, "_mesh_verts_faces", fake_mesh)

    assert footprints_service._furniture_footprint({}, f, desk, storeys) is not None
    assert footprints_service._furniture_footprint({}, f, light, storeys) is None


def test_door_operation_type_extracted_when_set(tmp_path):
    """IfcDoor.OperationType passes through untouched; unset/NOTDEFINED stays None."""
    ifc_path = tmp_path / "door_ops.ifc"
    f = ifcopenshell.file(schema="IFC4")
    project = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcProject", name="T")
    ifcopenshell.api.run("unit.assign_unit", f, length={"is_metric": True, "raw": "METERS"})
    site = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcSite", name="S")
    building = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuilding", name="B")
    storey = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcBuildingStorey", name="L1"
    )
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=project, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=site, products=[building])
    ifcopenshell.api.run(
        "aggregate.assign_object", f, relating_object=building, products=[storey]
    )

    swing = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcDoor", name="Swing")
    sliding = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcDoor", name="Sliding")
    unset = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcDoor", name="Unset")
    notdefined = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcDoor", name="NotDefined"
    )
    swing.OperationType = "SINGLE_SWING_LEFT"
    sliding.OperationType = "SLIDING_TO_RIGHT"
    notdefined.OperationType = "NOTDEFINED"
    ifcopenshell.api.run(
        "spatial.assign_container",
        f,
        relating_structure=storey,
        products=[swing, sliding, unset, notdefined],
    )
    for i, door in enumerate([swing, sliding, unset, notdefined]):
        ifcopenshell.api.run(
            "geometry.edit_object_placement",
            f,
            product=door,
            matrix=[[1, 0, 0, float(i)], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]],
            is_si=True,
        )

    f.write(str(ifc_path))
    doc = footprints_service.build_footprints("door-ops-model", str(ifc_path))
    by_name = {d.name: d for d in doc.doors}
    assert by_name["Swing"].operation_type == "SINGLE_SWING_LEFT"
    assert by_name["Sliding"].operation_type == "SLIDING_TO_RIGHT"
    assert by_name["Unset"].operation_type is None
    assert by_name["NotDefined"].operation_type is None


def test_storey_elevation_millimetres_converted_to_metres(tmp_path):
    """A millimetre file's storey height is the placement Z, converted to metres.

    Elevation is not the source. A placement at 3 m wins over Elevation 0.
    """
    ifc_path = tmp_path / "mm_units.ifc"
    f = ifcopenshell.file(schema="IFC4")
    project = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcProject", name="T")
    ifcopenshell.api.run(
        "unit.assign_unit", f, length={"is_metric": True, "raw": "MILLIMETERS"}
    )
    site = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcSite", name="S")
    building = ifcopenshell.api.run("root.create_entity", f, ifc_class="IfcBuilding", name="B")
    storey = ifcopenshell.api.run(
        "root.create_entity", f, ifc_class="IfcBuildingStorey", name="L1"
    )
    storey.Elevation = 0.0
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=project, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", f, relating_object=site, products=[building])
    ifcopenshell.api.run(
        "aggregate.assign_object", f, relating_object=building, products=[storey]
    )
    ifcopenshell.api.run(
        "geometry.edit_object_placement",
        f,
        product=storey,
        matrix=[[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 3], [0, 0, 0, 1]],
        is_si=True,
    )
    f.write(str(ifc_path))

    doc = footprints_service.build_footprints("mm-model", str(ifc_path))
    assert len(doc.storeys) == 1
    assert doc.storeys[0].elevation == pytest.approx(3.0)


def test_outline_from_extruded_box_uses_horizontal_faces():
    """Closed prism: all-face projection has no boundary edges; floor faces still outline."""
    # Unit box 0..2 x 0..3 x 0..1
    verts = [
        (0.0, 0.0, 0.0),
        (2.0, 0.0, 0.0),
        (2.0, 3.0, 0.0),
        (0.0, 3.0, 0.0),
        (0.0, 0.0, 1.0),
        (2.0, 0.0, 1.0),
        (2.0, 3.0, 1.0),
        (0.0, 3.0, 1.0),
    ]
    faces = [
        # bottom
        (0, 1, 2),
        (0, 2, 3),
        # top
        (4, 6, 5),
        (4, 7, 6),
        # sides
        (0, 1, 5),
        (0, 5, 4),
        (1, 2, 6),
        (1, 6, 5),
        (2, 3, 7),
        (2, 7, 6),
        (3, 0, 4),
        (3, 4, 7),
    ]
    assert footprints_service._boundary_edges_xy(verts, faces) == []
    outlined = footprints_service.outline_from_mesh_xy(verts, faces)
    assert outlined is not None
    exterior, holes = outlined
    assert holes == []
    xs = [p[0] for p in exterior]
    ys = [p[1] for p in exterior]
    assert min(xs) == pytest.approx(0.0)
    assert max(xs) == pytest.approx(2.0)
    assert min(ys) == pytest.approx(0.0)
    assert max(ys) == pytest.approx(3.0)


def test_outline_preserves_l_shape_concavity():
    """Two-box L mesh must keep the indent (not fill like a convex hull)."""
    # Vertical bar (0,0)-(2,0)-(2,6)-(0,6) + horizontal (2,0)-(6,0)-(6,2)-(2,2)
    verts = [
        (0.0, 0.0, 0.0),
        (2.0, 0.0, 0.0),
        (2.0, 2.0, 0.0),
        (0.0, 2.0, 0.0),
        (2.0, 6.0, 0.0),
        (0.0, 6.0, 0.0),
        (6.0, 0.0, 0.0),
        (6.0, 2.0, 0.0),
    ]
    # indices into verts
    faces = [
        (0, 1, 2),
        (0, 2, 3),
        (3, 2, 4),
        (3, 4, 5),
        (1, 6, 7),
        (1, 7, 2),
    ]
    outlined = footprints_service.outline_from_mesh_xy(verts, faces)
    assert outlined is not None
    exterior, holes = outlined
    assert holes == []
    # Inner corner of the L near (2,2) should be on the outline (concave).
    assert any(abs(p[0] - 2.0) < 0.15 and abs(p[1] - 2.0) < 0.15 for p in exterior)
    # Point in the missing corner of the bounding box must be outside.
    assert not footprints_service._point_in_ring(4.0, 4.0, exterior)


def test_outline_extracts_inner_hole():
    """Square with square courtyard: outer + one hole."""
    # Outer 0..6, hole 2..4 — triangulate as a frame (8 triangles).
    verts = [
        (0.0, 0.0, 0.0),
        (6.0, 0.0, 0.0),
        (6.0, 6.0, 0.0),
        (0.0, 6.0, 0.0),
        (2.0, 2.0, 0.0),
        (4.0, 2.0, 0.0),
        (4.0, 4.0, 0.0),
        (2.0, 4.0, 0.0),
    ]
    faces = [
        # bottom strip
        (0, 1, 5),
        (0, 5, 4),
        # right strip
        (1, 2, 6),
        (1, 6, 5),
        # top strip
        (2, 3, 7),
        (2, 7, 6),
        # left strip
        (3, 0, 4),
        (3, 4, 7),
    ]
    outlined = footprints_service.outline_from_mesh_xy(verts, faces)
    assert outlined is not None
    exterior, holes = outlined
    assert len(holes) == 1
    assert footprints_service._point_in_ring(3.0, 3.0, holes[0])
    assert footprints_service._point_in_ring(3.0, 3.0, exterior)
    assert footprints_service._point_in_ring(1.0, 1.0, exterior)
    assert not footprints_service._point_in_ring(1.0, 3.0, holes[0])
    assert footprints_service._point_in_ring(1.0, 3.0, exterior)
