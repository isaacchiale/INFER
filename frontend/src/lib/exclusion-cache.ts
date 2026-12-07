/**
 * Removals and nested-space review ticks, remembered per model in this browser.
 *
 * A review tick means the room was judged. The removal is the judgment that
 * takes the room out of the building, so both have to survive a reload
 * together. Review ticks from before removals were saved (v1) are dropped:
 * they hid rooms whose removal had been forgotten.
 */

export type CachedExclusions = {
  nodes: Set<string>;
  edges: Set<string>;
};

const EXCLUSIONS_PREFIX = "infer.exclusions.v1.";
const REVIEWED_PREFIX = "infer.nestedReviewed.v2.";
const REVIEWED_V1_PREFIX = "infer.nestedReviewed.v1.";

function browserStorage(): Storage | null {
  try {
    return globalThis.localStorage ?? null;
  } catch {
    return null;
  }
}

function readIds(store: Storage, key: string): string[] {
  try {
    const raw = store.getItem(key);
    const parsed = raw ? (JSON.parse(raw) as unknown) : [];
    return Array.isArray(parsed) ? parsed.filter((id): id is string => typeof id === "string") : [];
  } catch {
    return [];
  }
}

export function loadExclusions(modelId: string | null): CachedExclusions {
  const empty = { nodes: new Set<string>(), edges: new Set<string>() };
  if (!modelId) return empty;
  const store = browserStorage();
  if (!store) return empty;
  try {
    const raw = store.getItem(EXCLUSIONS_PREFIX + modelId);
    if (!raw) return empty;
    const parsed = JSON.parse(raw) as { nodes?: unknown; edges?: unknown };
    const ids = (value: unknown) =>
      Array.isArray(value) ? value.filter((id): id is string => typeof id === "string") : [];
    return { nodes: new Set(ids(parsed.nodes)), edges: new Set(ids(parsed.edges)) };
  } catch {
    return empty;
  }
}

export function saveExclusions(
  modelId: string,
  nodes: ReadonlySet<string>,
  edges: ReadonlySet<string>,
): void {
  const store = browserStorage();
  if (!store) return;
  try {
    store.setItem(
      EXCLUSIONS_PREFIX + modelId,
      JSON.stringify({ nodes: [...nodes], edges: [...edges] }),
    );
  } catch {
    /* private mode or a full disk */
  }
}

/** Review ticks for this model. Drops the v1 list, which outlived the removals. */
export function loadReviewed(modelId: string | null): Set<string> {
  if (!modelId) return new Set();
  const store = browserStorage();
  if (!store) return new Set();
  try {
    store.removeItem(REVIEWED_V1_PREFIX + modelId);
  } catch {
    /* private mode */
  }
  return new Set(readIds(store, REVIEWED_PREFIX + modelId));
}

export function saveReviewed(modelId: string, ids: ReadonlySet<string>): void {
  const store = browserStorage();
  if (!store) return;
  try {
    store.setItem(REVIEWED_PREFIX + modelId, JSON.stringify([...ids]));
  } catch {
    /* private mode */
  }
}

/** Drop removals and review ticks for one model. Re-extract starts from the new files. */
export function clearCachedEdits(modelId: string | null): void {
  if (!modelId) return;
  const store = browserStorage();
  if (!store) return;
  try {
    store.removeItem(EXCLUSIONS_PREFIX + modelId);
    store.removeItem(REVIEWED_PREFIX + modelId);
    store.removeItem(REVIEWED_V1_PREFIX + modelId);
  } catch {
    /* private mode */
  }
}
