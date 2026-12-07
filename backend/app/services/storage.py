from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from fastapi import UploadFile

from app.config import Settings
from app.schemas.entities import EntitiesExtract, ModelMetadata
from app.schemas.graph import ConnectivityGraph
from app.schemas.footprints import FootprintsDocument

ALLOWED_EXTENSIONS = {".ifc", ".ifczip", ".gml", ".indoorgml"}
INDOORGML_EXTENSIONS = {".gml", ".indoorgml"}


class ModelNotFoundError(Exception):
    pass


class InvalidIfcUploadError(Exception):
    pass


def _models_root(settings: Settings) -> Path:
    return settings.data_path / "models"


def _derived_root(settings: Settings) -> Path:
    return settings.data_path / "derived"


def model_dir(settings: Settings, model_id: str) -> Path:
    return _models_root(settings) / model_id


def ifc_path(settings: Settings, model_id: str) -> Path:
    return model_dir(settings, model_id) / "model.ifc"


def indoorgml_path(settings: Settings, model_id: str) -> Path:
    return model_dir(settings, model_id) / "model.indoorgml"


def source_path(settings: Settings, model_id: str, source_format: str) -> Path:
    """The stored source file for whichever format this model was uploaded
    as — every downstream service resolves its own input through this
    rather than assuming `ifc_path()`."""
    return (
        indoorgml_path(settings, model_id)
        if source_format == "indoorgml"
        else ifc_path(settings, model_id)
    )


def meta_path(settings: Settings, model_id: str) -> Path:
    return model_dir(settings, model_id) / "meta.json"


def entities_path(settings: Settings, model_id: str) -> Path:
    return _derived_root(settings) / model_id / "entities.json"


def graph_path(settings: Settings, model_id: str, variant: str = "ifc") -> Path:
    """IFC baseline stays at graph.json; other variants use graph.<variant>.json."""
    if variant == "ifc":
        return _derived_root(settings) / model_id / "graph.json"
    return _derived_root(settings) / model_id / f"graph.{variant}.json"


def footprints_path(settings: Settings, model_id: str) -> Path:
    return _derived_root(settings) / model_id / "footprints.json"


def _write_meta(path: Path, meta: ModelMetadata) -> None:
    path.write_text(meta.model_dump_json(indent=2), encoding="utf-8")


def read_meta(settings: Settings, model_id: str) -> ModelMetadata:
    path = meta_path(settings, model_id)
    if not path.is_file():
        raise ModelNotFoundError(model_id)
    return ModelMetadata.model_validate_json(path.read_text(encoding="utf-8"))


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _derived_ready(settings: Settings, model_id: str) -> bool:
    """True when ingest's expensive artifacts are already on disk."""
    # Existence-only — avoid parsing multi‑MB JSON just to list the library.
    return (
        entities_path(settings, model_id).is_file()
        and footprints_path(settings, model_id).is_file()
        and graph_path(settings, model_id, "ifc").is_file()
        and graph_path(settings, model_id, "geometry").is_file()
    )


def _library_identity(meta: ModelMetadata) -> str:
    """Dedupe key for the model library dropdown.

    Prefer content hash when known; otherwise filename+size (cheap, no
    re-hash of 180 MB IFCs across hundreds of duplicate upload folders).
    """
    if meta.content_sha256:
        return f"sha:{meta.content_sha256}"
    return f"name:{meta.original_filename.lower()}|{meta.size_bytes}"


def list_complete_models(settings: Settings) -> list[ModelMetadata]:
    """Complete derived sets only, one entry per unique file content/name+size."""
    root = _models_root(settings)
    if not root.is_dir():
        return []
    best: dict[str, ModelMetadata] = {}
    for child in root.iterdir():
        if not child.is_dir():
            continue
        try:
            meta = read_meta(settings, child.name)
        except ModelNotFoundError:
            continue
        if not _derived_ready(settings, meta.model_id):
            continue
        if not source_path(settings, meta.model_id, meta.source_format).is_file():
            continue
        key = _library_identity(meta)
        prev = best.get(key)
        if prev is None or meta.created_at >= prev.created_at:
            best[key] = meta
    return sorted(best.values(), key=lambda m: m.created_at, reverse=True)


def delete_model(
    settings: Settings, model_id: str, *, purge_duplicates: bool = True
) -> list[str]:
    """Remove model + derived. Optionally purge other uploads of the same file."""
    meta = read_meta(settings, model_id)
    targets = {model_id}
    if purge_duplicates:
        key = _library_identity(meta)
        root = _models_root(settings)
        if root.is_dir():
            for child in root.iterdir():
                if not child.is_dir():
                    continue
                try:
                    other = read_meta(settings, child.name)
                except ModelNotFoundError:
                    continue
                if _library_identity(other) == key:
                    targets.add(other.model_id)

    removed: list[str] = []
    for mid in targets:
        shutil.rmtree(model_dir(settings, mid), ignore_errors=True)
        shutil.rmtree(_derived_root(settings) / mid, ignore_errors=True)
        removed.append(mid)
    return removed


def find_reusable_model(
    settings: Settings, content_sha256: str, size_bytes: int
) -> ModelMetadata | None:
    """Return the newest prior upload of these exact bytes with full derived set."""
    root = _models_root(settings)
    if not root.is_dir():
        return None
    matches: list[ModelMetadata] = []
    for child in root.iterdir():
        if not child.is_dir():
            continue
        try:
            meta = read_meta(settings, child.name)
        except ModelNotFoundError:
            continue
        if meta.size_bytes != size_bytes:
            continue
        digest = meta.content_sha256
        if digest is None:
            try:
                src = source_path(settings, meta.model_id, meta.source_format)
                if not src.is_file():
                    continue
                digest = _sha256_file(src)
                meta = meta.model_copy(update={"content_sha256": digest})
                _write_meta(meta_path(settings, meta.model_id), meta)
            except OSError:
                continue
        if digest != content_sha256:
            continue
        if not _derived_ready(settings, meta.model_id):
            continue
        matches.append(meta)
    if not matches:
        return None
    return max(matches, key=lambda m: m.created_at)


async def _stream_upload(
    settings: Settings, upload: UploadFile, destination: Path
) -> tuple[int, str]:
    """Stream to disk in chunks (never buffers the whole file in memory),
    aborting once the configured size cap is exceeded rather than after
    writing an unbounded amount to disk. Returns (size, sha256 hex)."""
    size = 0
    digest = hashlib.sha256()
    with destination.open("wb") as out:
        while True:
            chunk = await upload.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > settings.max_upload_bytes:
                raise InvalidIfcUploadError(
                    f"File exceeds the {settings.max_upload_mb} MB upload limit."
                )
            digest.update(chunk)
            out.write(chunk)
    return size, digest.hexdigest()


async def _save_ifczip_upload(
    settings: Settings, upload: UploadFile, destination: Path
) -> tuple[int, str]:
    """Unzip at upload time so every downstream consumer (extract/footprints/
    graph builders) can keep calling ifcopenshell.open() on the fixed
    `model.ifc` path and get real STEP text — mirrors what
    ifcopenshell.open() does internally for a .ifcZIP path (extract the inner
    .ifc/.ifcXML to a temp dir and open that), just persisted at the model's
    well-known location instead of a throwaway temp dir that vanishes after
    that one open() call."""
    with tempfile.NamedTemporaryFile(suffix=".ifczip", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        await _stream_upload(settings, upload, tmp_path)
        try:
            with zipfile.ZipFile(tmp_path) as zf:
                inner = next(
                    (n for n in zf.namelist() if Path(n).suffix.lower() in (".ifc", ".ifcxml")),
                    None,
                )
                if inner is None:
                    raise InvalidIfcUploadError(
                        "No .ifc or .ifcXML file found inside the .ifczip archive."
                    )
                with zf.open(inner) as src, destination.open("wb") as out:
                    shutil.copyfileobj(src, out)
        except zipfile.BadZipFile as exc:
            raise InvalidIfcUploadError("Uploaded .ifczip is not a valid zip archive.") from exc
    finally:
        tmp_path.unlink(missing_ok=True)
    size = destination.stat().st_size
    return size, _sha256_file(destination)


async def save_upload(
    settings: Settings, upload: UploadFile, *, force: bool = False
) -> ModelMetadata:
    filename = upload.filename or "upload.ifc"
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        raise InvalidIfcUploadError(
            f"Unsupported file type '{suffix}'. Allowed: {sorted(ALLOWED_EXTENSIONS)}"
        )

    model_id = str(uuid.uuid4())
    directory = model_dir(settings, model_id)
    directory.mkdir(parents=True, exist_ok=False)
    source_format = "indoorgml" if suffix in INDOORGML_EXTENSIONS else "ifc"

    try:
        destination = source_path(settings, model_id, source_format)
        if suffix == ".ifczip":
            size, content_sha256 = await _save_ifczip_upload(settings, upload, destination)
        else:
            size, content_sha256 = await _stream_upload(settings, upload, destination)
    except Exception:
        # Don't leave a half-written model directory behind on any failure
        # (size cap, bad zip, missing inner IFC) — the model_id was never
        # handed back to the caller, so nothing else could be pointing at it.
        shutil.rmtree(directory, ignore_errors=True)
        raise

    if not force:
        prior = find_reusable_model(settings, content_sha256, size)
        if prior is not None:
            shutil.rmtree(directory, ignore_errors=True)
            return prior

    meta = ModelMetadata(
        model_id=model_id,
        original_filename=Path(filename).name,
        size_bytes=size,
        created_at=datetime.now(timezone.utc),
        extract_status="none",
        source_format=source_format,
        content_sha256=content_sha256,
    )
    _write_meta(meta_path(settings, model_id), meta)
    return meta


def update_extract_status(
    settings: Settings, model_id: str, status: str
) -> ModelMetadata:
    meta = read_meta(settings, model_id)
    meta.extract_status = status  # type: ignore[assignment]
    _write_meta(meta_path(settings, model_id), meta)
    return meta


def save_entities(settings: Settings, extract: EntitiesExtract) -> Path:
    path = entities_path(settings, extract.model_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(extract.model_dump_json(indent=2), encoding="utf-8")
    return path


def read_entities(settings: Settings, model_id: str) -> EntitiesExtract:
    path = entities_path(settings, model_id)
    if not path.is_file():
        raise ModelNotFoundError(f"entities for {model_id}")
    return EntitiesExtract.model_validate_json(path.read_text(encoding="utf-8"))


def save_graph(
    settings: Settings, graph: ConnectivityGraph, variant: str | None = None
) -> Path:
    v = variant or getattr(graph, "variant", None) or "ifc"
    path = graph_path(settings, graph.model_id, v)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(graph.model_dump_json(indent=2), encoding="utf-8")
    return path


def geometry_heal_stamp_path(settings: Settings, model_id: str) -> Path:
    """Which removal list and heal revision wrote graph.geometry.json."""
    return _derived_root(settings) / model_id / "graph.geometry.stamp.json"


def read_geometry_heal_stamp(settings: Settings, model_id: str) -> dict | None:
    path = geometry_heal_stamp_path(settings, model_id)
    if not path.is_file():
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    return loaded if isinstance(loaded, dict) else None


def write_geometry_heal_stamp(
    settings: Settings,
    model_id: str,
    revision: int,
    excluded_node_ids: list[str],
) -> None:
    path = geometry_heal_stamp_path(settings, model_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"revision": revision, "excluded_node_ids": excluded_node_ids},
            indent=2,
        ),
        encoding="utf-8",
    )


def read_graph(
    settings: Settings, model_id: str, variant: str = "ifc"
) -> ConnectivityGraph:
    path = graph_path(settings, model_id, variant)
    if not path.is_file():
        raise ModelNotFoundError(f"graph ({variant}) for {model_id}")
    graph = ConnectivityGraph.model_validate_json(path.read_text(encoding="utf-8"))
    # Older graph.json files lack variant — treat as ifc.
    if variant == "ifc" and graph.variant != "ifc":
        graph = graph.model_copy(update={"variant": "ifc"})
    return graph


def save_footprints(settings: Settings, doc: FootprintsDocument) -> Path:
    path = footprints_path(settings, doc.model_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(doc.model_dump_json(indent=2), encoding="utf-8")
    return path


def read_footprints(settings: Settings, model_id: str) -> FootprintsDocument:
    path = footprints_path(settings, model_id)
    if not path.is_file():
        raise ModelNotFoundError(f"footprints for {model_id}")
    return FootprintsDocument.model_validate_json(path.read_text(encoding="utf-8"))


def _route_shares_root(settings: Settings) -> Path:
    return settings.data_path / "route-shares"


ROUTE_SHARE_EXTENSIONS = {"glb", "usdz"}


def route_share_path(settings: Settings, share_id: str, ext: str = "glb") -> Path:
    if ext not in ROUTE_SHARE_EXTENSIONS:
        raise ValueError(f"Unsupported route share extension: {ext}")
    return _route_shares_root(settings) / f"{share_id}.{ext}"


# Router docstring calls this "ephemeral hosting" — an upload-triggered sweep
# alone means a share outlives its window indefinitely if nobody uploads
# again, so app/main.py also runs this on a timer via lifespan.
ROUTE_SHARE_MAX_AGE_DAYS = 7


def sweep_expired_route_shares(settings: Settings) -> None:
    root = _route_shares_root(settings)
    if not root.is_dir():
        return
    cutoff = datetime.now(timezone.utc).timestamp() - ROUTE_SHARE_MAX_AGE_DAYS * 86400
    for ext in ROUTE_SHARE_EXTENSIONS:
        for file in root.glob(f"*.{ext}"):
            try:
                if file.stat().st_mtime < cutoff:
                    file.unlink(missing_ok=True)
            except OSError:
                # Best-effort — a share someone's actively viewing shouldn't
                # block or fail the upload that triggered this sweep.
                pass


def save_route_share(
    settings: Settings, data: bytes, ext: str = "glb", share_id: str | None = None
) -> str:
    """
    Store an exported route file under `share_id` (a fresh random id when
    omitted; pass one back in to attach a second format — e.g. a `.usdz`
    alongside a `.glb` — to an already-created share). Returns the id.
    """
    root = _route_shares_root(settings)
    root.mkdir(parents=True, exist_ok=True)
    sweep_expired_route_shares(settings)
    if share_id is None:
        share_id = uuid.uuid4().hex
    route_share_path(settings, share_id, ext).write_bytes(data)
    return share_id


def delete_route_share(settings: Settings, share_id: str) -> bool:
    """
    Remove every format stored under `share_id` (a cancelled share can have
    only the GLB uploaded, a completed one both). Returns whether anything
    was actually removed, so the router can 404 a share that never existed.
    """
    removed = False
    for ext in ROUTE_SHARE_EXTENSIONS:
        path = route_share_path(settings, share_id, ext)
        if path.is_file():
            path.unlink()
            removed = True
    return removed
