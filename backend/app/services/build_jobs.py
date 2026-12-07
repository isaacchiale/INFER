"""
Background footprint / graph builds for large models.

Browser ``fetch`` drops a silent multi-minute POST (``Failed to fetch``) even
when the worker is still healthy. Callers kick off a daemon thread here, then
poll GET until the derived file appears (or this module records an error).
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

from app.config import Settings, get_settings
from app.services import extract as extract_service
from app.services import footprints as footprints_service
from app.services import graph as graph_service
from app.services import graph_geometry
from app.services import graph_topologic
from app.services import indoorgml as indoorgml_service
from app.services import storage

logger = logging.getLogger(__name__)


@dataclass
class JobState:
    status: str  # "running" | "done" | "error"
    error: str | None = None


_lock = threading.Lock()
_jobs: dict[str, JobState] = {}


def _key(kind: str, model_id: str, variant: str = "") -> str:
    return f"{kind}:{model_id}:{variant}" if variant else f"{kind}:{model_id}"


def get_job(kind: str, model_id: str, variant: str = "") -> JobState | None:
    with _lock:
        st = _jobs.get(_key(kind, model_id, variant))
        return JobState(st.status, st.error) if st else None


def _set(key: str, status: str, error: str | None = None) -> None:
    with _lock:
        _jobs[key] = JobState(status, error)


def _begin(key: str) -> bool:
    """Mark running if idle; return False if already running."""
    with _lock:
        cur = _jobs.get(key)
        if cur is not None and cur.status == "running":
            return False
        _jobs[key] = JobState("running")
        return True


def start_rebuild(model_id: str, settings: Settings | None = None) -> JobState:
    """Re-run extract, footprints, and the geometry graph from the cached source file."""
    settings = settings or get_settings()
    key = _key("rebuild", model_id)
    if not _begin(key):
        return get_job("rebuild", model_id) or JobState("running")

    def work() -> None:
        try:
            _rebuild_derived(settings, model_id)
            _set(key, "done")
            logger.info("background rebuild done for %s", model_id)
        except Exception as exc:  # noqa: BLE001
            logger.exception("background rebuild failed for %s", model_id)
            _set(key, "error", str(exc))

    threading.Thread(target=work, name=f"rebuild-{model_id[:8]}", daemon=True).start()
    return JobState("running")


def rebuild_derived(model_id: str, settings: Settings | None = None) -> None:
    """Synchronous rebuild. Used by the request thread and by tests."""
    _rebuild_derived(settings or get_settings(), model_id)


def _rebuild_derived(settings: Settings, model_id: str) -> None:
    meta = storage.read_meta(settings, model_id)
    path = storage.source_path(settings, model_id, meta.source_format)
    if not path.is_file():
        raise FileNotFoundError(f"Source file missing for {model_id}")

    if meta.source_format == "indoorgml":
        entities, footprints, graph = indoorgml_service.parse_indoorgml(model_id, str(path))
        graph = graph.model_copy(update={"variant": "geometry"})
        storage.save_entities(settings, entities)
        storage.save_footprints(settings, footprints)
        storage.save_graph(settings, graph, "geometry")
        storage.update_extract_status(settings, model_id, "ready")
        return

    try:
        entities = extract_service.extract_entities(model_id, str(path))
        storage.save_entities(settings, entities)
        storage.update_extract_status(settings, model_id, "ready")
    except Exception:
        storage.update_extract_status(settings, model_id, "failed")
        raise

    footprints = footprints_service.build_footprints(model_id, str(path))
    storage.save_footprints(settings, footprints)
    ifc_graph = graph_service.build_connectivity_graph(model_id, str(path))
    storage.save_graph(settings, ifc_graph, "ifc")
    geometry = graph_geometry.build_geometry_graph(ifc_graph, footprints)
    storage.save_graph(settings, geometry, "geometry")
    storage.write_geometry_heal_stamp(
        settings, model_id, graph_geometry.GEOMETRY_HEAL_REVISION, []
    )


def start_footprints_build(model_id: str, settings: Settings | None = None) -> JobState:
    settings = settings or get_settings()
    key = _key("footprints", model_id)
    if not _begin(key):
        return get_job("footprints", model_id) or JobState("running")

    def work() -> None:
        try:
            meta = storage.read_meta(settings, model_id)
            path = storage.source_path(settings, model_id, meta.source_format)
            if meta.source_format == "indoorgml":
                _entities, doc, _graph = indoorgml_service.parse_indoorgml(model_id, str(path))
            else:
                doc = footprints_service.build_footprints(model_id, str(path))
            storage.save_footprints(settings, doc)
            _set(key, "done")
            logger.info("background footprints done for %s", model_id)
        except Exception as exc:  # noqa: BLE001
            logger.exception("background footprints failed for %s", model_id)
            _set(key, "error", str(exc))

    threading.Thread(target=work, name=f"fp-{model_id[:8]}", daemon=True).start()
    return JobState("running")


def start_graph_build(
    model_id: str, variant: str, settings: Settings | None = None
) -> JobState:
    settings = settings or get_settings()
    key = _key("graph", model_id, variant)
    if not _begin(key):
        return get_job("graph", model_id, variant) or JobState("running")

    def work() -> None:
        try:
            meta = storage.read_meta(settings, model_id)
            path = storage.source_path(settings, model_id, meta.source_format)
            if meta.source_format == "indoorgml":
                _entities, doc, graph = indoorgml_service.parse_indoorgml(model_id, str(path))
                graph = graph.model_copy(update={"variant": variant})
                storage.save_footprints(settings, doc)
                storage.save_graph(settings, graph, variant)
            elif variant == "ifc":
                graph = graph_service.build_connectivity_graph(model_id, str(path))
                storage.save_graph(settings, graph, "ifc")
            elif variant == "geometry":
                try:
                    ifc_graph = storage.read_graph(settings, model_id, "ifc")
                except storage.ModelNotFoundError:
                    ifc_graph = graph_service.build_connectivity_graph(model_id, str(path))
                    storage.save_graph(settings, ifc_graph, "ifc")
                try:
                    footprints = storage.read_footprints(settings, model_id)
                except storage.ModelNotFoundError:
                    footprints = footprints_service.build_footprints(model_id, str(path))
                    storage.save_footprints(settings, footprints)
                graph = graph_geometry.build_geometry_graph(ifc_graph, footprints)
                storage.save_graph(settings, graph, "geometry")
                storage.write_geometry_heal_stamp(
                    settings, model_id, graph_geometry.GEOMETRY_HEAL_REVISION, []
                )
            else:
                try:
                    ifc_graph = storage.read_graph(settings, model_id, "ifc")
                except storage.ModelNotFoundError:
                    ifc_graph = graph_service.build_connectivity_graph(model_id, str(path))
                    storage.save_graph(settings, ifc_graph, "ifc")
                graph = graph_topologic.build_topologic_graph(
                    model_id, str(path), ifc_graph
                )
                storage.save_graph(settings, graph, "topologic")
            _set(key, "done")
            logger.info("background graph (%s) done for %s", variant, model_id)
        except Exception as exc:  # noqa: BLE001
            logger.exception("background graph (%s) failed for %s", variant, model_id)
            _set(key, "error", str(exc))

    threading.Thread(
        target=work, name=f"graph-{variant}-{model_id[:8]}", daemon=True
    ).start()
    return JobState("running")
