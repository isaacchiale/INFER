/**
 * Async front for the per-floor force layout. The sim runs in a worker so a
 * removal can slide aside immediately and the circle updates when the new
 * arrangement is ready. Without a Worker (tests, SSR) the same function runs
 * inline after a yield, so the click still paints first.
 */
import { layoutMemberEntries } from "@/lib/graph-layout";

type Response =
  | { id: number; ok: true; result: Array<[string, { x: number; y: number }]> }
  | { id: number; ok: false; error: string };

let worker: Worker | null = null;
let nextId = 1;
const pending = new Map<number, { resolve: (value: Array<[string, { x: number; y: number }]>) => void; reject: (reason: unknown) => void }>();

function getWorker(): Worker | null {
  if (typeof Worker === "undefined") return null;
  if (worker) return worker;
  worker = new Worker(new URL("../workers/graph-layout.worker.ts", import.meta.url), { type: "module" });
  worker.onmessage = (event: MessageEvent<Response>) => {
    const entry = pending.get(event.data.id);
    if (!entry) return;
    pending.delete(event.data.id);
    if (event.data.ok) entry.resolve(event.data.result);
    else entry.reject(new Error(event.data.error));
  };
  const failAll = (reason: unknown) => {
    const err = reason instanceof Error ? reason : new Error(String(reason));
    for (const [, entry] of pending) entry.reject(err);
    pending.clear();
    worker = null;
  };
  worker.onerror = (event) => {
    failAll(event.message || "graph layout worker error");
  };
  worker.onmessageerror = () => {
    failAll("graph layout worker messageerror");
  };
  return worker;
}

export function layoutMembersAsync(
  modelId: string,
  nodeIds: string[],
  edges: Array<{ source: string; target: string }>,
): Promise<Array<[string, { x: number; y: number }]>> {
  const w = getWorker();
  if (!w) {
    return new Promise((resolve) => {
      setTimeout(() => resolve(layoutMemberEntries(modelId, nodeIds, edges)), 0);
    });
  }
  const id = nextId;
  nextId += 1;
  return new Promise((resolve, reject) => {
    pending.set(id, { resolve, reject });
    w.postMessage({ id, modelId, nodeIds, edges });
  });
}
