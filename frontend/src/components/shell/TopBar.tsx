import { useCallback, useEffect, useState } from "react";
import { Check, ChevronDown, RefreshCw, X } from "lucide-react";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useInfer, useModelData } from "@/state/infer-store";
import { ShareRouteButton } from "@/components/floorplan/ShareRouteButton";
import { ThemeToggle } from "./ThemeToggle";
import {
  deleteCachedModel,
  getModelEntities,
  getModelFootprints,
  getModelGraph,
  getModelSource,
  listCachedModels,
  rebuildCachedModel,
  type ModelMetadata,
} from "@/api/models";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { useElapsedSeconds } from "@/lib/use-elapsed-seconds";

function displayName(filename: string): string {
  return filename.replace(/\.(ifc|ifczip|gml|indoorgml)$/i, "");
}

export function TopBar() {
  const {
    setIngestOpen,
    viewerStatus,
    viewerStatusKind,
    pendingIfc,
    queueIfcBuffer,
    clearPendingIfc,
    setViewerStatus,
    setModelGraph,
    clearModelGraph,
    restartModelEdits,
    backendModelId,
    sourceFormat,
  } = useInfer();
  const { footprintsDocument, connectivityGraph, navmeshRoute } = useModelData();
  const [library, setLibrary] = useState<ModelMetadata[]>([]);
  const [libraryOpen, setLibraryOpen] = useState(false);
  const [loadingId, setLoadingId] = useState<string | null>(null);
  const [rebuilding, setRebuilding] = useState(false);
  const loadingSeconds = useElapsedSeconds(viewerStatusKind === "loading");
  const statusAlreadyTimed = /\d+\s*s\b/.test(viewerStatus);

  const modelName = pendingIfc
    ? displayName(pendingIfc.name)
    : "No model loaded";
  const hasModel = Boolean(footprintsDocument || connectivityGraph);

  const refreshLibrary = useCallback(async () => {
    try {
      setLibrary(await listCachedModels());
    } catch {
      // Keep the last list. A busy geometry calculation used to wipe the menu.
    }
  }, []);

  useEffect(() => {
    if (libraryOpen) void refreshLibrary();
  }, [libraryOpen, refreshLibrary]);

  // Keep the list fresh after ingest closes / models change.
  useEffect(() => {
    void refreshLibrary();
  }, [backendModelId, refreshLibrary]);

  const loadCached = async (meta: ModelMetadata) => {
    if (meta.model_id === backendModelId) return;
    setLoadingId(meta.model_id);
    setViewerStatus(`Loading ${displayName(meta.original_filename)}…`, "loading");
    try {
      const [entities, footprints, graph, source] = await Promise.all([
        getModelEntities(meta.model_id),
        getModelFootprints(meta.model_id),
        getModelGraph(meta.model_id, "geometry"),
        meta.source_format === "ifc"
          ? getModelSource(meta.model_id, meta.original_filename)
          : Promise.resolve(null),
      ]);
      clearModelGraph();
      if (source) {
        queueIfcBuffer(source.name, source.buffer);
      } else {
        clearPendingIfc();
        // IndoorGML: still set a name stub so the top bar label updates.
        queueIfcBuffer(meta.original_filename, new Uint8Array());
      }
      setModelGraph({
        modelId: meta.model_id,
        graph,
        entities,
        footprints,
        sourceFormat: meta.source_format,
      });
      setViewerStatus(
        `Loaded from cache · ${entities.spaces.length} spaces · ${graph.edges.length} links`,
        "info",
      );
      toast.success(`Opened ${displayName(meta.original_filename)}`);
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to load cached model";
      setViewerStatus(message, "error");
      toast.error(message);
    } finally {
      setLoadingId(null);
    }
  };

  const rebuildCurrent = async () => {
    if (!backendModelId || rebuilding) return;
    const meta = library.find((item) => item.model_id === backendModelId);
    const filename = pendingIfc?.name || meta?.original_filename || "model";
    const format = meta?.source_format ?? sourceFormat;
    setRebuilding(true);
    setViewerStatus(`Re-extracting ${displayName(filename)}…`, "loading");
    const fmtWait = (ms: number) => {
      const mins = Math.floor(ms / 60000);
      const secs = Math.floor((ms % 60000) / 1000);
      return mins > 0
        ? `Re-extracting… ${mins}m ${secs}s (large models can take 10–30+ min)`
        : `Re-extracting… ${secs}s`;
    };
    try {
      await rebuildCachedModel(backendModelId, {
        onWait: (ms) => setViewerStatus(fmtWait(ms), "loading"),
      });
      const [entities, footprints, graph, source] = await Promise.all([
        getModelEntities(backendModelId),
        getModelFootprints(backendModelId),
        getModelGraph(backendModelId, "geometry"),
        format === "ifc"
          ? getModelSource(backendModelId, filename)
          : Promise.resolve(null),
      ]);
      restartModelEdits(backendModelId);
      clearModelGraph();
      if (source) {
        queueIfcBuffer(source.name, source.buffer);
      } else {
        clearPendingIfc();
        queueIfcBuffer(filename, new Uint8Array());
      }
      setModelGraph({
        modelId: backendModelId,
        graph,
        entities,
        footprints,
        sourceFormat: format,
      });
      setViewerStatus(
        `Re-extracted · ${entities.spaces.length} spaces · ${graph.edges.length} links`,
        "info",
      );
      toast.success(`Re-extracted ${displayName(filename)}. Removals and reviews cleared.`);
    } catch (err) {
      const message = err instanceof Error ? err.message : "Re-extract failed";
      setViewerStatus(message, "error");
      toast.error(message);
    } finally {
      setRebuilding(false);
    }
  };

  const removeCached = async (meta: ModelMetadata, e: Event) => {
    e.preventDefault();
    e.stopPropagation();
    try {
      await deleteCachedModel(meta.model_id);
      if (meta.model_id === backendModelId) {
        clearModelGraph();
        clearPendingIfc();
        setViewerStatus("Model removed from cache", "info");
      }
      await refreshLibrary();
      toast.success(`Deleted ${displayName(meta.original_filename)}`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Delete failed");
    }
  };

  return (
    <header className="flex h-12 shrink-0 items-center gap-3 border-b border-border bg-surface-raised px-3">
      <span className="text-[13px] font-semibold tracking-[0.14em] text-foreground">INFER</span>

      <DropdownMenu modal={false} open={libraryOpen} onOpenChange={setLibraryOpen}>
        <DropdownMenuTrigger asChild>
          <button className="flex max-w-[min(420px,50vw)] items-center gap-1 rounded-[5px] px-1.5 py-1 text-[13px] text-foreground transition-colors hover:bg-muted">
            <span className="truncate">{modelName}</span>
            <ChevronDown aria-hidden className="size-3.5 shrink-0 text-muted-foreground" />
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" className="max-h-[min(420px,70vh)] w-72 overflow-y-auto">
          {hasModel ? (
            <DropdownMenuItem className="text-[13px]" disabled>
              <Check className="size-3.5" /> {modelName}
            </DropdownMenuItem>
          ) : (
            <DropdownMenuItem className="text-[13px]" disabled>
              <Check className="size-3.5" /> No model loaded
            </DropdownMenuItem>
          )}

          {library.length > 0 ? (
            <>
              <DropdownMenuSeparator />
              {library.map((meta) => {
                const active = meta.model_id === backendModelId;
                const label = displayName(meta.original_filename);
                return (
                  <DropdownMenuItem
                    key={meta.model_id}
                    className={cn(
                      "group justify-between gap-2 text-[13px]",
                      loadingId === meta.model_id && "opacity-60",
                    )}
                    disabled={loadingId !== null}
                    onSelect={(e) => {
                      e.preventDefault();
                      void loadCached(meta);
                      setLibraryOpen(false);
                    }}
                  >
                    <span className="flex min-w-0 flex-1 items-center gap-2">
                      {active ? (
                        <Check className="size-3.5 shrink-0" />
                      ) : (
                        <span className="size-3.5 shrink-0" aria-hidden />
                      )}
                      <span className="truncate" title={meta.original_filename}>
                        {label}
                      </span>
                    </span>
                    <button
                      type="button"
                      aria-label={`Delete ${label}`}
                      className="shrink-0 rounded p-0.5 text-muted-foreground opacity-70 hover:bg-destructive/15 hover:text-destructive"
                      onClick={(ev) => {
                        ev.preventDefault();
                        ev.stopPropagation();
                        void removeCached(meta, ev.nativeEvent);
                      }}
                      onPointerDown={(ev) => {
                        ev.preventDefault();
                        ev.stopPropagation();
                      }}
                    >
                      <X className="size-3.5" />
                    </button>
                  </DropdownMenuItem>
                );
              })}
            </>
          ) : null}

          <DropdownMenuSeparator />
          <DropdownMenuItem className="text-[13px]" onSelect={() => setIngestOpen(true)}>
            Open model…
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>

      <button
        type="button"
        aria-label="Re-extract from the cached IFC and clear removals and reviews"
        title="Re-extract the cached file, and clear removals and review ticks"
        disabled={!backendModelId || rebuilding || loadingId !== null}
        className="rounded-[5px] p-1.5 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:pointer-events-none disabled:opacity-40"
        onClick={() => void rebuildCurrent()}
      >
        <RefreshCw aria-hidden className={cn("size-3.5", rebuilding && "animate-spin")} />
      </button>

      <p
        className={
          viewerStatusKind === "error"
            ? "hidden min-w-0 flex-1 truncate text-[12px] text-destructive sm:block"
            : viewerStatusKind === "loading"
              ? "hidden min-w-0 flex-1 truncate text-[12px] text-amber-600 dark:text-amber-400 sm:block"
              : "hidden min-w-0 flex-1 truncate text-[12px] text-muted-foreground sm:block"
        }
        title={viewerStatus}
      >
        {viewerStatus}
        {viewerStatusKind === "loading" && !statusAlreadyTimed ? ` ${loadingSeconds}s` : ""}
      </p>

      <div className="ml-auto flex items-center gap-1.5">
        {hasModel ? (
          <ShareRouteButton navmeshRoute={navmeshRoute} footprintsDocument={footprintsDocument} />
        ) : null}
        <ThemeToggle />
      </div>
    </header>
  );
}
