import type { ConnectivityGraph, RouteResult } from "@/types/graph";
import type { FootprintsDocument } from "@/types/footprints";

const apiBase = "/api";

async function readError(response: Response): Promise<string> {
  const text = await response.text();
  try {
    const json = JSON.parse(text) as { detail?: string };
    if (json.detail) return json.detail;
  } catch {
    /* plain text */
  }
  return text || `Request failed (${response.status})`;
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => {
    window.setTimeout(resolve, ms);
  });
}

type BuildStatusPayload = {
  status: "running" | "done" | "error" | "idle";
  error?: string | null;
};

/**
 * Large models (e.g. LOWZONE geometry heal) can take many minutes. A silent
 * sync POST dies in the browser as "Failed to fetch". Callers POST with
 * background=true (202), then we poll status until done and only then GET
 * the derived JSON (footprints can be ~20MB — don't re-download every tick).
 */
async function pollUntilDerivedReady<T>(args: {
  label: string;
  get?: () => Promise<Response>;
  getStatus: () => Promise<Response>;
  intervalMs?: number;
  timeoutMs?: number;
  onWait?: (elapsedMs: number) => void;
}): Promise<T> {
  const intervalMs = args.intervalMs ?? 2000;
  const timeoutMs = args.timeoutMs ?? 45 * 60 * 1000;
  const started = Date.now();

  while (Date.now() - started < timeoutMs) {
    const statusRes = await args.getStatus();
    if (statusRes.ok) {
      const st = (await statusRes.json()) as BuildStatusPayload;
      if (st.status === "error") {
        throw new Error(st.error?.trim() || `${args.label} failed`);
      }
      if (st.status === "done") {
        if (!args.get) return undefined as T;
        const ready = await args.get();
        if (!ready.ok) throw new Error(await readError(ready));
        return (await ready.json()) as T;
      }
    }

    args.onWait?.(Date.now() - started);
    await sleep(intervalMs);
  }

  throw new Error(
    `${args.label} timed out after ${Math.round(timeoutMs / 60000)} minutes`,
  );
}

export interface ModelMetadata {
  model_id: string;
  original_filename: string;
  size_bytes: number;
  created_at: string;
  extract_status: "none" | "ready" | "failed";
  source_format: "ifc" | "indoorgml";
  content_sha256?: string | null;
}

export interface EntitiesExtract {
  schema_version: "1.0";
  model_id: string;
  extracted_at?: string;
  storeys: Array<{ global_id: string; name: string; elevation: number | null }>;
  spaces: Array<{ global_id: string; name: string; storey_global_id: string | null }>;
  doors: Array<{ global_id: string; name: string; storey_global_id: string | null }>;
  stairs: Array<{ global_id: string; name: string }>;
  lifts: Array<{ global_id: string; name: string }>;
  exit_candidates: Array<{ global_id: string; name: string; reason: string }>;
}

export async function uploadModel(file: File): Promise<ModelMetadata> {
  const form = new FormData();
  form.append("file", file);
  const response = await fetch(`${apiBase}/models`, { method: "POST", body: form });
  if (!response.ok) throw new Error(await readError(response));
  return (await response.json()) as ModelMetadata;
}

/** Complete, deduped models ready to open without re-ingest. */
export async function listCachedModels(): Promise<ModelMetadata[]> {
  const response = await fetch(`${apiBase}/models`);
  if (!response.ok) throw new Error(await readError(response));
  return (await response.json()) as ModelMetadata[];
}

export async function deleteCachedModel(modelId: string): Promise<void> {
  const response = await fetch(`${apiBase}/models/${modelId}`, { method: "DELETE" });
  if (!response.ok) throw new Error(await readError(response));
}

export async function getModelSource(
  modelId: string,
  filename: string,
): Promise<{ name: string; buffer: Uint8Array }> {
  const response = await fetch(`${apiBase}/models/${modelId}/source`);
  if (!response.ok) throw new Error(await readError(response));
  const buffer = new Uint8Array(await response.arrayBuffer());
  return { name: filename, buffer };
}

export async function extractModel(modelId: string): Promise<EntitiesExtract> {
  const response = await fetch(`${apiBase}/models/${modelId}/extract`, { method: "POST" });
  if (!response.ok) throw new Error(await readError(response));
  return (await response.json()) as EntitiesExtract;
}

const noStore: RequestInit = { cache: "no-store" };

/** Re-run extract, footprints, and the geometry graph from the cached IFC. */
export async function rebuildCachedModel(
  modelId: string,
  opts?: { onWait?: (elapsedMs: number) => void },
): Promise<void> {
  const response = await fetch(`${apiBase}/models/${modelId}/rebuild?background=true`, {
    method: "POST",
    cache: "no-store",
  });
  if (response.status === 202) {
    await pollUntilDerivedReady<void>({
      label: "Re-extract",
      getStatus: () =>
        fetch(`${apiBase}/models/${modelId}/rebuild/build-status`, noStore),
      onWait: opts?.onWait,
    });
    return;
  }
  if (!response.ok) throw new Error(await readError(response));
}

export async function getModelEntities(modelId: string): Promise<EntitiesExtract> {
  const response = await fetch(`${apiBase}/models/${modelId}/entities`, noStore);
  if (!response.ok) throw new Error(await readError(response));
  return (await response.json()) as EntitiesExtract;
}

export async function buildModelGraph(
  modelId: string,
  variant: "ifc" | "geometry" = "ifc",
  opts?: { onWait?: (elapsedMs: number) => void },
): Promise<ConnectivityGraph> {
  const q = new URLSearchParams({ variant, background: "true" });
  const response = await fetch(`${apiBase}/models/${modelId}/graph?${q}`, {
    method: "POST",
  });
  if (response.status === 202) {
    return pollUntilDerivedReady<ConnectivityGraph>({
      label: `Graph build (${variant})`,
      get: () =>
        fetch(
          `${apiBase}/models/${modelId}/graph?${new URLSearchParams({ variant })}`,
        ),
      getStatus: () =>
        fetch(
          `${apiBase}/models/${modelId}/graph/build-status?${new URLSearchParams({ variant })}`,
        ),
      onWait: opts?.onWait,
    });
  }
  if (!response.ok) throw new Error(await readError(response));
  return (await response.json()) as ConnectivityGraph;
}

export async function rehealModelGraph(
  modelId: string,
  excludedNodeIds: string[],
  variant: "geometry" = "geometry",
  signal?: AbortSignal,
  clientGen?: number,
  full = false,
  focusNodeIds: string[] = [],
): Promise<ConnectivityGraph> {
  const q = new URLSearchParams({ variant });
  const response = await fetch(`${apiBase}/models/${modelId}/graph/live?${q}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      excluded_node_ids: excludedNodeIds,
      ...(clientGen != null ? { client_gen: clientGen } : {}),
      ...(full ? { full: true } : {}),
      ...(focusNodeIds.length ? { focus_node_ids: focusNodeIds } : {}),
    }),
    signal,
  });
  if (!response.ok) throw new Error(await readError(response));
  return (await response.json()) as ConnectivityGraph;
}

/** Tell the server to drop a live reheal older than `clientGen`. */
export function cancelLiveReheal(modelId: string, clientGen: number): void {
  void fetch(`${apiBase}/models/${modelId}/graph/live/cancel`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ client_gen: clientGen }),
  }).catch(() => {});
}

export async function getModelGraph(
  modelId: string,
  variant: "ifc" | "geometry" = "ifc",
  signal?: AbortSignal,
): Promise<ConnectivityGraph> {
  const q = new URLSearchParams({ variant });
  const response = await fetch(`${apiBase}/models/${modelId}/graph?${q}`, { ...noStore, signal });
  if (!response.ok) throw new Error(await readError(response));
  return (await response.json()) as ConnectivityGraph;
}

export async function computeModelRoute(
  modelId: string,
  body: {
    origin_node_id: string;
    destination_node_id: string;
    blocked_node_ids?: string[];
    blocked_edge_ids?: string[];
    graph_variant?: "ifc" | "geometry";
    graph?: ConnectivityGraph;
  },
): Promise<RouteResult> {
  const response = await fetch(`${apiBase}/models/${modelId}/route`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw new Error(await readError(response));
  return (await response.json()) as RouteResult;
}

export type ChatRequest = {
  message: string;
  /** Previous question, sent only for a bare "list them all" / "show all". */
  prior_message?: string | null;
  graph_variant: "ifc" | "geometry";
  excluded_node_ids: string[];
  excluded_edge_ids: string[];
  origin_node_id: string | null;
  destination_node_id: string | null;
};

export type ChatResponse = {
  reply: string;
  tool: string | null;
  arguments: Record<string, unknown>;
  result: Record<string, unknown> | null;
  source: "ollama" | "fallback" | "rules";
};

export type ChatModelStatus = "idle" | "loading" | "ready" | "offline";

export async function getChatModelStatus(): Promise<{ state: ChatModelStatus; progress: number }> {
  try {
    const response = await fetch(`${apiBase}/chat/status`);
    if (!response.ok) return { state: "offline", progress: 0 };
    const body = (await response.json()) as { state?: ChatModelStatus; progress?: number };
    const progress = typeof body.progress === "number" ? body.progress : 0;
    if (body.state === "loading" || body.state === "ready" || body.state === "offline") {
      return { state: body.state, progress };
    }
    return { state: "idle", progress: 0 };
  } catch {
    return { state: "offline", progress: 0 };
  }
}

/** One id per page load. A second tab runs its own copy, so closing this page does not drop that tab. */
const chatTabId =
  typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
    ? crypto.randomUUID()
    : `tab-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;

/** Load the local chat model and read the tool list for this building. */
export function warmChatModel(modelId: string): void {
  void fetch(`${apiBase}/chat/warm`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ model_id: modelId, tab_id: chatTabId }),
  }).catch(() => {});
}

/** Tell the API this tab is gone. The model unloads when no other tab still holds it. */
export function coolChatModel(): void {
  const url = `${apiBase}/chat/cool`;
  const payload = JSON.stringify({ tab_id: chatTabId });
  if (typeof navigator !== "undefined" && typeof navigator.sendBeacon === "function") {
    const blob = new Blob([payload], { type: "application/json" });
    if (navigator.sendBeacon(url, blob)) return;
  }
  void fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: payload,
    keepalive: true,
  }).catch(() => {});
}

export async function askModelChat(modelId: string, body: ChatRequest): Promise<ChatResponse> {
  const response = await fetch(`${apiBase}/models/${modelId}/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw new Error(await readError(response));
  return (await response.json()) as ChatResponse;
}

export async function buildModelFootprints(
  modelId: string,
  opts?: { onWait?: (elapsedMs: number) => void },
): Promise<FootprintsDocument> {
  const q = new URLSearchParams({ background: "true" });
  const response = await fetch(`${apiBase}/models/${modelId}/footprints?${q}`, {
    method: "POST",
  });
  if (response.status === 202) {
    return pollUntilDerivedReady<FootprintsDocument>({
      label: "Footprints build",
      get: () => fetch(`${apiBase}/models/${modelId}/footprints`),
      getStatus: () => fetch(`${apiBase}/models/${modelId}/footprints/build-status`),
      onWait: opts?.onWait,
    });
  }
  if (!response.ok) throw new Error(await readError(response));
  return (await response.json()) as FootprintsDocument;
}

export async function getModelFootprints(modelId: string): Promise<FootprintsDocument> {
  const response = await fetch(`${apiBase}/models/${modelId}/footprints`, noStore);
  if (!response.ok) throw new Error(await readError(response));
  return (await response.json()) as FootprintsDocument;
}
