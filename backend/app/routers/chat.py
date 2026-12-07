from fastapi import APIRouter, HTTPException

from app.config import get_settings
from app.schemas.chat import ChatRequest, ChatResponse
from app.services import chat as chat_service
from app.services import storage

router = APIRouter(tags=["chat"])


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
