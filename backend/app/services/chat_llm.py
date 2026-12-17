"""Local Ollama client. It only chooses the operation. Python computes the answer."""

from __future__ import annotations

import json
import logging
import threading
import time
from urllib.parse import urlparse

import httpx

from app.config import Settings
from app.services.chat_resolve import ToolCall

log = logging.getLogger("uvicorn.error")

# Ollama's own default is five minutes, which is why the first question after
# a pause reloads the weights. While a building is open the page refreshes
# this hold; 0 unloads. A chat request uses the same window so it does not
# shrink the hold back to five minutes.
HOLD_S = 180
# A tab pings warm every 60 seconds. One missed hold means that tab is gone,
# so a crashed tab cannot keep the model loaded after the last real tab closes.
TAB_STALE_S = HOLD_S
# A tool call is a short JSON object. Capping the reply stops a rambling
# answer from running on until the 3 minute client timeout.
PICK_TOKENS = 80
_tabs_lock = threading.Lock()
_tabs: dict[str, float] = {}

_hold_lock = threading.Lock()
_hold_event = threading.Event()
_hold_state: tuple[Settings, int, str | None, int] | None = None
_hold_started = False
_hold_gen = 0
_status_lock = threading.Lock()
# Split from the last cold warm-up. Ollama reports these only after the run,
# so a new load uses them to move the bar, then snaps to 100 when it finishes.
_status: dict[str, object] = {
    "state": "idle",
    "model_id": None,
    "started": None,
    "weights_at": None,
    # Cold start measured on this CPU: weights about 6.5s, tool-list read about 50s.
    "load_s": 6.5,
    "prefill_s": 50.4,
}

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
        "how many live rooms, or rooms that are not removed -> find_spaces with live_only true and count_only true. "
        "how many doors -> find_by_name with kind door and count_only true. "
        "how many stairs -> find_by_name with kind stair and count_only true. "
        "are the rooms connected, or which rooms are cut off -> connectivity with kind space, and no storey and no target. "
        "can every room reach a stair or exit -> connectivity with that target. "
        "list_storeys only when the question asks for the levels themselves. "
        "an overview of the building -> building_summary; of one storey -> storey_summary. "
        "how far between two places -> distance. "
        "rank only for most, least, largest, smallest, or widest. "
        "Call none for colour or shape on screen."
    )


def picker_prompt(storey_names: list[str]) -> str:
    """Short tool list. The JSON schemas are about 15 KB, and the first CPU
    read of that list is what takes minutes. Later questions reuse it, which
    is why only the first answer was slow."""
    from app.services.chat_tools import TOOL_SCHEMAS

    lines = []
    for tool in TOOL_SCHEMAS:
        fn = tool["function"]
        props = (fn.get("parameters") or {}).get("properties") or {}
        args = ", ".join(props)
        head = f"{fn['name']}({args})" if args else fn["name"]
        lines.append(f"{head} — {fn['description']}")
    return (
        question_prompt(storey_names)
        + " Reply with one JSON object and nothing else, "
        + '{"name":"<tool>","arguments":{}}.\n'
        + "\n".join(lines)
    )


def pick_tool(
    settings: Settings,
    message: str,
    *,
    system: str | None = None,
    client: httpx.Client | None = None,
) -> ToolCall:
    url = _check_local(settings)
    body = _chat_body(settings, system or picker_prompt([]), message, PICK_TOKENS)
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
    message_obj = (resp.json().get("message") or {})
    parsed = _tool_call(message_obj)
    if parsed is not None:
        return parsed
    return _parse_json_call(message_obj.get("content") or "")


def _chat_body(settings: Settings, system: str, user: str, num_predict: int) -> dict:
    return {
        "model": settings.chat_model,
        "stream": False,
        "keep_alive": HOLD_S,
        "options": {"temperature": 0, "num_predict": num_predict},
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }


def _tool_call(message_obj: dict) -> ToolCall | None:
    calls = message_obj.get("tool_calls") or []
    if not calls:
        return None
    fn = calls[0].get("function") or {}
    args = fn.get("arguments") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = {}
    if not isinstance(args, dict):
        args = {}
    return ToolCall(fn.get("name"), args)


def _parse_json_call(content: str) -> ToolCall:
    start = content.find("{")
    end = content.rfind("}")
    if start < 0 or end <= start:
        return ToolCall(None)
    try:
        data = json.loads(content[start : end + 1])
    except json.JSONDecodeError:
        return ToolCall(None)
    if not isinstance(data, dict):
        return ToolCall(None)
    args = data.get("arguments") if isinstance(data.get("arguments"), dict) else {}
    return ToolCall(data.get("name"), args)


def chat_status() -> dict[str, str | int | float | None]:
    """idle, loading, ready, or offline. Ready means the tool list has been read."""
    with _status_lock:
        return {
            "state": _status["state"],
            "model_id": _status["model_id"],
            "progress": _progress(time.monotonic()),
            "load_s": round(float(_status["load_s"]), 2),
            "prefill_s": round(float(_status["prefill_s"]), 2),
        }


def _progress(now: float) -> int:
    if _status["state"] == "ready":
        return 100
    if _status["state"] != "loading" or _status["started"] is None:
        return 0
    load_s = max(float(_status["load_s"]), 0.5)
    prefill_s = max(float(_status["prefill_s"]), 0.5)
    total = load_s + prefill_s
    elapsed = now - float(_status["started"])
    weights_at = _status["weights_at"]
    if weights_at is None:
        frac = min(elapsed / load_s, 1.0) * (load_s / total)
    else:
        into = now - float(weights_at)
        frac = (load_s / total) + min(into / prefill_s, 1.0) * (prefill_s / total)
    return min(95, int(frac * 100))


def _mark(state: str, model_id: str | None) -> None:
    with _status_lock:
        _status["state"] = state
        _status["model_id"] = model_id
        if state == "loading":
            _status["started"] = time.monotonic()
            _status["weights_at"] = None


def _note_weights() -> None:
    with _status_lock:
        if _status["state"] == "loading" and _status["weights_at"] is None:
            _status["weights_at"] = time.monotonic()


def _remember_timings(load_ns: object, prefill_ns: object) -> None:
    try:
        load_s = float(load_ns or 0) / 1e9
        prefill_s = float(prefill_ns or 0) / 1e9
    except (TypeError, ValueError):
        return
    if load_s + prefill_s < 0.2:
        return
    with _status_lock:
        _status["load_s"] = max(load_s, 0.3)
        _status["prefill_s"] = max(prefill_s, 0.3)


def _enqueue(settings: Settings, keep_alive: int, model_id: str | None) -> None:
    global _hold_state, _hold_started, _hold_gen
    with _hold_lock:
        _hold_gen += 1
        _hold_state = (settings, keep_alive, model_id, _hold_gen)
        if not _hold_started:
            _hold_started = True
            threading.Thread(target=_apply_hold, name="ollama-hold", daemon=True).start()
    _hold_event.set()


def _drop_stale_tabs(now: float) -> None:
    stale = [tab for tab, seen in _tabs.items() if now - seen > TAB_STALE_S]
    for tab in stale:
        del _tabs[tab]


def note_tab(tab_id: str) -> None:
    """Remember that this browser tab still has a building open."""
    if not tab_id:
        return
    now = time.monotonic()
    with _tabs_lock:
        _drop_stale_tabs(now)
        _tabs[tab_id] = now


def release_tab(tab_id: str) -> bool:
    """Drop this tab. True when no live tab still needs the model."""
    now = time.monotonic()
    with _tabs_lock:
        _drop_stale_tabs(now)
        if tab_id:
            _tabs.pop(tab_id, None)
        return not _tabs


def schedule(settings: Settings, keep_alive: int, model_id: str | None = None) -> None:
    """Ask Ollama to load or unload the chat model.

    A repeat warm for the model already loading must not restart the clock.
    Once it is ready, a later warm only refreshes the hold and does not read
    the tool list again.
    """
    if keep_alive > 0 and model_id:
        current = chat_status()
        if current["state"] == "loading" and current["model_id"] == model_id:
            return
        if current["state"] == "ready" and current["model_id"] == model_id:
            _enqueue(settings, keep_alive, None)
            return
        _mark("loading", model_id)
        _enqueue(settings, keep_alive, model_id)
        return
    if keep_alive <= 0:
        _mark("idle", None)
    _enqueue(settings, keep_alive, model_id)


def prime(settings: Settings, model_id: str, client: httpx.Client | None = None) -> None:
    """Read the short tool list once, so a question asked after the building opens reuses it."""
    from app.services import storage

    names: list[str] = []
    try:
        names = [s.name for s in storage.read_entities(settings, model_id).storeys]
    except storage.ModelNotFoundError:
        names = []
    url = _check_local(settings)
    body = _chat_body(settings, picker_prompt(names), ".", 1)
    stop = threading.Event()

    def watch() -> None:
        while not stop.is_set():
            try:
                if _weights_resident(settings):
                    _note_weights()
                    return
            except (LocalModelUnavailable, NonLocalModelHost, httpx.HTTPError):
                pass
            stop.wait(0.4)

    threading.Thread(target=watch, name="ollama-weights", daemon=True).start()
    try:
        resp = _post(f"{url}/api/chat", body, settings, client)
    finally:
        stop.set()
    data = resp.json()
    _remember_timings(data.get("load_duration"), data.get("prompt_eval_duration"))


def hold(settings: Settings, keep_alive: int, client: httpx.Client | None = None) -> None:
    """Load the chat model, or unload it when keep_alive is 0. No prompt, so nothing is generated."""
    url = _check_local(settings)
    body = {"model": settings.chat_model, "keep_alive": keep_alive, "stream": False}
    _post(f"{url}/api/generate", body, settings, client)


def _weights_resident(settings: Settings) -> bool:
    url = _check_local(settings)
    http = httpx.Client(timeout=httpx.Timeout(2.0, connect=1.0), trust_env=False)
    try:
        resp = http.get(f"{url}/api/ps")
    finally:
        http.close()
    if resp.status_code >= 400:
        return False
    name = settings.chat_model
    models = (resp.json().get("models") or [])
    return any(item.get("name") == name or item.get("model") == name for item in models)


def _post(url: str, body: dict, settings: Settings, client: httpx.Client | None) -> httpx.Response:
    own = client is None
    http = client or httpx.Client(timeout=_timeout(settings), trust_env=False)
    try:
        resp = http.post(url, json=body)
        resp.read()
    except httpx.HTTPError as exc:
        raise LocalModelUnavailable(str(exc)) from exc
    finally:
        if own:
            http.close()
    if resp.status_code >= 400:
        raise LocalModelUnavailable(f"ollama returned {resp.status_code}")
    return resp


def _apply_hold() -> None:
    while True:
        _hold_event.wait()
        _hold_event.clear()
        with _hold_lock:
            state = _hold_state
        if state is None:
            continue
        settings, keep_alive, model_id, gen = state
        failed = False
        try:
            if keep_alive > 0 and model_id:
                prime(settings, model_id)
            else:
                hold(settings, keep_alive)
        except (LocalModelUnavailable, NonLocalModelHost) as exc:
            failed = True
            log.info("ollama hold skipped (%s)", exc)
        except Exception:
            failed = True
            log.exception("ollama hold failed")
        with _hold_lock:
            if gen != _hold_gen:
                continue
        if keep_alive > 0 and model_id:
            _mark("offline" if failed else "ready", model_id)
