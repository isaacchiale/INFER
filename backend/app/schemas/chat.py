from pydantic import BaseModel, Field

from app.schemas.graph import GraphVariant


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    # Sent only when this message is "list them all" / "show all" with no subject.
    prior_message: str | None = Field(default=None, max_length=2000)
    graph_variant: GraphVariant = "geometry"
    excluded_node_ids: list[str] = Field(default_factory=list)
    excluded_edge_ids: list[str] = Field(default_factory=list)
    origin_node_id: str | None = None
    destination_node_id: str | None = None


class ChatResponse(BaseModel):
    reply: str
    tool: str | None = None
    arguments: dict = Field(default_factory=dict)
    result: dict | None = None
    # ollama when that model's tool was kept. fallback when the word matcher answered.
    # rules when a phrase rule picked an operation the model does not choose reliably.
    source: str = "fallback"
