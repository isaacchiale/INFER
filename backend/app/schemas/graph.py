from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.footprints import Point2D

GraphVariant = Literal["ifc", "geometry", "topologic"]

EdgeMethod = Literal[
    "ifc_rel_space_boundary",
    "same_storey_fallback",
    "vertical_storey_link",
    "geom_door_space",
    "geom_stair_space",
    "geom_opening_space",
    "topologicpy_adjacency",
    "indoorgml_transition",
]

IFC_BASELINE_METHODS: frozenset[str] = frozenset(
    {
        "ifc_rel_space_boundary",
        # IndoorGML's State/Transition graph is explicit/authoritative, same
        # role "ifc_rel_space_boundary" plays for IFC — not an inferred heal.
        "indoorgml_transition",
    }
)


class GraphNode(BaseModel):
    id: str
    kind: Literal["space", "door", "stair", "lift"]
    global_id: str
    name: str = ""
    storey_global_id: str | None = None
    """
    True when this space geometrically contains other same-storey spaces
    (candidate to remove or reduce to residual corridor). Geometry variant only.
    Right-click remove reheals that storey without the node.
    """
    nested_parent: bool = False


class GraphEdge(BaseModel):
    id: str
    kind: Literal["space_door", "vertical", "space_space"]
    source: str
    target: str
    global_id: str | None = None
    method: EdgeMethod
    bidirectional: bool = True
    """True when the edge was not authored via IfcRelSpaceBoundary."""
    inferred: bool = False
    """
    Plan XY for geometric path on space↔space heals: centre of the walkable
    clear span along the shared frontage (used like a door portal).
    """
    portal: Point2D | None = None


class GraphLiveRequest(BaseModel):
    """Geometry reheal. A finished result is written back to the geometry graph."""

    excluded_node_ids: list[str] = Field(default_factory=list)
    """Nodes whose storeys must be rebuilt, without counting them as removed."""
    focus_node_ids: list[str] = Field(default_factory=list)
    """Browser generation. A newer one supersedes an in-flight reheal."""
    client_gen: int = 0
    """Rebuild every storey. A new file and Re-extract do this, not a reopen."""
    full: bool = False


class GraphLiveCancel(BaseModel):
    """Stop live reheals older than this generation. Does not start a new one."""

    client_gen: int


class ConnectivityGraph(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    model_id: str
    variant: GraphVariant = "ifc"
    built_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    nodes: list[GraphNode] = Field(default_factory=list)
    edges: list[GraphEdge] = Field(default_factory=list)
