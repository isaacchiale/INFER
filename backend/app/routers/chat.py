from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.config import get_settings
from app.schemas.chat import ChatRequest, ChatResponse
from app.services import chat as chat_service
from app.services import chat_llm, storage

router = APIRouter(tags=["chat"])


class _Warm(BaseModel):
    model_id: str | None = None


@router.get("/chat/status")
def chat_status() -> dict[str, str | int | float | None]:
    """Whether the local chat model is idle, loading, ready, or offline."""
    return chat_llm.chat_status()


@router.post("/chat/warm", status_code=202)
def warm_chat(body: _Warm | None = None) -> dict[str, str]:
    """Load the local chat model and read the short tool list for this building."""
    chat_llm.schedule(get_settings(), chat_llm.HOLD_S, body.model_id if body else None)
    return {"status": "warming"}


@router.post("/chat/cool", status_code=202)
def cool_chat() -> dict[str, str]:
    """Unload the local chat model once no building is open."""
    chat_llm.schedule(get_settings(), 0)
    return {"status": "cooling"}


@router.post("/models/{model_id}/chat", response_model=ChatResponse)
def chat(model_id: str, body: ChatRequest) -> ChatResponse:
    """Read-only. The question is matched to names in this model; the reply is a fixed template."""
    settings = get_settings()
    try:
        storage.read_meta(settings, model_id)
    except storage.ModelNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Model not found") from exc
    try:
        return chat_service.answer(settings, model_id, body)
    except storage.ModelNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
