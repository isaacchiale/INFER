/**
 * Floor force-layout off the main thread. A removal used to run this on the
 * click and freeze the tab until every room had a new position.
 */
import { layoutMemberEntries } from "@/lib/graph-layout";

type Request = {
  id: number;
  modelId: string;
  nodeIds: string[];
  edges: Array<{ source: string; target: string }>;
};

type Response =
  | { id: number; ok: true; result: Array<[string, { x: number; y: number }]> }
  | { id: number; ok: false; error: string };

self.onmessage = (event: MessageEvent<Request>) => {
  const { id, modelId, nodeIds, edges } = event.data;
  try {
    const result = layoutMemberEntries(modelId, nodeIds, edges);
    const response: Response = { id, ok: true, result };
    self.postMessage(response);
  } catch (err) {
    const response: Response = {
      id,
      ok: false,
      error: err instanceof Error ? err.message : "Floor layout failed",
    };
    self.postMessage(response);
  }
};
