from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field


class ModelMetadata(BaseModel):
    model_id: str
    original_filename: str
    size_bytes: int
    created_at: datetime
    extract_status: Literal["none", "ready", "failed"] = "none"
    # "ifc" covers both .ifc and .ifczip (normalized to plain STEP text at
    # upload time). Determines which parser every downstream step reaches
    # for: ifcopenshell for "ifc", the IndoorGML XML parser for "indoorgml".
    source_format: Literal["ifc", "indoorgml"] = "ifc"
    # SHA-256 of the stored source bytes (post-.ifczip extract). Used to
    # reuse a prior model_id + derived artifacts when the same file is
    # uploaded again — avoids another 30+ min LOWZONE rebuild.
    content_sha256: str | None = None


class EntityBase(BaseModel):
    global_id: str
    name: str = ""


class StoreyEntity(EntityBase):
    elevation: float | None = None


class SpaceEntity(EntityBase):
    storey_global_id: str | None = None


class DoorEntity(EntityBase):
    storey_global_id: str | None = None


class StairEntity(EntityBase):
    pass


class LiftEntity(EntityBase):
    pass


class ExitCandidateEntity(EntityBase):
    reason: str


class EntitiesExtract(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    model_id: str
    extracted_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    storeys: list[StoreyEntity] = Field(default_factory=list)
    spaces: list[SpaceEntity] = Field(default_factory=list)
    doors: list[DoorEntity] = Field(default_factory=list)
    stairs: list[StairEntity] = Field(default_factory=list)
    lifts: list[LiftEntity] = Field(default_factory=list)
    exit_candidates: list[ExitCandidateEntity] = Field(default_factory=list)
