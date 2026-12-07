from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from app.config import get_settings
from app.schemas.entities import EntitiesExtract, ModelMetadata
from app.schemas.footprints import FootprintsDocument
from app.schemas.graph import ConnectivityGraph, GraphLiveCancel, GraphLiveRequest, GraphVariant
from app.services import build_jobs
from app.services import extract as extract_service
from app.services import footprints as footprints_service
from app.services import graph as graph_service
from app.services import graph_geometry
from app.services import graph_topologic
from app.services import indoorgml as indoorgml_service
from app.services import storage


class BuildJobStatus(BaseModel):
    status: str  # running | done | error | idle
    error: str | None = None

router = APIRouter(prefix="/models", tags=["models"])

_VARIANT_DETAIL = {
    "ifc": "Graph not found. Run POST /models/{id}/graph?variant=ifc first.",
    "geometry": "Geometry graph not found. Run POST /models/{id}/graph?variant=geometry first.",
    "topologic": "Topologic graph not found. Run POST /models/{id}/graph?variant=topologic first.",
}


def _is_indoorgml(settings, model_id: str) -> bool:
    return storage.read_meta(settings, model_id).source_format == "indoorgml"


@router.post("", response_model=ModelMetadata, status_code=201)
async def upload_model(
    file: UploadFile = File(...),
    force: bool = Query(
        False,
        description=(
            "Always create a new model_id. Default reuses a prior upload of the "
            "same file bytes when footprints + geometry graph already exist."
        ),
    ),
) -> ModelMetadata:
    settings = get_settings()
    try:
        return await storage.save_upload(settings, file, force=force)
    except storage.InvalidIfcUploadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("", response_model=list[ModelMetadata])
def list_models() -> list[ModelMetadata]:
    """Library dropdown: complete derived sets only, deduped by file identity."""
    return storage.list_complete_models(get_settings())


@router.get("/{model_id}", response_model=ModelMetadata)
def get_model(model_id: str) -> ModelMetadata:
    settings = get_settings()
    try:
        return storage.read_meta(settings, model_id)
    except storage.ModelNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Model not found") from exc


@router.delete("/{model_id}")
def delete_model(model_id: str) -> dict[str, list[str]]:
    """Delete this model (and duplicate uploads of the same file)."""
    settings = get_settings()
    try:
        removed = storage.delete_model(settings, model_id, purge_duplicates=True)
    except storage.ModelNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Model not found") from exc
    return {"removed": removed}


@router.get("/{model_id}/source")
def get_model_source(model_id: str) -> FileResponse:
    """Raw IFC / IndoorGML bytes for reloading the 3D viewer from cache."""
    settings = get_settings()
    try:
        meta = storage.read_meta(settings, model_id)
    except storage.ModelNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Model not found") from exc
    path = storage.source_path(settings, model_id, meta.source_format)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Source file missing")
    return FileResponse(
        path,
        filename=meta.original_filename,
        media_type="application/octet-stream",
    )


@router.post("/{model_id}/rebuild")
def rebuild_model(
    model_id: str,
    background: bool = Query(
        True,
        description=(
            "Re-extract entities, footprints, and the geometry graph from the "
            "cached source file. Background returns 202; poll "
            "GET /rebuild/build-status."
        ),
    ),
):
    """Re-run the ingest pipeline without re-uploading the IFC."""
    settings = get_settings()
    try:
        meta = storage.read_meta(settings, model_id)
    except storage.ModelNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Model not found") from exc
    path = storage.source_path(settings, model_id, meta.source_format)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Source file missing")

    if background:
        build_jobs.start_rebuild(model_id, settings)
        return JSONResponse(
            status_code=202,
            content={"status": "building", "model_id": model_id},
        )

    try:
        build_jobs.rebuild_derived(model_id, settings)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Rebuild failed: {exc}") from exc
    return {"status": "done", "model_id": model_id}


@router.get("/{model_id}/rebuild/build-status", response_model=BuildJobStatus)
def rebuild_build_status(model_id: str) -> BuildJobStatus:
    settings = get_settings()
    try:
        storage.read_meta(settings, model_id)
    except storage.ModelNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Model not found") from exc
    job = build_jobs.get_job("rebuild", model_id)
    if job is None:
        return BuildJobStatus(status="idle")
    return BuildJobStatus(status=job.status, error=job.error)


@router.post("/{model_id}/extract", response_model=EntitiesExtract)
def extract_model(
    model_id: str,
    force: bool = Query(
        False,
        description="Re-run extraction even when entities.json already exists.",
    ),
) -> EntitiesExtract:
    settings = get_settings()
    try:
        meta = storage.read_meta(settings, model_id)
    except storage.ModelNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Model not found") from exc

    if not force:
        try:
            return storage.read_entities(settings, model_id)
        except storage.ModelNotFoundError:
            pass

    path = storage.source_path(settings, model_id, meta.source_format)
    try:
        if meta.source_format == "indoorgml":
            result, _footprints, _graph = indoorgml_service.parse_indoorgml(model_id, str(path))
        else:
            result = extract_service.extract_entities(model_id, str(path))
        storage.save_entities(settings, result)
        storage.update_extract_status(settings, model_id, "ready")
        return result
    except Exception as exc:  # noqa: BLE001 - surface parser failures cleanly
        storage.update_extract_status(settings, model_id, "failed")
        raise HTTPException(
            status_code=500, detail=f"Extraction failed: {exc}"
        ) from exc


@router.get("/{model_id}/entities", response_model=EntitiesExtract)
def get_entities(model_id: str) -> EntitiesExtract:
    settings = get_settings()
    try:
        storage.read_meta(settings, model_id)
    except storage.ModelNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Model not found") from exc

    try:
        return storage.read_entities(settings, model_id)
    except storage.ModelNotFoundError as exc:
        raise HTTPException(
            status_code=404, detail="Extract not found. Run POST /models/{id}/extract first."
        ) from exc


def _ensure_ifc_graph(settings, model_id: str) -> ConnectivityGraph:
    try:
        return storage.read_graph(settings, model_id, "ifc")
    except storage.ModelNotFoundError:
        path = storage.ifc_path(settings, model_id)
        graph = graph_service.build_connectivity_graph(model_id, str(path))
        storage.save_graph(settings, graph, "ifc")
        return graph


def _ensure_footprints(settings, model_id: str) -> FootprintsDocument:
    try:
        return storage.read_footprints(settings, model_id)
    except storage.ModelNotFoundError:
        meta = storage.read_meta(settings, model_id)
        path = storage.source_path(settings, model_id, meta.source_format)
        if meta.source_format == "indoorgml":
            _entities, doc, _graph = indoorgml_service.parse_indoorgml(model_id, str(path))
        else:
            doc = footprints_service.build_footprints(model_id, str(path))
        storage.save_footprints(settings, doc)
        return doc


@router.post("/{model_id}/graph", response_model=None)
def build_graph(
    model_id: str,
    variant: GraphVariant = Query("ifc"),
    force: bool = Query(
        False,
        description="Rebuild even when a derived graph file already exists.",
    ),
    background: bool = Query(
        False,
        description=(
            "Start the build on a worker thread and return 202 immediately. "
            "Poll GET /graph until 200 (or GET /graph/build-status on error). "
            "Avoids browser Failed to fetch on multi-minute silent POSTs."
        ),
    ),
):
    settings = get_settings()
    try:
        meta = storage.read_meta(settings, model_id)
    except storage.ModelNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Model not found") from exc

    if not force:
        try:
            return storage.read_graph(settings, model_id, variant)
        except storage.ModelNotFoundError:
            pass

    if background:
        # Always kick (or join) the worker. Prior errors must be retryable;
        # clients discover failure via GET /graph/build-status while polling.
        build_jobs.start_graph_build(model_id, variant, settings)
        return JSONResponse(
            status_code=202,
            content={
                "status": "building",
                "model_id": model_id,
                "variant": variant,
            },
        )

    path = storage.source_path(settings, model_id, meta.source_format)
    try:
        if meta.source_format == "indoorgml":
            # IndoorGML's State/Transition graph is already explicit and
            # authoritative (see IFC_BASELINE_METHODS) — there's no healing
            # tier to layer on top of it, so every variant just resolves to
            # the same parsed graph, stamped with whichever variant was
            # asked for so the frontend's variant-sync UI still behaves.
            _entities, doc, graph = indoorgml_service.parse_indoorgml(model_id, str(path))
            graph = graph.model_copy(update={"variant": variant})
            storage.save_footprints(settings, doc)
            storage.save_graph(settings, graph, variant)
            return graph

        if variant == "ifc":
            graph = graph_service.build_connectivity_graph(model_id, str(path))
            storage.save_graph(settings, graph, "ifc")
            return graph

        ifc_graph = _ensure_ifc_graph(settings, model_id)

        if variant == "geometry":
            footprints = _ensure_footprints(settings, model_id)
            graph = graph_geometry.build_geometry_graph(ifc_graph, footprints)
            storage.save_graph(settings, graph, "geometry")
            storage.write_geometry_heal_stamp(
                settings, model_id, graph_geometry.GEOMETRY_HEAL_REVISION, []
            )
            return graph

        # topologic
        try:
            graph = graph_topologic.build_topologic_graph(
                model_id, str(path), ifc_graph
            )
        except graph_topologic.TopologicUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        storage.save_graph(settings, graph, "topologic")
        return graph
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=500, detail=f"Graph build failed ({variant}): {exc}"
        ) from exc


@router.get("/{model_id}/graph/build-status", response_model=BuildJobStatus)
def graph_build_status(
    model_id: str,
    variant: GraphVariant = Query("geometry"),
) -> BuildJobStatus:
    settings = get_settings()
    try:
        storage.read_meta(settings, model_id)
    except storage.ModelNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Model not found") from exc
    job = build_jobs.get_job("graph", model_id, variant)
    if job is not None and job.status == "running":
        return BuildJobStatus(status="running")
    try:
        storage.read_graph(settings, model_id, variant)
        return BuildJobStatus(status="done")
    except storage.ModelNotFoundError:
        pass
    if job is None:
        return BuildJobStatus(status="idle")
    return BuildJobStatus(status=job.status, error=job.error)


@router.get("/{model_id}/graph", response_model=ConnectivityGraph)
def get_graph(
    model_id: str,
    variant: GraphVariant = Query("ifc"),
) -> ConnectivityGraph:
    settings = get_settings()
    try:
        storage.read_meta(settings, model_id)
    except storage.ModelNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Model not found") from exc

    try:
        return storage.read_graph(settings, model_id, variant)
    except storage.ModelNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail=_VARIANT_DETAIL.get(variant, "Graph not found."),
        ) from exc


@router.post("/{model_id}/graph/live/cancel", status_code=204)
def cancel_live_geometry_graph(model_id: str, body: GraphLiveCancel) -> None:
    """Drop an in-flight live reheal. The next one with a newer generation runs."""
    graph_geometry.note_live_reheal(model_id, body.client_gen)


@router.post("/{model_id}/graph/live", response_model=ConnectivityGraph)
def live_geometry_graph(
    model_id: str,
    body: GraphLiveRequest,
    variant: GraphVariant = Query("geometry"),
) -> ConnectivityGraph:
    """
    Recalculate geometry healing for the removed rooms.

    A finished result is written to graph.geometry.json. A full rebuild runs
    for a new file and for Re-extract. Reopening a file reads that saved graph.
    """
    if variant != "geometry":
        raise HTTPException(
            status_code=400,
            detail="Live reheal is only available for the geometry variant.",
        )
    # Bump before any disk or heal work so an older reheal stops on its next check.
    graph_geometry.note_live_reheal(model_id, body.client_gen)
    settings = get_settings()
    try:
        meta = storage.read_meta(settings, model_id)
    except storage.ModelNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Model not found") from exc

    if meta.source_format == "indoorgml":
        # Nothing to re-heal: IndoorGML's graph is already explicit, and
        # excluded-node filtering already happens downstream (navmesh
        # build) independent of which graph is loaded — just hand back the
        # same parsed graph rather than running IFC-only reheal logic
        # against it (graph_geometry.reheal_geometry_graph expects IFC-
        # shaped footprints/graph and would fail on this source format).
        path = storage.source_path(settings, model_id, meta.source_format)
        _entities, _footprints, graph = indoorgml_service.parse_indoorgml(model_id, str(path))
        return graph.model_copy(update={"variant": "geometry"})

    excluded = set(body.excluded_node_ids)
    if body.full:
        stamp = storage.read_geometry_heal_stamp(settings, model_id)
        if graph_geometry.geometry_stamp_matches(
            stamp, graph_geometry.GEOMETRY_HEAL_REVISION, excluded
        ):
            try:
                return storage.read_graph(settings, model_id, "geometry")
            except storage.ModelNotFoundError:
                pass

    ifc_graph = _ensure_ifc_graph(settings, model_id)
    footprints = _ensure_footprints(settings, model_id)
    previous: ConnectivityGraph | None
    try:
        previous = storage.read_graph(settings, model_id, "geometry")
    except storage.ModelNotFoundError:
        previous = None

    try:
        healed = graph_geometry.reheal_geometry_graph(
            ifc_graph,
            footprints,
            excluded_node_ids=body.excluded_node_ids,
            focus_node_ids=body.focus_node_ids,
            previous=previous,
            client_gen=body.client_gen,
            full=body.full,
        )
    except graph_geometry.RehealSuperseded:
        raise HTTPException(status_code=409, detail="Superseded by a newer geometry reheal")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=500, detail=f"Geometry reheal failed: {exc}"
        ) from exc

    try:
        graph_geometry.assert_live_current(model_id, body.client_gen)
    except graph_geometry.RehealSuperseded:
        raise HTTPException(status_code=409, detail="Superseded by a newer geometry reheal")
    storage.save_graph(settings, healed, "geometry")
    # A one-floor reheal must not stamp the whole file as current, or the
    # next open would skip the remaining floors.
    if body.full:
        revision = graph_geometry.GEOMETRY_HEAL_REVISION
    else:
        previous_stamp = storage.read_geometry_heal_stamp(settings, model_id)
        raw_revision = previous_stamp.get("revision") if previous_stamp else 0
        revision = raw_revision if isinstance(raw_revision, int) else 0
    storage.write_geometry_heal_stamp(settings, model_id, revision, sorted(excluded))
    return healed


@router.post("/{model_id}/footprints", response_model=None)
def build_footprints(
    model_id: str,
    force: bool = Query(
        False,
        description="Rebuild even when footprints.json already exists.",
    ),
    background: bool = Query(
        False,
        description=(
            "Start the build on a worker thread and return 202 immediately. "
            "Poll GET /footprints until 200 (or GET /footprints/build-status)."
        ),
    ),
):
    settings = get_settings()
    try:
        meta = storage.read_meta(settings, model_id)
    except storage.ModelNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Model not found") from exc

    if not force:
        try:
            return storage.read_footprints(settings, model_id)
        except storage.ModelNotFoundError:
            pass

    if background:
        # Always kick (or join) the worker. Prior errors must be retryable;
        # clients discover failure via GET /footprints/build-status while polling.
        build_jobs.start_footprints_build(model_id, settings)
        return JSONResponse(
            status_code=202,
            content={"status": "building", "model_id": model_id},
        )

    path = storage.source_path(settings, model_id, meta.source_format)
    try:
        if meta.source_format == "indoorgml":
            _entities, doc, _graph = indoorgml_service.parse_indoorgml(model_id, str(path))
        else:
            doc = footprints_service.build_footprints(model_id, str(path))
        storage.save_footprints(settings, doc)
        return doc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=500, detail=f"Footprints build failed: {exc}"
        ) from exc


@router.get("/{model_id}/footprints/build-status", response_model=BuildJobStatus)
def footprints_build_status(model_id: str) -> BuildJobStatus:
    settings = get_settings()
    try:
        storage.read_meta(settings, model_id)
    except storage.ModelNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Model not found") from exc
    job = build_jobs.get_job("footprints", model_id)
    if job is not None and job.status == "running":
        return BuildJobStatus(status="running")
    try:
        storage.read_footprints(settings, model_id)
        return BuildJobStatus(status="done")
    except storage.ModelNotFoundError:
        pass
    if job is None:
        return BuildJobStatus(status="idle")
    return BuildJobStatus(status=job.status, error=job.error)


@router.get("/{model_id}/footprints", response_model=FootprintsDocument)
def get_footprints(model_id: str) -> FootprintsDocument:
    settings = get_settings()
    try:
        storage.read_meta(settings, model_id)
    except storage.ModelNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Model not found") from exc

    try:
        return storage.read_footprints(settings, model_id)
    except storage.ModelNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail="Footprints not found. Run POST /models/{id}/footprints first.",
        ) from exc
