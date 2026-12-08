"""Chat: a local model may choose the operation. Python fills the sentence.

If the model is down, or its operation does not answer, the word matcher does.
"""

from __future__ import annotations

import logging
import re

from app.config import Settings
from app.schemas.chat import ChatRequest, ChatResponse
from app.services import chat_llm, chat_resolve
from app.services.chat_render import NO_ANSWER, render
from app.services.chat_resolve import ToolCall
from app.services.chat_tools import ChatContext, Snapshot, all_tools, run_tool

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


def answer(settings: Settings, model_id: str, req: ChatRequest, client=None) -> ChatResponse:
    ctx = _context(settings, model_id, req)
    question = _follow_up(req)
    if question != req.message.strip():
        return _reply(ctx, chat_resolve.resolve(ctx, question))
    ruled = chat_resolve.resolve(ctx, question)
    if chat_resolve.rule_first(ruled):
        log.info("chat tool=%s args=%s rule q=%s", ruled.name, ruled.arguments, req.message)
        return _reply(ctx, ruled).model_copy(update={"source": "rules"})
    call, from_model = _interpret(settings, ctx, question, client)
    if from_model:
        call = _clean(ctx, call, question)
    log.info("chat tool=%s args=%s model=%s q=%s", call.name, call.arguments, from_model, req.message)
    response = _reply(ctx, call)
    if from_model and not _no_answer(response.reply):
        return response.model_copy(update={"source": "ollama"})
    if from_model:
        alt = chat_resolve.resolve(ctx, question)
        alt_response = _reply(ctx, alt)
        if not _no_answer(alt_response.reply):
            log.info("ollama tool %s did not answer; word matcher used %s", call.name, alt.name)
            return alt_response
    return response


def _interpret(settings: Settings, ctx: ChatContext, message: str, client) -> tuple[ToolCall, bool]:
    try:
        names = [s.name for s in ctx.entities.storeys]
        call = chat_llm.pick_tool(
            settings,
            message,
            system=chat_llm.picker_prompt(names),
            client=client,
        )
    except (chat_llm.LocalModelUnavailable, chat_llm.NonLocalModelHost) as exc:
        log.info("ollama unavailable (%s); using the word matcher", exc)
        return chat_resolve.resolve(ctx, message), False
    if call.name not in all_tools():
        return ToolCall(None), True
    return call, True


def _clean(ctx: ChatContext, call: ToolCall, question: str) -> ToolCall:
    """Correct the few tool choices that come back as a confident wrong sentence."""
    args = dict(call.arguments)
    low = question.lower()
    names = {(s.name or "").lower() for s in ctx.entities.storeys}
    storey = str(args.get("storey") or "").strip()
    if storey.lower() not in names:
        args.pop("storey", None)
        storey = ""
    if call.name == "connectivity" and str(args.get("target") or "") in {"", "space", str(args.get("kind") or "")}:
        args.pop("target", None)
    counting = bool(re.search(r"\b(how many|number of|count of)\b", low))
    if chat_resolve._LIVE_ROOM.search(low) and re.search(r"\brooms?|spaces?\b", low):
        kept = {"live_only": True, "count_only": counting}
        named = storey or _storey_named_in(ctx, low)
        if named:
            kept["storey"] = named
        return ToolCall("find_spaces", kept)
    if counting and call.name in {"find_spaces", "find_by_name", "connections"}:
        args["count_only"] = True
    if re.search(r"\bexits?\b", low) and counting:
        kept = {"count_only": True}
        if storey:
            kept["storey"] = storey
        if re.search(r"\bnot\b", low):
            kept["complement"] = True
        return ToolCall("connections", {"section": "exit", **kept})
    query = str(args.get("query") or "").strip().lower()
    if call.name == "find_by_name" and query:
        labels = [(n.name or "").lower() for n in ctx.graph.nodes]
        if not any(query in label for label in labels if label):
            args.pop("query", None)
    spaces = [n for n in ctx.graph.nodes if n.kind == "space" and n.name and n.name.lower() in low]
    if len(spaces) == 1 and re.search(r"\bdoors?\b", low) and re.search(r"\bconnect", low):
        return ToolCall("element", {"ref": spaces[0].name, "doors_only": True, "count_only": counting})
    if re.search(r"\bfurniture|furnishings?\b", low) and (counting or re.search(r"\bhow much\b|\b(is|are) there\b", low)):
        exists = bool(re.search(r"\b(is|are) there\b", low)) and not counting and not re.search(r"\bhow much\b", low)
        kept = {"ifc_type": "IfcFurnishingElement", "label": "furnishing", "exists": exists}
        if len(spaces) == 1:
            kept["space"] = spaces[0].name
        else:
            named = storey or _storey_named_in(ctx, low)
            if named:
                kept["storey"] = named
        return ToolCall("ifc_count", kept)
    place = chat_resolve._place(low)
    if call.name == "rank" and place:
        args["place"] = place
        args.pop("top", None)
    if call.name == "rank" and chat_resolve._FULL.search(low) and not place:
        args["full"] = True
    if str(args.get("kind") or "") == "exit":
        return ToolCall("connections", {"section": "exit", "count_only": counting, **({"storey": storey} if storey else {})})
    return ToolCall(call.name, args)


def _storey_named_in(ctx: ChatContext, low: str) -> str:
    hits = [s.name for s in ctx.entities.storeys if s.name and s.name.lower() in low]
    return hits[0] if len(hits) == 1 else ""


def _no_answer(reply: str) -> bool:
    return reply == NO_ANSWER or reply.startswith(f"{NO_ANSWER} ")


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
