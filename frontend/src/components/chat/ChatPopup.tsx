import { useCallback, useEffect, useRef, useState, type PointerEvent } from "react";
import { ChevronDown, GripHorizontal, MessageSquare, Send } from "lucide-react";
import { askModelChat, getChatModelStatus, type ChatModelStatus, type ChatRequest } from "@/api/models";
import { Progress } from "@/components/ui/progress";
import { cn } from "@/lib/utils";
import { useModelData } from "@/state/infer-store";

type Message = {
  role: "user" | "bot" | "error";
  text: string;
  tool?: string | null;
  source?: "ollama" | "fallback" | "rules" | null;
};

/** Keep in step with `_EXPAND` in backend/app/services/chat.py. */
function isListFollowUp(message: string): boolean {
  const text = message.trim().replace(/[.!?]+$/, "").trim();
  return /^(?:(?:please|can you|could you)\s+)?(?:(?:list|show)(?:\s+me)?(?:\s+(?:them all|all of them|every one|everyone|them|it|all))?|all of them|every one of them|them all)$/i.test(
    text,
  );
}

const PANEL_W = 380;
const PANEL_H = 460;
const MARGIN = 16;

function clampToBox(x: number, y: number, width: number, height: number) {
  const maxX = Math.max(MARGIN, window.innerWidth - width - MARGIN);
  const maxY = Math.max(MARGIN, window.innerHeight - height - MARGIN);
  return {
    x: Math.min(Math.max(MARGIN, x), maxX),
    y: Math.min(Math.max(MARGIN, y), maxY),
  };
}

/** Floating, draggable chat. Position stays in this component; it is never sent. */
export function ChatPopup() {
  const {
    backendModelId,
    connectivityGraph,
    excludedNodeIds,
    excludedEdgeIds,
    navmeshRoute,
    connectivityRoute,
  } = useModelData();
  const [open, setOpen] = useState(false);
  const [viewport, setViewport] = useState(() => ({
    w: window.innerWidth,
    h: window.innerHeight,
  }));
  const [pos, setPos] = useState(() => ({
    x: MARGIN,
    y: Math.max(MARGIN, window.innerHeight - MARGIN - 44),
  }));
  const [messages, setMessages] = useState<Message[]>([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [chatState, setChatState] = useState<ChatModelStatus>("idle");
  const [chatProgress, setChatProgress] = useState(0);
  const drag = useRef<{ dx: number; dy: number; moved: boolean } | null>(null);
  const openedFrom = useRef<{ x: number; y: number } | null>(null);
  const movedWhileOpen = useRef(false);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const listRef = useRef<HTMLDivElement>(null);

  const panel = {
    width: Math.min(PANEL_W, Math.max(160, viewport.w - MARGIN * 2)),
    height: Math.min(PANEL_H, Math.max(160, viewport.h - MARGIN * 2)),
  };

  useEffect(() => {
    if (!backendModelId) {
      setChatState("idle");
      setChatProgress(0);
      return;
    }
    let stopped = false;
    const tick = () => {
      void getChatModelStatus().then((status) => {
        if (!stopped) {
          setChatState(status.state);
          setChatProgress(status.progress);
        }
      });
    };
    tick();
    const timer = window.setInterval(tick, 400);
    return () => {
      stopped = true;
      window.clearInterval(timer);
    };
  }, [backendModelId]);

  useEffect(() => {
    const onResize = () => setViewport({ w: window.innerWidth, h: window.innerHeight });
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);

  useEffect(() => {
    listRef.current?.scrollTo({ top: listRef.current.scrollHeight });
  }, [messages, open]);

  useEffect(() => {
    if (!open) return;
    setPos((current) => clampToBox(current.x, current.y, panel.width, panel.height));
  }, [open, panel.width, panel.height]);

  useEffect(() => {
    if (open) return;
    const button = buttonRef.current;
    if (!button) return;
    setPos((current) =>
      clampToBox(current.x, current.y, button.offsetWidth, button.offsetHeight),
    );
  }, [open, viewport.w, viewport.h]);

  const onPointerDown = (e: PointerEvent<HTMLElement>) => {
    drag.current = { dx: e.clientX - pos.x, dy: e.clientY - pos.y, moved: false };
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const onPointerMove = (e: PointerEvent<HTMLElement>, width: number, height: number) => {
    const d = drag.current;
    if (!d) return;
    const next = clampToBox(e.clientX - d.dx, e.clientY - d.dy, width, height);
    if (Math.abs(next.x - pos.x) + Math.abs(next.y - pos.y) > 3) {
      d.moved = true;
      if (open) movedWhileOpen.current = true;
    }
    setPos(next);
  };
  const endDrag = (e: PointerEvent<HTMLElement>) => {
    const moved = drag.current?.moved ?? false;
    drag.current = null;
    e.currentTarget.releasePointerCapture(e.pointerId);
    return moved;
  };

  const send = useCallback(async () => {
    const message = draft.trim();
    if (!message || !backendModelId || busy) return;
    const hops = navmeshRoute?.graphNodeIds;
    const prior = isListFollowUp(message)
      ? [...messages].reverse().find((m) => m.role === "user" && !isListFollowUp(m.text))?.text
      : undefined;
    const body: ChatRequest = {
      message,
      prior_message: prior ?? null,
      graph_variant: connectivityGraph?.variant ?? "geometry",
      excluded_node_ids: [...excludedNodeIds],
      excluded_edge_ids: [...excludedEdgeIds],
      origin_node_id: hops?.length ? hops[0] : (connectivityRoute?.origin_node_id ?? null),
      destination_node_id: hops?.length
        ? hops[hops.length - 1]
        : (connectivityRoute?.destination_node_id ?? null),
    };
    setDraft("");
    setMessages((m) => [...m, { role: "user", text: message }]);
    setBusy(true);
    try {
      const res = await askModelChat(backendModelId, body);
      setMessages((m) => [
        ...m,
        { role: "bot", text: res.reply, tool: res.tool, source: res.source },
      ]);
    } catch (err) {
      setMessages((m) => [
        ...m,
        { role: "error", text: err instanceof Error ? err.message : String(err) },
      ]);
    } finally {
      setBusy(false);
    }
  }, [
    draft,
    messages,
    backendModelId,
    busy,
    navmeshRoute,
    connectivityRoute,
    connectivityGraph,
    excludedNodeIds,
    excludedEdgeIds,
  ]);

  if (!open) {
    return (
      <button
        ref={buttonRef}
        type="button"
        className="fixed z-50 flex items-center gap-2 rounded-full border bg-background px-3 py-2 text-sm shadow-lg"
        style={{ left: pos.x, top: pos.y }}
        onPointerDown={onPointerDown}
        onPointerMove={(e) =>
          onPointerMove(e, e.currentTarget.offsetWidth, e.currentTarget.offsetHeight)
        }
        onPointerUp={(e) => {
          if (!endDrag(e)) {
            movedWhileOpen.current = false;
            setPos((current) => {
              openedFrom.current = current;
              return clampToBox(current.x, current.y, panel.width, panel.height);
            });
            setOpen(true);
          }
        }}
        title="Ask about this building"
      >
        <MessageSquare className="size-4" />
        Ask{messages.length ? ` (${messages.length})` : ""}
      </button>
    );
  }

  return (
    <div
      className="fixed z-50 flex flex-col rounded-lg border bg-background shadow-xl"
      style={{ left: pos.x, top: pos.y, width: panel.width, height: panel.height }}
    >
      <div
        className="flex cursor-move select-none items-center gap-2 border-b px-3 py-2 text-sm font-medium"
        onPointerDown={onPointerDown}
        onPointerMove={(e) => onPointerMove(e, panel.width, panel.height)}
        onPointerUp={endDrag}
      >
        <GripHorizontal className="size-4 text-muted-foreground" />
        <span className="min-w-0 flex-1 truncate">Building data chat</span>
        {backendModelId && chatState === "ready" && (
          <span
            className="size-2.5 shrink-0 rounded-full bg-green-500"
            title="Chatbot is online"
            aria-label="Chatbot is online"
          />
        )}
        {backendModelId && chatState === "offline" && (
          <span
            className="size-2.5 shrink-0 rounded-full bg-muted-foreground/40"
            title="Chatbot is offline"
            aria-label="Chatbot is offline"
          />
        )}
        {backendModelId && chatState !== "ready" && chatState !== "offline" && (
          <Progress
            value={chatProgress}
            className="h-1.5 w-24 shrink-0"
            aria-label="Loading chatbot"
          />
        )}
        <button
          type="button"
          className="rounded p-1 hover:bg-muted"
          onPointerDown={(e) => e.stopPropagation()}
          onClick={() => {
            if (!movedWhileOpen.current && openedFrom.current) setPos(openedFrom.current);
            setOpen(false);
          }}
          title="Collapse"
        >
          <ChevronDown className="size-4" />
        </button>
      </div>
      <div ref={listRef} className="flex-1 space-y-2 overflow-y-auto p-3 text-sm">
        {!backendModelId && (
          <p className="text-muted-foreground">Open a model to ask about it.</p>
        )}
        {backendModelId && messages.length === 0 && (
          <p className="text-muted-foreground">
            Ask about storeys, rooms, doors, removed items, why the route goes the way it does,
            or why a door or stair got its links.
          </p>
        )}
        {messages.map((m, i) => (
          <div
            key={i}
            className={cn(
              "whitespace-pre-wrap rounded-md px-2 py-1.5",
              m.role === "user" && "ml-8 bg-primary text-primary-foreground",
              m.role === "bot" && "mr-4 bg-muted",
              m.role === "error" && "mr-4 bg-destructive/10 text-destructive",
            )}
          >
            {m.text}
            {(m.tool || m.source) && (
              <div className="mt-1 text-xs opacity-60">
                {[m.tool ? `tool: ${m.tool}` : "", m.source ?? ""].filter(Boolean).join(" · ")}
              </div>
            )}
          </div>
        ))}
        {busy && <p className="text-muted-foreground">Looking it up…</p>}
      </div>
      <form
        className="flex gap-2 border-t p-2"
        onSubmit={(e) => {
          e.preventDefault();
          void send();
        }}
      >
        <input
          className="flex-1 rounded-md border bg-background px-2 py-1 text-sm"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder={backendModelId ? "Ask a question…" : "No model open"}
          disabled={!backendModelId || busy}
        />
        <button
          type="submit"
          className="rounded-md border px-2 hover:bg-muted disabled:opacity-50"
          disabled={!backendModelId || busy || !draft.trim()}
          title="Send"
        >
          <Send className="size-4" />
        </button>
      </form>
    </div>
  );
}
