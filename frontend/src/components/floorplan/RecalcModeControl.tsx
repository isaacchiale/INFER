import { useModelData } from "@/state/infer-store";
import { GLASS } from "@/lib/floating-panel";
import { cn } from "@/lib/utils";

/**
 * Live rebuilds the room arrangement, the geometry, and the navmesh after each removal.
 * Pause holds that rebuild. Switching back to Live runs whatever is waiting.
 * Closing the graph viewer returns to Live.
 */
export function RecalcModeControl() {
  const { recalcMode, setRecalcMode } = useModelData();
  const paused = recalcMode === "manual";
  return (
    <div
      className={cn(GLASS, "pointer-events-auto inline-flex h-8 items-center overflow-hidden text-[11px]")}
    >
      <button
        type="button"
        aria-pressed={!paused}
        title="Live rebuilds the room arrangement, the geometry, and the navmesh after each removal."
        onClick={() => setRecalcMode("auto")}
        className={cn(
          "inline-flex h-8 items-center px-2.5 transition-colors",
          !paused ? "bg-muted text-foreground" : "text-muted-foreground hover:bg-muted/60 hover:text-foreground",
        )}
      >
        Live
      </button>
      <button
        type="button"
        aria-pressed={paused}
        title="Pause holds that rebuild. Removed rooms stay in the side grid."
        onClick={() => setRecalcMode("manual")}
        className={cn(
          "inline-flex h-8 items-center px-2.5 transition-colors",
          paused ? "bg-muted text-foreground" : "text-muted-foreground hover:bg-muted/60 hover:text-foreground",
        )}
      >
        Pause
      </button>
    </div>
  );
}
