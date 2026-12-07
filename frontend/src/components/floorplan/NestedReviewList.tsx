import { useEffect, useMemo, useState } from "react";
import { Check, Maximize2, Minimize2, Undo2 } from "lucide-react";
import { useModelData, useViewport } from "@/state/infer-store";
import { loadReviewed, saveReviewed } from "@/lib/exclusion-cache";
import { legacyNestedParentIds } from "@/lib/legacy-nested";
import { GLASS, LIST_ROW_HOVER } from "@/lib/floating-panel";
import { cn } from "@/lib/utils";

type ReviewRow = {
  id: string;
  name: string;
  storeyId: string | null;
  storeyName: string;
  kind: "nested" | "possible";
};

/**
 * Scrollable list of nested rooms (red) and rooms the old rule would still
 * flag (orange). Unreviewed rooms are the list. "N reviewed" at the bottom
 * shows the reviewed ones in the same list: muted, with a put-back control
 * instead of the check. Removal of the room itself stays on right-click.
 *
 * `storeyId` limits the list to one floor. Null lists every floor, which is
 * what the graph shows on a small model.
 */
export function NestedReviewList({ storeyId = null }: { storeyId?: string | null }) {
  const { footprintsDocument, connectivityGraph, backendModelId, excludedNodeIds, modelRestartEpoch } =
    useModelData();
  const {
    activeStoreyId,
    setActiveStoreyId,
    selectedElementIds,
    setSelectedElementIds,
    setFocusedElementId,
  } = useViewport();
  const [reviewed, setReviewed] = useState<Set<string>>(() => loadReviewed(backendModelId));
  const [showReviewed, setShowReviewed] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [legacyIds, setLegacyIds] = useState<Set<string>>(() => new Set());

  useEffect(() => {
    setReviewed(loadReviewed(backendModelId));
    setShowReviewed(false);
  }, [backendModelId, modelRestartEpoch]);

  // The corner test walks every room on a floor. Run it after paint so opening
  // LOWZONE does not stall the plan on the orange half of this list.
  useEffect(() => {
    const spaces = (footprintsDocument?.spaces ?? []).filter(
      (space) => storeyId == null || space.storey_global_id === storeyId,
    );
    if (!spaces.length) {
      setLegacyIds(new Set());
      return;
    }
    setLegacyIds(new Set());
    let cancelled = false;
    const timer = window.setTimeout(() => {
      const ids = legacyNestedParentIds(spaces);
      if (!cancelled) setLegacyIds(ids);
    }, 0);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [footprintsDocument, storeyId]);

  const rows = useMemo(() => {
    const graph = connectivityGraph;
    const footprints = footprintsDocument;
    if (!graph || !footprints) return [];
    const storeyName = new Map(
      footprints.storeys.map((storey) => [storey.global_id, storey.name || storey.global_id]),
    );
    const out: ReviewRow[] = [];
    for (const node of graph.nodes) {
      if (node.kind !== "space") continue;
      if (storeyId != null && node.storey_global_id !== storeyId) continue;
      const nested = Boolean(node.nested_parent);
      const possible = legacyIds.has(node.global_id);
      if (!nested && !possible) continue;
      const rowStoreyId = node.storey_global_id;
      out.push({
        id: node.id.startsWith("space:") ? node.id : `space:${node.global_id}`,
        name: node.name?.trim() || node.global_id.slice(0, 8),
        storeyId: rowStoreyId,
        storeyName: rowStoreyId ? (storeyName.get(rowStoreyId) ?? rowStoreyId) : "No level",
        kind: nested ? "nested" : "possible",
      });
    }
    out.sort((a, b) => {
      const aHere = a.storeyId === activeStoreyId ? 0 : 1;
      const bHere = b.storeyId === activeStoreyId ? 0 : 1;
      if (aHere !== bHere) return aHere - bHere;
      const byStorey = a.storeyName.localeCompare(b.storeyName);
      if (byStorey) return byStorey;
      if (a.kind !== b.kind) return a.kind === "nested" ? -1 : 1;
      return a.name.localeCompare(b.name);
    });
    return out;
  }, [connectivityGraph, footprintsDocument, legacyIds, activeStoreyId, storeyId]);

  if (!rows.length) return null;

  const openRows = rows.filter((row) => !reviewed.has(row.id));
  const reviewedCount = rows.length - openRows.length;
  const visible = showReviewed ? rows : openRows;

  const mark = (id: string, inspected: boolean) => {
    setReviewed((prev) => {
      const next = new Set(prev);
      if (inspected) next.add(id);
      else next.delete(id);
      if (backendModelId) saveReviewed(backendModelId, next);
      return next;
    });
  };

  if (collapsed) {
    return (
      <button
        type="button"
        onClick={() => setCollapsed(false)}
        className={cn(
          GLASS,
          "pointer-events-auto inline-flex h-8 items-center gap-1.5 px-2.5 text-[11px] font-medium text-foreground",
        )}
        title="Open the nested spaces list"
      >
        Nested
        <span className="text-[10px] font-normal text-muted-foreground">{openRows.length}</span>
        <Maximize2 className="size-3.5 text-muted-foreground" aria-hidden />
      </button>
    );
  }

  return (
    <div className={cn(GLASS, "pointer-events-auto w-64 overflow-hidden text-[11px]")}>
      <div
        className="flex items-center gap-1.5 border-b border-border/80 px-2.5 py-1.5 font-medium text-foreground"
        title="Red: rooms inside cover at least half. Orange: the old test still sees a room inside, but they cover less than half. Check a room once you have decided to keep or remove it."
      >
        Nested spaces
        <span className="ml-auto text-[10px] font-normal text-muted-foreground">
          {openRows.length} left
        </span>
        <button
          type="button"
          onClick={() => setCollapsed(true)}
          className="inline-flex size-5 items-center justify-center rounded text-muted-foreground hover:bg-muted hover:text-foreground"
          title="Minimise"
          aria-label="Minimise nested spaces"
        >
          <Minimize2 className="size-3.5" aria-hidden />
        </button>
      </div>
      <ul className="max-h-64 overflow-y-auto py-1">
        {visible.length === 0 ? (
          <li className="px-2.5 py-1.5 text-muted-foreground">
            {storeyId ? "All reviewed on this level." : "All reviewed on this model."}
          </li>
        ) : (
          visible.map((row) => {
            const removed = excludedNodeIds.has(row.id);
            const selected = selectedElementIds.includes(row.id);
            const done = reviewed.has(row.id);
            return (
              <li
                key={row.id}
                className={cn(
                  "flex items-stretch transition-colors",
                  LIST_ROW_HOVER,
                  selected
                    ? "bg-selection/25"
                    : row.storeyId === activeStoreyId
                      ? "bg-muted/50"
                      : "",
                )}
              >
                <button
                  type="button"
                  onClick={() => {
                    if (row.storeyId) setActiveStoreyId(row.storeyId);
                    setSelectedElementIds([row.id]);
                    setFocusedElementId(row.id);
                  }}
                  className="flex min-w-0 flex-1 items-center gap-2 px-2.5 py-1 text-left"
                  title={`${row.name} — ${row.storeyName}${removed ? " — removed" : ""}${done ? " — reviewed" : ""}`}
                >
                  <span
                    className="size-2.5 shrink-0 rounded-full"
                    style={{ background: row.kind === "nested" ? "#ef4444" : "#f97316" }}
                  />
                  <span className={cn("min-w-0 flex-1 truncate text-foreground", removed && "line-through opacity-60", done && "text-muted-foreground")}>
                    {row.name}
                  </span>
                  {storeyId == null ? (
                    <span className="max-w-[5.5rem] shrink-0 truncate text-[10px] text-muted-foreground">
                      {row.storeyName}
                    </span>
                  ) : null}
                </button>
                <button
                  type="button"
                  aria-label={done ? `Put ${row.name} back on the list` : `Mark ${row.name} reviewed`}
                  title={done ? "Put back" : "Mark reviewed"}
                  onClick={() => mark(row.id, !done)}
                  className="mr-1 inline-flex w-6 shrink-0 items-center justify-center rounded text-muted-foreground hover:text-foreground"
                >
                  {done ? <Undo2 className="size-3.5" aria-hidden /> : <Check className="size-3.5" aria-hidden />}
                </button>
              </li>
            );
          })
        )}
      </ul>
      {reviewedCount > 0 ? (
        <button
          type="button"
          onClick={() => setShowReviewed((open) => !open)}
          className="w-full border-t border-border/80 px-2.5 py-1 text-left text-[10px] text-muted-foreground hover:bg-muted hover:text-foreground"
        >
          {showReviewed ? "Hide reviewed" : `${reviewedCount} reviewed`}
        </button>
      ) : null}
    </div>
  );
}
