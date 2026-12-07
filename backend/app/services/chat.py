"""Chat: match one question to one operation and fill a fixed sentence.

Python reads the question and runs the operation on the stored building files.
The reply uses only the names and numbers that operation returns.
"""

from __future__ import annotations

import logging
import re

from app.config import Settings
from app.schemas.chat import ChatRequest, ChatResponse
from app.services import chat_resolve
from app.services.chat_render import render
from app.services.chat_resolve import ToolCall
from app.services.chat_tools import ChatContext, Snapshot, run_tool

log = logging.getLogger("uvicorn.error")

# A bare "list them all" names nothing. It only means "the previous question, in full".
_EXPAND = re.compile(
    r"^(?:(?:please|can you|could you)\s+)?"
    r"(?:"
    r"(?:list|show)(?:\s+me)?(?:\s+(?:them all|all of them|every one|everyone|them|it|all))?"
    r"|all of them|every one of them|them all"
    r")$",
    re.IGNORECASE,
)


def answer(settings: Settings, model_id: str, req: ChatRequest) -> ChatResponse:
    ctx = _context(settings, model_id, req)
    question = _follow_up(req)
    call = chat_resolve.resolve(ctx, question)
    log.info("chat tool=%s args=%s q=%s", call.name, call.arguments, req.message)
    return _reply(ctx, call)


def _follow_up(req: ChatRequest) -> str:
    """Turn "list them all" into the previous question with the full list requested."""
    message = req.message.strip()
    prior = (req.prior_message or "").strip()
    if prior and _EXPAND.fullmatch(message.rstrip(".!?").strip()):
        return f"{prior.rstrip(' ?.!')} list all"
    return message


def _reply(ctx: ChatContext, call: ToolCall) -> ChatResponse:
    result = run_tool(ctx, call.name, call.arguments)
    return ChatResponse(
        reply=render(call.name, result),
        tool=call.name if result is not None else None,
        arguments=call.arguments if result is not None else {},
        result=result,
    )


def answer_with_tool(
    settings: Settings, model_id: str, req: ChatRequest, tool: str | None, args: dict
) -> ChatResponse:
    return _reply(_context(settings, model_id, req), ToolCall(tool, args))


def _context(settings: Settings, model_id: str, req: ChatRequest) -> ChatContext:
    return ChatContext(
        settings,
        model_id,
        Snapshot(
            graph_variant=req.graph_variant,
            excluded_node_ids=list(req.excluded_node_ids),
            excluded_edge_ids=list(req.excluded_edge_ids),
            origin_node_id=req.origin_node_id,
            destination_node_id=req.destination_node_id,
        ),
    )
