import { useEffect, useMemo, useRef, useState } from "react";
import { Check, ChevronDown, FolderOpen, Layers, Maximize2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { buildModelGraph, getModelGraph } from "@/api/models";
import { useModelData, useViewport } from "@/state/infer-store";
import { useAppTheme } from "@/hooks/use-app-theme";
import {
  buildGraphLayout,
  deriveStoreyBands,
  graphPalette,
  graphScopedToLevel,
  floorReflowCenters,
  LEVEL_GRAPH_ROOM_LIMIT,
  memberSprings,
  rightHandGrid,
  spaceCount as countSpaces,
  withLevelHops,
  type GraphLayout,
  type ReflowBox,
} from "@/lib/graph-layout";
import { layoutMembersAsync } from "@/lib/graph-layout-worker-client";
import { useElapsedSeconds } from "@/lib/use-elapsed-seconds";
import { legacyNestedParentIds } from "@/lib/legacy-nested";
import { exclusionNodeLabel, toastExclusionToggle } from "@/lib/exclusion-toast";
import { RecalcModeControl } from "@/components/floorplan/RecalcModeControl";
import { NestedReviewList } from "@/components/floorplan/NestedReviewList";
import { toast } from "sonner";
import {
  createCytoscapeRuntime,
  type CytoscapeRuntime,
} from "@/viewer/cytoscape-runtime";
import type { SpaceFootprint } from "@/types/footprints";
import type { GraphVariant } from "@/types/graph";
import { cn } from "@/lib/utils";
import { GLASS } from "@/lib/floating-panel";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

const EMPTY = "—";
const EMPTY_LAYOUT: GraphLayout = { nodes: [], edges: [], width: 1, height: 1, cellW: 1, cellH: 1 };

/** Orange ring: contained children exist, but they cover less than half the parent. */
function stampLegacyNested(layout: GraphLayout, spaces: SpaceFootprint[] | undefined): void {
  if (!spaces?.length) return;
  const onLayout = new Set<string>();
  for (const node of layout.nodes) {
    if (node.kind === "space" && node.id.startsWith("space:")) {
      onLayout.add(node.id.slice("space:".length));
    }
  }
  if (onLayout.size === 0) return;
  const legacy = legacyNestedParentIds(spaces.filter((space) => onLayout.has(space.global_id)));
  for (const node of layout.nodes) {
    if (node.kind !== "space" || node.nestedParent || !node.id.startsWith("space:")) continue;
    if (legacy.has(node.id.slice("space:".length))) node.legacyNested = true;
  }
}

const VARIANT_OPTIONS: { id: GraphVariant; label: string }[] = [
  { id: "ifc", label: "IFC relations" },
  { id: "geometry", label: "Geometry rules" },
];

export function GraphViewer({ className }: { className?: string }) {
  const {
    connectivityGraph,
    entitiesExtract,
    footprintsDocument,
    backendModelId,
    graphSource,
    setConnectivityRoute,
    setConnectivityGraphOnly,
    excludedNodeIds,
    toggleExcludedNode,
    excludedEdgeIds,
    toggleExcludedEdge,
    replaceExcluded,
    navmeshRoute,
    geometryBusy,
    recalcMode,
  } = useModelData();
  const {
    activeStoreyId,
    setActiveStoreyId,
    selectedElementIds,
    focusedElementId,
    selectElement,
    setFocusedElementId,
    setIngestOpen,
  } = useViewport();
  const theme = useAppTheme();
  const graph = connectivityGraph;
  const hasGraph = Boolean(graph && graph.nodes.length > 0);
  const palette = graphPalette(theme);

  const [variant, setVariant] = useState<GraphVariant>(
    () => connectivityGraph?.variant ?? "ifc",
  );
  const [variantBusy, setVariantBusy] = useState(false);
  const recalcSeconds = useElapsedSeconds(variantBusy || geometryBusy);
  const [variantError, setVariantError] = useState<string | null>(null);

  const bands = useMemo(
    () => (graph ? deriveStoreyBands(graph, entitiesExtract) : []),
    [graph, entitiesExtract],
  );

  const rooms = graph ? countSpaces(graph) : 0;
  const levelScoped = rooms > LEVEL_GRAPH_ROOM_LIMIT;
  const displayStoreyId = useMemo(() => {
    const storeys = footprintsDocument?.storeys ?? [];
    if (activeStoreyId !== "all" && storeys.some((s) => s.global_id === activeStoreyId)) {
      return activeStoreyId;
    }
    if (storeys[0]?.global_id) return storeys[0].global_id;
    return bands.find((b) => b.id !== "__none__")?.id ?? null;
  }, [activeStoreyId, footprintsDocument, bands]);

  const levelSlice = useMemo(() => {
    if (!graph || !levelScoped || !displayStoreyId) return null;
    let slice;
    try {
      slice = graphScopedToLevel(graph, displayStoreyId, bands);
    } catch (err) {
      console.error(err);
      return null;
    }
    if (slice.graph.nodes.some((n) => n.kind === "space")) return slice;
    // A storey id that matches the plan but no graph node leaves the canvas
    // empty while the legend still counts the whole building. Use a level
    // that actually has rooms.
    const fallback = bands.find(
      (b) =>
        b.id !== "__none__" &&
        graph.nodes.some((n) => n.kind === "space" && n.storey_global_id === b.id),
    );
    if (!fallback || fallback.id === displayStoreyId) return slice;
    try {
      return graphScopedToLevel(graph, fallback.id, bands);
    } catch (err) {
      console.error(err);
      return slice;
    }
  }, [graph, levelScoped, displayStoreyId, bands]);

  // Exclusion is not a dependency. Positions do not move when a room is
  // removed, and Cytoscape paints the dash itself. Rebuilding this layout
  // on the click walked the whole open level before the browser could paint.
  // The ids are still read when the level or the graph changes, so a fresh
  // layout picks up whatever is removed at that moment.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const layoutResult = useMemo(() => {
    if (!graph || !hasGraph) return { layout: null as GraphLayout | null, error: null as string | null };
    try {
      // A failed level slice must not fall through to the whole building.
      // That sim is what freezes the tab on a large model.
      if (levelScoped && !levelSlice) {
        return {
          layout: null as GraphLayout | null,
          error: "Could not prepare this level",
        };
      }
      const source = levelSlice?.graph ?? graph;
      const sliceStoreyId =
        levelSlice?.graph.nodes.find((n) => n.kind === "space")?.storey_global_id ??
        displayStoreyId;
      const sourceBands =
        levelSlice && sliceStoreyId
          ? bands.filter((b) => b.id === sliceStoreyId)
          : bands;
      const built = buildGraphLayout(
        source,
        sourceBands.length ? sourceBands : bands,
        excludedNodeIds,
        excludedEdgeIds,
      );
      const laidOut = levelSlice ? withLevelHops(built, levelSlice.hops) : built;
      // Orange rings are a hint. A failure here must not throw away the layout
      // and leave the canvas empty.
      try {
        stampLegacyNested(laidOut, footprintsDocument?.spaces);
      } catch (err) {
        console.error(err);
      }
      return { layout: laidOut, error: null as string | null };
    } catch (err) {
      // This runs during render. An uncaught throw here unmounts the whole app,
      // which is the "the site crashed when I opened the graph" failure.
      console.error(err);
      return {
        layout: null as GraphLayout | null,
        error: err instanceof Error ? err.message : "Failed to lay out the graph",
      };
    }
  }, [graph, bands, hasGraph, levelSlice, displayStoreyId, footprintsDocument]);
  const layout = layoutResult.layout;
  const layoutError = layoutResult.error;

  /**
   * Positions and edge identity only. Exclusion is painted separately so a
   * remove does not destroy and recreate every Cytoscape element.
   */
  const layoutStructureKey = useMemo(() => {
    if (!layout?.nodes.length) return "";
    let h = 2166136261;
    const mix = (text: string) => {
      for (let i = 0; i < text.length; i++) {
        h ^= text.charCodeAt(i);
        h = Math.imul(h, 16777619);
      }
    };
    for (const n of layout.nodes) {
      mix(n.id);
      mix(String(Math.round(n.x)));
      mix(String(Math.round(n.y)));
      mix(n.legacyNested ? "L" : "");
    }
    for (const e of layout.edges) {
      mix(e.id);
      mix(e.inferred ? "1" : "0");
      mix(e.heal ?? "");
    }
    return `${layout.nodes.length}:${layout.edges.length}:${h >>> 0}:${variant}`;
  }, [layout, variant]);

  const hostRef = useRef<HTMLDivElement | null>(null);
  const runtimeRef = useRef<CytoscapeRuntime | null>(null);
  const layoutRef = useRef<GraphLayout | null>(null);
  const themeRef = useRef(theme);
  const fittedGraphIdRef = useRef<string | null>(null);
  const toggleExcludedRef = useRef(toggleExcludedNode);
  toggleExcludedRef.current = toggleExcludedNode;
  const toggleExcludedEdgeRef = useRef(toggleExcludedEdge);
  toggleExcludedEdgeRef.current = toggleExcludedEdge;
  const excludedNodeIdsRef = useRef(excludedNodeIds);
  excludedNodeIdsRef.current = excludedNodeIds;
  const excludedEdgeIdsRef = useRef(excludedEdgeIds);
  excludedEdgeIdsRef.current = excludedEdgeIds;
  const graphRef = useRef(graph);
  graphRef.current = graph;
  const selectElementRef = useRef(selectElement);
  selectElementRef.current = selectElement;
  const setActiveStoreyIdRef = useRef(setActiveStoreyId);
  setActiveStoreyIdRef.current = setActiveStoreyId;
  const setFocusedElementIdRef = useRef(setFocusedElementId);
  setFocusedElementIdRef.current = setFocusedElementId;
  const [engineReady, setEngineReady] = useState(false);
  const [cyError, setCyError] = useState<string | null>(null);
  const [boot, setBoot] = useState(0);
  /** Circle centre to restore a room to while Pause is holding the arrangement. */
  const parkedHomeRef = useRef(new Map<string, { x: number; y: number }>());
  const reflowGenRef = useRef(0);
  const reflowLayoutKeyRef = useRef("");
  const reflowGraphIdRef = useRef<string | null>(null);
  /** Last arrangement we put on screen, so a geometry refresh can snap back. */
  const reflowAppliedRef = useRef(new Map<string, { x: number; y: number }>());
  const reflowSigRef = useRef(new Map<string, string>());
  /** Removal set last handled. A geometry refresh must not count as a new slide. */
  const removalKeyRef = useRef<string | null>(null);
  /** A Live edit still owes its circle animation after a geometry refresh. */
  const pendingSlideRef = useRef<string | null>(null);
  /**
   * A restored room is back on screen before its links return. The circle
   * waits for that graph, then eases once. Simulating earlier parks the room
   * with no doors, and the healed links then pop it into place.
   */
  const awaitHealRef = useRef<{ key: string; layoutKey: string } | null>(null);
  const geometryBusyRef = useRef(geometryBusy);
  geometryBusyRef.current = geometryBusy;
  const [healPass, setHealPass] = useState(0);
  const modeWasRef = useRef(recalcMode);

  layoutRef.current = layout;
  themeRef.current = theme;
  const graphId = graph
    ? `${graph.model_id}:${variant}:${levelScoped ? (displayStoreyId ?? "level") : "all"}`
    : null;

  const remainingNestedIds = useMemo(() => {
    if (!graph || variant !== "geometry") return [];
    return graph.nodes
      .filter((n) => n.kind === "space" && n.nested_parent && !excludedNodeIds.has(n.id))
      .map((n) => n.id);
  }, [graph, variant, excludedNodeIds]);

  const removeAllNested = () => {
    if (!remainingNestedIds.length) return;
    const prevNodes = excludedNodeIds;
    const prevEdges = excludedEdgeIds;
    const next = new Set(excludedNodeIds);
    for (const id of remainingNestedIds) next.add(id);
    replaceExcluded(next, excludedEdgeIds);
    const n = remainingNestedIds.length;
    toast(`Removed ${n} nested space${n === 1 ? "" : "s"}`, {
      action: {
        label: "Undo",
        onClick: () => replaceExcluded(prevNodes, prevEdges),
      },
    });
  };

  const spaceCount = useMemo(
    () =>
      graph
        ? graph.nodes.filter((n) => n.kind === "space" && !excludedNodeIds.has(n.id)).length
        : 0,
    [graph, excludedNodeIds],
  );

  // Sync dropdown when a new model is ingested (defaults to IFC).
  useEffect(() => {
    if (!connectivityGraph) {
      setVariant("ifc");
      return;
    }
    if (connectivityGraph.variant) setVariant(connectivityGraph.variant);
  }, [connectivityGraph?.model_id]);

  const loadVariant = async (next: GraphVariant) => {
    if (!backendModelId) {
      setVariantError("Ingest a model to switch graph variants.");
      return;
    }
    setVariantBusy(true);
    setVariantError(null);
    try {
      let g;
      try {
        g = await getModelGraph(backendModelId, next);
      } catch {
        g = await buildModelGraph(backendModelId, next);
      }
      setConnectivityGraphOnly(g);
      setVariant(next);
      fittedGraphIdRef.current = null;
      runtimeRef.current?.fit();
    } catch (err) {
      setVariantError(err instanceof Error ? err.message : "Failed to load graph variant");
    } finally {
      setVariantBusy(false);
    }
  };

  // Room→room routing moved to floorplan navmesh click-to-click.
  useEffect(() => {
    setConnectivityRoute(null);
  }, [graphId, setConnectivityRoute]);

  // Boot Cytoscape once — same pattern as InferModelViewport / That Open.
  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;

    let disposed = false;

    void (async () => {
      try {
        const runtime = await createCytoscapeRuntime(host, themeRef.current, {
          cancelled: () => disposed || hostRef.current !== host,
        });
        if (disposed || hostRef.current !== host) {
          runtime.destroy();
          return;
        }
        runtimeRef.current = runtime;
        runtime.onSpaceTap((id) => {
          selectElementRef.current(id);
        });
        runtime.onLevelHop((storeyId) => {
          setActiveStoreyIdRef.current(storeyId);
        });
        runtime.onEdgeTap((id) => {
          selectElementRef.current(`portal:${id}`);
        });
        runtime.onBackgroundTap(() => {
          setFocusedElementIdRef.current(null);
        });
        runtime.onNodeCxtTap((id) => {
          const wasExcluded = excludedNodeIdsRef.current.has(id);
          toggleExcludedRef.current(id);
          const node = graphRef.current?.nodes.find((n) => n.id === id);
          toastExclusionToggle({
            label: exclusionNodeLabel(id, node?.name),
            wasExcluded,
            kind: "node",
            onUndo: () => toggleExcludedRef.current(id),
          });
        });
        runtime.onEdgeCxtTap((id) => {
          const wasExcluded = excludedEdgeIdsRef.current.has(id);
          toggleExcludedEdgeRef.current(id);
          const layoutEdge = layoutRef.current?.edges.find((e) => e.id === id);
          const sourceName = graphRef.current?.nodes.find((n) => n.id === layoutEdge?.source)?.name;
          const targetName = graphRef.current?.nodes.find((n) => n.id === layoutEdge?.target)?.name;
          const label =
            sourceName?.trim() && targetName?.trim()
              ? `${sourceName.trim()} ↔ ${targetName.trim()}`
              : "Connection";
          toastExclusionToggle({
            label,
            wasExcluded,
            kind: "edge",
            onUndo: () => toggleExcludedEdgeRef.current(id),
          });
        });
        runtime.setTheme(themeRef.current);
        // Layout + fit come only from the layout effect — avoid a double setLayout
        // race that cancels the first fit and re-frames while the user zooms.
        setEngineReady(true);
        setCyError(null);
      } catch (err) {
        if (disposed || (err instanceof Error && err.message === "cancelled")) return;
        console.error(err);
        setCyError(err instanceof Error ? err.message : "Failed to init graph viewer");
        setEngineReady(false);
      }
    })();

    return () => {
      disposed = true;
      runtimeRef.current?.destroy();
      runtimeRef.current = null;
      setEngineReady(false);
    };
  }, [boot]);

  useEffect(() => {
    if (!engineReady || !runtimeRef.current) return;
    try {
      runtimeRef.current.setTheme(theme);
    } catch (err) {
      console.error(err);
      setCyError(err instanceof Error ? err.message : "Failed to restyle the graph");
    }
  }, [theme, engineReady]);

  useEffect(() => {
    if (!engineReady || !runtimeRef.current) return;
    const runtime = runtimeRef.current;
    const next = layoutRef.current ?? EMPTY_LAYOUT;
    const id = graphId ?? (next.nodes.length ? "layout" : null);
    // Do not mark the graph fitted until the nodes are actually on screen.
    // Marking it early made the next draw keep a camera that was looking at nothing.
    const unseen = !runtime.hasFittedOnScreen();
    const shouldFit = Boolean(next.nodes.length && id && (id !== fittedGraphIdRef.current || unseen));
    try {
      runtime.setLayout(next, {
        fit: shouldFit,
        onFitted: () => {
          if (id) fittedGraphIdRef.current = id;
        },
      });
    } catch (err) {
      console.error(err);
      setCyError(err instanceof Error ? err.message : "Failed to draw the graph");
    }
  }, [layoutStructureKey, engineReady, graphId]);

  // A finished boot can still leave this div with no canvas: a late init
  // destroys the live one, and the legend keeps counting rooms. Draw again.
  useEffect(() => {
    if (!engineReady) return;
    const expected = layoutRef.current?.nodes.length ?? 0;
    if (!expected) return;
    const timer = window.setTimeout(() => {
      const host = hostRef.current;
      if (!host) return;
      const cy = (host as HTMLElement & {
        _cyreg?: { cy?: { nodes: () => { length: number }; destroyed?: () => boolean } };
      })._cyreg?.cy;
      const drawn = cy && !cy.destroyed?.() ? cy.nodes().length : 0;
      if (drawn > 0) return;
      if (boot >= 2) {
        setCyError("The graph canvas did not draw");
        return;
      }
      setBoot(boot + 1);
    }, 800);
    return () => window.clearTimeout(timer);
  }, [engineReady, layoutStructureKey, boot]);

  // After setLayout, so a fresh canvas is not painted and then thrown away.
  useEffect(() => {
    if (!engineReady || !runtimeRef.current) return;
    try {
      runtimeRef.current.setExcluded(excludedNodeIds, excludedEdgeIds);
    } catch (err) {
      console.error(err);
    }
  }, [excludedNodeIds, excludedEdgeIds, engineReady, layoutStructureKey, graphId]);

  // Slide removed rooms into the side grid immediately. Live then recomputes
  // that floor without them; Pause leaves the circle where it is.
  useEffect(() => {
    const runtime = runtimeRef.current;
    const layout = layoutRef.current;
    const graphNow = graphRef.current;
    // Pause then Live uses the links already in hand, same as a remove while
    // already Live. The geometry call still runs afterward and must not
    // replay this slide.
    const enteringLive = modeWasRef.current !== "auto" && recalcMode === "auto";
    modeWasRef.current = recalcMode;
    const removalKey = `${[...excludedNodeIds].sort().join("\0")}\0${[...excludedEdgeIds].sort().join("\0")}`;
    const removalChanged = removalKeyRef.current !== null && removalKeyRef.current !== removalKey;
    removalKeyRef.current = removalKey;
    if ((removalChanged || enteringLive) && recalcMode === "auto") {
      pendingSlideRef.current = removalKey;
    }

    if (!engineReady || !runtime || !layout?.nodes.length || !graphNow) return;

    // A new level is a different drawing. A geometry refresh of this level is
    // not: the opening circle gets redrawn underneath the arrangement already
    // on screen, and replaying the slide from there is the second animation.
    if (reflowGraphIdRef.current !== graphId) {
      reflowGraphIdRef.current = graphId;
      parkedHomeRef.current = new Map();
      reflowSigRef.current = new Map();
      reflowAppliedRef.current = new Map();
      awaitHealRef.current = null;
    }
    const layoutRebuilt = reflowLayoutKeyRef.current !== layoutStructureKey;
    reflowLayoutKeyRef.current = layoutStructureKey;

    const storeyOf = new Map(graphNow.nodes.map((n) => [n.id, n.storey_global_id ?? null]));
    const boxes: ReflowBox[] = [];
    for (const node of layout.nodes) {
      if (node.kind === "label") continue;
      boxes.push({
        id: node.id,
        kind: node.kind,
        x: node.x,
        y: node.y,
        w: node.w,
        h: node.h,
        storeyId: storeyOf.get(node.id) ?? null,
      });
    }
    const byId = new Map(boxes.map((n) => [n.id, n]));
    const parkedIds = new Set<string>();
    for (const id of excludedNodeIds) {
      const box = byId.get(id);
      if (box && (box.kind === "space" || box.kind === "stair" || box.kind === "lift")) parkedIds.add(id);
    }

    const homes = parkedHomeRef.current;
    for (const id of parkedIds) {
      if (homes.has(id)) continue;
      const box = byId.get(id);
      // Read before the snap below. A refresh has just put the room back on
      // its opening spot, which is the right place to return it to.
      const center = runtime.readCenter(id);
      if (center) homes.set(id, center);
      else if (box) homes.set(id, { x: box.x + box.w / 2, y: box.y + box.h / 2 });
    }
    const remember = (moves: Array<{ id: string; x: number; y: number }>) => {
      for (const move of moves) reflowAppliedRef.current.set(move.id, { x: move.x, y: move.y });
    };
    // setLayout just put every node back on the opening circle. Put the
    // arrangement back before the browser paints, including when a later
    // ease is still owed — skipping this is the flash before the jump.
    if (layoutRebuilt && !removalChanged) {
      const applied = reflowAppliedRef.current;
      const snap: Array<{ id: string; x: number; y: number }> = [];
      for (const id of [...applied.keys()]) {
        if (!byId.has(id)) applied.delete(id);
      }
      for (const [id, p] of applied) snap.push({ id, x: p.x, y: p.y });
      if (snap.length) runtime.moveNodes(snap, false);
    }
    const restored: Array<{ id: string; x: number; y: number }> = [];
    for (const [id, home] of homes) {
      if (parkedIds.has(id)) continue;
      restored.push({ id, x: home.x, y: home.y });
      homes.delete(id);
    }
    if (restored.length) {
      awaitHealRef.current = { key: removalKey, layoutKey: layoutStructureKey };
    } else if (awaitHealRef.current && awaitHealRef.current.key !== removalKey) {
      awaitHealRef.current = null;
    }

    const centerOf = (node: ReflowBox) => {
      const restoredAt = restored.find((move) => move.id === node.id);
      if (restoredAt) return restoredAt;
      const live = runtime.readCenter(node.id);
      if (live) return live;
      return { x: node.x + node.w / 2, y: node.y + node.h / 2 };
    };
    const occupied = boxes
      .filter((n) => !parkedIds.has(n.id))
      .map((n) => {
        const center = centerOf(n);
        return { x: center.x - n.w / 2, y: center.y - n.h / 2, w: n.w, h: n.h };
      });
    const parkedBoxes = [...parkedIds].map((id) => {
      const node = byId.get(id)!;
      const laid = layout.nodes.find((n) => n.id === id);
      return { id, label: laid?.label ?? id, w: node.w, h: node.h };
    });
    const gutterMoves = rightHandGrid(occupied, parkedBoxes).map((slot) => {
      const node = byId.get(slot.id)!;
      return { id: slot.id, x: slot.x + node.w / 2, y: slot.y + node.h / 2 };
    });
    const slide = pendingSlideRef.current === removalKey;
    const departing = [...restored, ...gutterMoves].filter((move) => {
      const aimed = reflowAppliedRef.current.get(move.id);
      if (aimed) {
        const ax = aimed.x - move.x;
        const ay = aimed.y - move.y;
        if (ax * ax + ay * ay <= 1) return false;
      }
      const at = runtime.readCenter(move.id);
      if (!at) return true;
      const dx = at.x - move.x;
      const dy = at.y - move.y;
      return dx * dx + dy * dy > 1;
    });
    try {
      if (departing.length) runtime.moveNodes(departing, slide);
      remember([...restored, ...gutterMoves]);
      if (slide && departing.length) {
        window.setTimeout(() => runtimeRef.current?.revealIfAutomatic(), 200);
      }
    } catch (err) {
      console.error(err);
    }

    if (recalcMode !== "auto") {
      pendingSlideRef.current = null;
      reflowGenRef.current += 1;
      return;
    }

    // Restored rooms slide home immediately. Their doors are missing until
    // the geometry call returns, so the circle stays put and eases once then.
    if (awaitHealRef.current?.key === removalKey) {
      const linksBack = awaitHealRef.current.layoutKey !== layoutStructureKey;
      if (!linksBack) {
        pendingSlideRef.current = removalKey;
        if (geometryBusy) {
          reflowGenRef.current += 1;
          return;
        }
        const gen = ++reflowGenRef.current;
        const timer = window.setTimeout(() => {
          if (gen !== reflowGenRef.current) return;
          if (geometryBusyRef.current) return;
          if (awaitHealRef.current?.key !== removalKey) return;
          awaitHealRef.current = null;
          setHealPass((n) => n + 1);
        }, 80);
        return () => {
          window.clearTimeout(timer);
          reflowGenRef.current += 1;
        };
      }
      awaitHealRef.current = null;
      pendingSlideRef.current = removalKey;
    }

    const storeys = new Set<string>();
    for (const box of boxes) {
      if (box.kind === "space" && box.storeyId) storeys.add(box.storeyId);
    }
    const jobs: Array<{
      storeyId: string;
      activeIds: string[];
      springs: Array<{ source: string; target: string }>;
      sig: string;
    }> = [];
    for (const storeyId of storeys) {
      const spaces = boxes.filter((n) => n.kind === "space" && n.storeyId === storeyId);
      const activeIds = spaces.filter((n) => !parkedIds.has(n.id)).map((n) => n.id);
      if (!activeIds.length) continue;
      const springs = memberSprings(layout.edges, new Set(activeIds), excludedEdgeIds);
      const sig = `${[...activeIds].sort().join("\0")}#${springs
        .map((edge) =>
          edge.source < edge.target ? `${edge.source}|${edge.target}` : `${edge.target}|${edge.source}`,
        )
        .sort()
        .join("\0")}`;
      const touched =
        spaces.some((n) => parkedIds.has(n.id)) ||
        layout.edges.some(
          (edge) =>
            excludedEdgeIds.has(edge.id) &&
            (storeyOf.get(edge.source) === storeyId || storeyOf.get(edge.target) === storeyId),
        );
      const previous = reflowSigRef.current.get(storeyId);
      // The opening arrangement already includes every room. Recompute when a
      // room or link is out, and again when the last one comes back.
      if (!touched && previous == null) continue;
      if (previous === sig) continue;
      jobs.push({ storeyId, activeIds, springs, sig });
    }
    if (!jobs.length) {
      pendingSlideRef.current = null;
      return;
    }

    const hops = layout.edges
      .filter((edge) => edge.target.startsWith("levelhop/"))
      .map((edge) => ({ id: edge.target, stairId: edge.source }));
    const gen = ++reflowGenRef.current;
    const modelId = graphNow.model_id;
    const circleSlide = pendingSlideRef.current === removalKey;
    const timer = window.setTimeout(() => {
      for (const job of jobs) {
        const { storeyId, activeIds, springs, sig } = job;
        void layoutMembersAsync(modelId, activeIds, springs)
          .then((local) => {
            if (gen !== reflowGenRef.current) return;
            if (circleSlide) pendingSlideRef.current = null;
            const current = runtimeRef.current;
            if (!current) return;
            reflowSigRef.current.set(storeyId, sig);
            const circleMoves = floorReflowCenters({
              nodes: boxes,
              storeyId,
              parkedIds,
              local,
              hops,
            }).filter((move) => !parkedIds.has(move.id));
            // The removed room is already sliding to the column. Animating it
            // again here restarts that slide. Park it once the slide finishes.
            current.moveNodes(circleMoves, circleSlide);
            const moved = new Map(circleMoves.map((move) => [move.id, move]));
            const nextOccupied = boxes
              .filter((n) => !parkedIds.has(n.id))
              .map((n) => {
                const at = moved.get(n.id) ?? current.readCenter(n.id);
                const x = at ? at.x - n.w / 2 : n.x;
                const y = at ? at.y - n.h / 2 : n.y;
                return { x, y, w: n.w, h: n.h };
              });
            const nextGutter = rightHandGrid(nextOccupied, parkedBoxes).map((slot) => {
              const node = byId.get(slot.id)!;
              return { id: slot.id, x: slot.x + node.w / 2, y: slot.y + node.h / 2 };
            });
            remember(circleMoves);
            remember(nextGutter);
            const seatGutter = () => {
              if (gen !== reflowGenRef.current) return;
              runtimeRef.current?.moveNodes(nextGutter, false);
            };
            if (circleSlide) window.setTimeout(seatGutter, 200);
            else seatGutter();
            if (circleSlide) {
              window.setTimeout(() => current.revealIfAutomatic(), 220);
            }
          })
          .catch((err) => console.error(err));
      }
    }, 50);
    return () => {
      window.clearTimeout(timer);
      reflowGenRef.current += 1;
    };
  }, [engineReady, excludedNodeIds, excludedEdgeIds, layoutStructureKey, recalcMode, graphId, geometryBusy, healPass]);

  useEffect(() => {
    if (!engineReady || !runtimeRef.current) return;
    const selected = selectedElementIds.filter(
      (id) => id.startsWith("space:") || id.startsWith("stair:") || id.startsWith("lift:"),
    );
    const selectedEdges = selectedElementIds
      .filter((id) => id.startsWith("portal:"))
      .map((id) => id.slice("portal:".length));
    // A removal clears the route, which changes graphNodeIds and reruns this.
    // The exclusion set itself must not: setPath would restyle every node.
    const pathIds = (navmeshRoute?.graphNodeIds ?? []).filter(
      (id) => !excludedNodeIdsRef.current.has(id),
    );
    const focused = focusedElementId?.startsWith("portal:")
      ? focusedElementId.slice("portal:".length)
      : focusedElementId;
    try {
      runtimeRef.current.setPath(pathIds, [], selected, selectedEdges, focused);
    } catch (err) {
      console.error(err);
    }
  }, [selectedElementIds, focusedElementId, engineReady, navmeshRoute?.graphNodeIds, layoutStructureKey, graphId]);

  return (
    <div
      className={cn(
        "relative flex h-full min-h-0 flex-col bg-background text-foreground",
        className,
      )}
    >
      <div className="relative min-h-0 min-w-0 flex-1">
        <div
          ref={hostRef}
          className="absolute inset-0 z-0 select-none overflow-hidden"
          style={{
            background: palette.bg,
            touchAction: "none",
            overscrollBehavior: "contain",
          }}
          aria-label="Connectivity graph canvas"
          title="Left-click space or link: select/deselect (multi). Right-click node: remove or restore. Right-click link: disable or restore (dashed). Pathfinding: right-click start/end on the floorplan navmesh."
        />
        <div className="pointer-events-none absolute left-2 top-2 z-50 flex flex-col items-start gap-1.5">
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button
                type="button"
                disabled={!backendModelId || variantBusy}
                className={cn(
                  GLASS,
                  "pointer-events-auto inline-flex h-8 max-w-[220px] items-center gap-1.5 px-2.5 text-[11px] text-foreground disabled:opacity-40",
                )}
                title="Select connectivity graph variant"
              >
                <span className="truncate">
                  {VARIANT_OPTIONS.find((o) => o.id === variant)?.label ?? variant}
                </span>
                <ChevronDown className="size-3.5 shrink-0 opacity-60" />
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start" className="min-w-[12rem]">
              {VARIANT_OPTIONS.map((o) => {
                const active = variant === o.id;
                return (
                  <DropdownMenuItem
                    key={o.id}
                    className="text-[12px]"
                    onSelect={() => {
                      if (o.id !== variant) void loadVariant(o.id);
                    }}
                  >
                    {active ? <Check className="size-3.5" /> : <span className="size-3.5" />}
                    {o.label}
                  </DropdownMenuItem>
                );
              })}
            </DropdownMenuContent>
          </DropdownMenu>
          {(variantBusy || geometryBusy) && (
            <span className="text-[10px] text-muted-foreground">
              {geometryBusy || (variant === "geometry" && excludedNodeIds.size > 0 && variantBusy)
                ? `Recalculating geometry… ${recalcSeconds}s`
                : `Loading variant… ${recalcSeconds}s`}
            </span>
          )}
          <RecalcModeControl />
          {variantError && (
            <span className="max-w-[240px] text-[10px] text-destructive">{variantError}</span>
          )}
        </div>
        <button
          type="button"
          onClick={() => runtimeRef.current?.fit()}
          disabled={!hasGraph || !engineReady}
          className="pointer-events-auto absolute right-2 top-2 z-50 inline-flex items-center gap-1 rounded-[6px] border border-border bg-background/90 px-2 py-1 text-[11px] text-muted-foreground shadow-sm backdrop-blur-[2px] transition-colors hover:bg-muted hover:text-foreground disabled:opacity-40"
          title="Zoom to show the entire graph"
        >
          <Maximize2 className="size-3" />
          Fit
        </button>
        {!hasGraph && (
          <div className="pointer-events-none absolute inset-0 z-10 flex flex-col items-center justify-center gap-3 px-6 text-center">
            <p className="text-sm font-medium">No graph loaded</p>
            <p className="max-w-sm text-xs text-muted-foreground">
              Open an IFC model to build the connectivity graph.
            </p>
            <Button size="sm" className="pointer-events-auto" onClick={() => setIngestOpen(true)}>
              <FolderOpen aria-hidden />
              Open model
            </Button>
          </div>
        )}
        {hasGraph && !engineReady && !cyError && (
          <div className="pointer-events-none absolute inset-0 z-10 grid place-items-center text-[13px] text-muted-foreground">
            Starting graph viewer…
          </div>
        )}
        <div className="pointer-events-none absolute bottom-2 left-2 right-2 z-50 flex flex-col items-end gap-2">
          <NestedReviewList
            storeyId={
              levelScoped
                ? (levelSlice?.graph.nodes.find((n) => n.kind === "space")?.storey_global_id ??
                  displayStoreyId)
                : null
            }
          />
          {cyError || layoutError ? (
            <div className="w-full rounded-md border border-destructive/40 bg-background/95 px-2 py-1.5 text-[11px] text-destructive backdrop-blur-sm">
              Graph render error: {cyError ?? layoutError}
            </div>
          ) : (
            <div className="flex w-full flex-wrap items-center gap-x-3 gap-y-1 rounded-md border border-border/80 bg-background/90 px-2 py-1.5 text-[11px] text-muted-foreground backdrop-blur-sm">
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <button
                  type="button"
                  className="pointer-events-auto inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-foreground transition-colors hover:bg-muted"
                >
                  <Layers className="size-3" aria-hidden />
                  Legend
                  <ChevronDown className="size-3 text-muted-foreground" aria-hidden />
                </button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="start" className="w-52 text-[12px]">
                <DropdownMenuLabel className="text-[11px] text-muted-foreground">
                  Legend
                </DropdownMenuLabel>
                <div className="flex flex-col gap-1.5 px-2 pb-2 text-foreground">
                  {variant === "geometry" ? (
                    <>
                      <div className="flex items-center gap-1.5">
                        <span className="inline-block h-0.5 w-3 bg-portal-door" /> IFC door
                      </div>
                      <div className="flex items-center gap-1.5">
                        <span className="inline-block h-0.5 w-3 bg-portal-door-heal" /> Door heal
                      </div>
                      <div className="flex items-center gap-1.5">
                        <span className="inline-block h-0.5 w-3 bg-portal-space" /> Space heal
                      </div>
                      <div className="flex items-center gap-1.5">
                        <span className="inline-block h-0.5 w-3 bg-stair-glyph" /> Stair
                      </div>
                    </>
                  ) : (
                    <div className="flex items-center gap-1.5">
                      <span className="inline-block h-0.5 w-3 bg-portal-door" /> IFC relation
                    </div>
                  )}
                  <div className="flex items-center gap-1.5">
                    <span className="inline-block size-2.5 rounded-full border-2 border-[var(--route-normal)] bg-transparent dark:border-white" />
                    Route hop
                  </div>
                  <div className="flex items-center gap-1.5">
                    <span className="inline-block size-2.5 rounded-sm bg-selection" /> Selected
                  </div>
                </div>
              </DropdownMenuContent>
            </DropdownMenu>

            <span>
              <span className="font-medium text-foreground">
                {hasGraph ? spaceCount : EMPTY}
              </span>{" "}
              rooms
            </span>
            <span>
              <span className="font-medium text-foreground">
                {hasGraph ? graph!.edges.length : EMPTY}
              </span>{" "}
              links
            </span>
            <span className="text-muted-foreground/80">
              {graphSource === "model"
                ? `Live · ${VARIANT_OPTIONS.find((o) => o.id === variant)?.label ?? variant}`
                : EMPTY}
            </span>
            {remainingNestedIds.length > 0 && (
              <button
                type="button"
                className="pointer-events-auto inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-foreground transition-colors hover:bg-muted"
                title="Remove every nested space"
                onClick={removeAllNested}
              >
                <span className="inline-block size-2 rounded-full bg-[#ef4444]" />
                {remainingNestedIds.length} nested · remove
              </button>
            )}
            {(excludedNodeIds.size > 0 || excludedEdgeIds.size > 0) && (
              <span className="min-w-0 truncate">
                {[
                  excludedNodeIds.size > 0
                    ? `${excludedNodeIds.size} node${excludedNodeIds.size === 1 ? "" : "s"} removed`
                    : null,
                  excludedEdgeIds.size > 0
                    ? `${excludedEdgeIds.size} link${excludedEdgeIds.size === 1 ? "" : "s"} disabled`
                    : null,
                ]
                  .filter(Boolean)
                  .join(" · ")}{" "}
                — right-click to restore
              </span>
            )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
