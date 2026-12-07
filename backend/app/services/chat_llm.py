"""Local Ollama client. It only chooses the operation. Python computes the answer."""

from __future__ import annotations

import json
from urllib.parse import urlparse

import httpx

from app.config import Settings
from app.services.chat_resolve import ToolCall

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class LocalModelUnavailable(Exception):
    pass


class NonLocalModelHost(Exception):
    pass


def _timeout(settings: Settings) -> httpx.Timeout:
    return httpx.Timeout(settings.chat_timeout_s, connect=2.0)


def _check_local(settings: Settings) -> str:
    url = settings.chat_ollama_url.rstrip("/")
    host = (urlparse(url).hostname or "").lower()
    if host not in LOOPBACK_HOSTS:
        raise NonLocalModelHost(f"chat model host must be loopback, got {host!r}")
    if settings.chat_model.endswith(":cloud") or "-cloud" in settings.chat_model:
        raise NonLocalModelHost("cloud model names send the prompt off the machine")
    return url


def question_prompt(storey_names: list[str]) -> str:
    listed = ", ".join(name for name in storey_names if name) or "(none)"
    return (
        "Call exactly one tool. Do not answer in text. "
        f"Storey names you may copy: {listed}. Never invent a storey such as all. "
        "how many rooms -> find_spaces with count_only true. "
        "how many doors -> find_by_name with kind door and count_only true. "
        "how many stairs -> find_by_name with kind stair and count_only true. "
        "are the rooms connected, or which rooms are cut off -> connectivity with kind space, and no storey and no target. "
        "can every room reach a stair or exit -> connectivity with that target. "
        "list_storeys only when the question asks for the levels themselves. "
        "rank only for most, least, largest, smallest, or widest. "
        "Call none for colour or shape on screen."
    )


def pick_tool(
    settings: Settings,
    message: str,
    tools: list[dict],
    *,
    system: str | None = None,
    client: httpx.Client | None = None,
) -> ToolCall:
    url = _check_local(settings)
    body = {
        "model": settings.chat_model,
        "stream": False,
        "tools": tools,
        "options": {"temperature": 0},
        "messages": [
            {"role": "system", "content": system or question_prompt([])},
            {"role": "user", "content": message},
        ],
    }
    own = client is None
    http = client or httpx.Client(timeout=_timeout(settings), trust_env=False)
    try:
        resp = http.post(f"{url}/api/chat", json=body)
    except httpx.HTTPError as exc:
        raise LocalModelUnavailable(str(exc)) from exc
    finally:
        if own:
            http.close()
    if resp.status_code == 404:
        raise LocalModelUnavailable(
            f"model {settings.chat_model!r} is not pulled (run: ollama pull {settings.chat_model})"
        )
    if resp.status_code >= 400:
        raise LocalModelUnavailable(f"ollama returned {resp.status_code}")
    calls = ((resp.json().get("message") or {}).get("tool_calls")) or []
    if not calls:
        return ToolCall(None)
    fn = calls[0].get("function") or {}
    args = fn.get("arguments") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = {}
    return ToolCall(fn.get("name"), args if isinstance(args, dict) else {})
