/**
 * Client-only Cytoscape runtime for the graph pane.
 * Same discipline as That Open: wait for a non-zero container, own resize,
 * destroy once — do not recreate on every React state tick.
 *
 * Node positions stay in layout model space. Viewport zoom/pan (including Fit)
 * never rewrites coordinates or node sizes — only cy.zoom / cy.pan / cy.fit.
 */

import type { Core, ElementDefinition, StylesheetJson } from "cytoscape";
import {
  graphPalette,
  levelHopStoreyId,
  type GraphLayout,
  type GraphThemePalette,
} from "@/lib/graph-layout";

export type CytoscapeRuntime = {
  setLayout: (
    layout: GraphLayout,
    opts?: { fit?: boolean; onFitted?: () => void },
  ) => void;
  /** True after a fit while the pane was actually visible. */
  hasFittedOnScreen: () => boolean;
  setPath: (
    pathNodeIds: string[],
    pathEdgeIds?: string[],
    selectedNodeIds?: string[],
    selectedEdgeIds?: string[],
    /** Node or edge id the Control tray is focused on — drawn heavier than plain selection. */
    focusedId?: string | null,
  ) => void;
  setTheme: (theme: "light" | "dark") => void;
  /** Soft-remove / restore without rebuilding the graph. */
  setExcluded: (nodeIds: ReadonlySet<string>, edgeIds: ReadonlySet<string>) => void;
  /** Centres in layout space. A short slide is for the gutter; a batch is for the new circle. */
  moveNodes: (moves: Array<{ id: string; x: number; y: number }>, animate: boolean) => void;
  readCenter: (id: string) => { x: number; y: number } | null;
  /** Fit only while the user has not panned or zoomed. */
  revealIfAutomatic: () => void;
  /** Soft-remove / restore edges without rebuilding node positions. */
  setExcludedEdges: (edgeIds: ReadonlySet<string>) => void;
  resize: () => void;
  fit: () => void;
  destroy: () => void;
  onSpaceTap: (handler: (nodeId: string) => void) => void;
  /** Left-click toggle for connections (Inspector / floorplan portal selection). */
  onEdgeTap: (handler: (edgeId: string) => void) => void;
  /** Right-click toggle for spaces / stairs / lifts (including excluded grid). */
  onNodeCxtTap: (handler: (nodeId: string) => void) => void;
  /** Right-click toggle soft-remove / restore for connections. */
  onEdgeCxtTap: (handler: (edgeId: string) => void) => void;
  /** Empty canvas click — unfocus, keep selection (same as 2D viewer). */
  onBackgroundTap: (handler: () => void) => void;
  /** Click a level chip (`levelhop/…`) to switch the plan's level. */
  onLevelHop: (handler: (storeyId: string) => void) => void;
};

function stylesheet(p: GraphThemePalette): StylesheetJson {
  return [
    {
      selector: "node",
      style: {
        label: "data(label)",
        "text-valign": "center",
        "text-halign": "center",
        "font-size": 11,
        "text-wrap": "wrap",
        "text-max-width": "70",
        "background-color": p.spaceFill,
        color: p.spaceLabel,
        "border-width": 1.5,
        "border-color": p.spaceBorder,
        width: 64,
        height: 64,
        "z-index": 10,
      },
    },
    {
      selector: 'node[kind = "label"]',
      style: {
        label: "data(label)",
        "text-valign": "center",
        "text-halign": "left",
        "font-size": 13,
        "font-weight": "bold",
        color: p.label,
        "background-opacity": 0,
        "border-width": 0,
        width: 1,
        height: 1,
        "text-margin-x": 6,
        events: "no",
        "z-index": 5,
      },
    },
    {
      selector: 'node[kind = "space"]',
      style: {
        "background-color": p.spaceFill,
        color: p.spaceLabel,
        "border-color": p.spaceBorder,
        width: 64,
        height: 64,
      },
    },
    {
      selector: 'node[kind = "stair"], node[kind = "lift"], node[kind = "hop"]',
      style: {
        shape: "round-rectangle",
        "background-color": p.portalFill,
        color: p.portalLabel,
        "border-color": p.portalBorder,
        "border-width": 1.5,
        width: 80,
        height: 44,
        "font-size": 10,
      },
    },
    {
      // Old nested rule, under the current half-coverage cutoff — orange
      // circle. The red nestedParent rule below replaces this when both match.
      selector: "node[legacyNested = 1]",
      style: {
        "underlay-color": "#f97316",
        "underlay-padding": 10,
        "underlay-opacity": 0.55,
        "underlay-shape": "ellipse",
        "z-index": 44,
      },
    },
    {
      // Nested IfcSpace parents — red circle; before onPath so a hop's
      // ring wins when the parent is also on the route.
      selector: "node[nestedParent = 1]",
      style: {
        "underlay-color": "#ef4444",
        "underlay-padding": 10,
        "underlay-opacity": 0.55,
        "underlay-shape": "ellipse",
        "z-index": 45,
      },
    },
    {
      // Hop on a calculated route — outline ring only (fill unchanged).
      // Dark paper: solid white (sky selection already owns blue).
      // Light paper: route blue (black looked wrong; sky fill vs this ring
      // is enough contrast on white).
      selector: "node[onPath = 1]",
      style: {
        "underlay-color": p.pathUnderlay,
        "underlay-padding": 8,
        "underlay-opacity": 1,
        "underlay-shape": "ellipse",
        "z-index": 50,
      },
    },
    {
      // Rooms joined by the focused portal. Colour follows that link
      // (IFC door, door heal, space heal, stair). Selected rooms stay sky,
      // and the portal edge itself stays the blue selection overlay.
      selector: "node[attached = 1]",
      style: {
        "background-color": p.edge,
        color: p.spaceLabel,
        "border-color": p.edge,
        "border-width": 2,
        "z-index": 54,
      },
    },
    {
      selector: "node[attached = 1][attachedHeal = 'ifc'][selected != 1]",
      style: {
        "background-color": p.ifcDoor,
        color: "#1C1400",
        "border-color": p.ifcDoor,
      },
    },
    {
      selector: "node[attached = 1][attachedHeal = 'door'][selected != 1]",
      style: {
        "background-color": p.doorHeal,
        color: "#1C1400",
        "border-color": p.doorHeal,
      },
    },
    {
      selector: "node[attached = 1][attachedHeal = 'space'][selected != 1]",
      style: {
        "background-color": p.spaceHeal,
        color: "#052E16",
        "border-color": p.spaceHeal,
      },
    },
    {
      selector: "node[attached = 1][attachedHeal = 'stair'][selected != 1]",
      style: {
        "background-color": p.stairHeal,
        color: "#F5F3FF",
        "border-color": p.stairHeal,
      },
    },
    {
      // Click selection — sky fill (orthogonal to hop ring).
      selector: "node[selected = 1]",
      style: {
        "background-color": p.selectedFill,
        color: p.selectedLabel,
        "border-color": p.selectedFill,
        "border-width": 2,
        "z-index": 55,
      },
    },
    {
      selector: "node[excluded = 1]",
      style: {
        "background-opacity": 0.45,
        "border-style": "dashed",
        "border-width": 2,
        "border-color": p.disabled,
        opacity: 0.75,
        "z-index": 20,
      },
    },
    {
      // Excluded + selected: keep dashed “removed” look but sky selection wins.
      selector: "node[excluded = 1][selected = 1]",
      style: {
        "background-color": p.selectedFill,
        color: p.selectedLabel,
        "border-color": p.selectedFill,
        "border-style": "dashed",
        "border-width": 2,
        "background-opacity": 0.7,
        opacity: 0.9,
        "z-index": 56,
      },
    },
    {
      selector: "edge",
      style: {
        width: 3.5,
        "line-color": p.edge,
        // Bezier + step-size fans parallel edges (multiple doors between the
        // same two rooms) into distinct curves instead of stacking on one line.
        "curve-style": "bezier",
        "control-point-step-size": 28,
        "target-arrow-shape": "none",
        opacity: p.edgeOpacity,
        "z-index": 1,
        // Enlarge hit target — thin strokes are nearly impossible to right-click.
        "overlay-padding": 14,
        "overlay-opacity": 0,
        events: "yes",
      },
    },
    // Legend channels: IFC door amber, door heal pink, space heal green, stair purple.
    {
      selector: "edge[heal = 'ifc']",
      style: {
        width: 3.25,
        "line-color": p.ifcDoor,
        opacity: 0.95,
        "z-index": 2,
      },
    },
    {
      selector: "edge[heal = 'door']",
      style: {
        width: 3.25,
        "line-color": p.doorHeal,
        opacity: 0.95,
        "z-index": 2,
      },
    },
    {
      selector: "edge[heal = 'space']",
      style: {
        width: 3.25,
        "line-color": p.spaceHeal,
        opacity: 0.95,
        "z-index": 2,
      },
    },
    {
      selector: "edge[heal = 'stair']",
      style: {
        width: 3.25,
        "line-color": p.stairHeal,
        opacity: 0.95,
        "z-index": 2,
      },
    },
    {
      selector: "edge[vertical = 1]",
      style: {
        "line-style": "solid",
        "line-color": p.vertical,
        width: 2.5,
        opacity: p.verticalOpacity,
        "z-index": 1,
      },
    },
    {
      selector: "edge[vertical = 1][heal = 'stair']",
      style: {
        "line-style": "solid",
        "line-color": p.stairHeal,
        width: 2.75,
        opacity: 0.95,
        "z-index": 2,
      },
    },
    {
      selector: "edge[excluded = 1]",
      style: {
        "line-style": "dashed",
        "line-dash-pattern": [8, 6],
        opacity: 0.4,
        width: 3,
        "z-index": 0,
      },
    },
    {
      // A removed room sits in the side grid. Its links would stretch across
      // the circle, so they drop out until the room comes back.
      selector: "edge[parked = 1]",
      style: { display: "none" },
    },
    {
      // Route hop: heal-colour underlay + marching dashes in the hop-ring
      // colour (white on dark paper, route blue on light).
      selector: "edge[onPath = 1]",
      style: {
        width: 2.75,
        "line-color": p.pathUnderlay,
        "line-style": "dashed",
        "line-dash-pattern": [7, 9],
        "line-dash-offset": 0,
        "underlay-color": p.edge,
        "underlay-padding": 3.5,
        "underlay-opacity": 0.95,
        opacity: 1,
        "z-index": 999,
      },
    },
    {
      selector: "edge[onPath = 1][heal = 'ifc']",
      style: { "underlay-color": p.ifcDoor },
    },
    {
      selector: "edge[onPath = 1][heal = 'door']",
      style: { "underlay-color": p.doorHeal },
    },
    {
      selector: "edge[onPath = 1][heal = 'space']",
      style: { "underlay-color": p.spaceHeal },
    },
    {
      selector: "edge[onPath = 1][heal = 'stair']",
      style: { "underlay-color": p.stairHeal },
    },
    {
      selector: "edge[onPath = 1][vertical = 1]",
      style: { "underlay-color": p.vertical },
    },
    {
      selector: "edge[onPath = 1][vertical = 1][heal = 'stair']",
      style: { "underlay-color": p.stairHeal },
    },
    {
      // Selection uses overlay (not underlay) so it still shows on route hops
      // whose underlay is already the heal colour.
      selector: "edge[selected = 1]",
      style: {
        "overlay-color": p.selectedFill,
        "overlay-padding": 8,
        "overlay-opacity": 0.4,
        "z-index": 1000,
      },
    },
    // Focused (Control tray row) — last so it wins over selected / excluded.
    {
      selector: "node[focused = 1]",
      style: {
        "overlay-color": p.selectedFill,
        "overlay-padding": 10,
        "overlay-opacity": 0.55,
        "overlay-shape": "ellipse",
        "border-width": 5,
        "border-color": p.selectedFill,
        "z-index": 80,
      },
    },
    {
      selector: "edge[focused = 1]",
      style: {
        "overlay-color": p.selectedFill,
        "overlay-padding": 14,
        "overlay-opacity": 0.8,
        "z-index": 1100,
      },
    },
  ];
}

/** Positions in layout model space only — no container bake. */
export function layoutToCyElements(layout: GraphLayout): ElementDefinition[] {
  const elements: ElementDefinition[] = [];
  const nodeSeen = new Set<string>();
  const edgeSeen = new Set<string>();

  for (const node of layout.nodes) {
    if (nodeSeen.has(node.id)) continue;
    nodeSeen.add(node.id);
    elements.push({
      group: "nodes",
      data: {
        id: node.id,
        label: node.label,
        kind: node.kind,
        onPath: 0,
        selected: 0,
        focused: 0,
        attached: 0,
        nestedParent: node.nestedParent ? 1 : 0,
        legacyNested: node.legacyNested ? 1 : 0,
        excluded: node.excluded ? 1 : 0,
      },
      position: { x: node.x + node.w / 2, y: node.y + node.h / 2 },
      selectable:
        node.kind === "space" ||
        node.kind === "stair" ||
        node.kind === "lift" ||
        Boolean(node.excluded),
      grabbable: false,
    });
  }

  for (const edge of layout.edges) {
    if (edgeSeen.has(edge.id)) continue;
    edgeSeen.add(edge.id);
    elements.push({
      group: "edges",
      data: {
        id: edge.id,
        source: edge.source,
        target: edge.target,
        vertical: edge.vertical ? 1 : 0,
        inferred: edge.inferred ? 1 : 0,
        heal: edge.heal ?? "",
        excluded: edge.excluded ? 1 : 0,
        selected: 0,
        focused: 0,
        onPath: 0,
        parked: 0,
        /** +1 path flows source→target; −1 target→source; 0 not on path. */
        pathDir: 0,
      },
      selectable: true,
      grabbable: false,
    });
  }

  return elements;
}

/**
 * Parked panes sit at a real 640×480, off to the left. A size check alone
 * treats that hidden box as ready, and the graph is then drawn where nobody
 * can see it.
 */
function isOnScreen(el: HTMLElement): boolean {
  const rect = el.getBoundingClientRect();
  if (rect.width <= 8 || rect.height <= 8) return false;
  if (rect.right < 8 || rect.bottom < 8) return false;
  if (rect.left > window.innerWidth - 8 || rect.top > window.innerHeight - 8) return false;
  return true;
}

function waitForSize(el: HTMLElement, timeoutMs = 4000): Promise<void> {
  const ready = () => isOnScreen(el);
  if (ready()) return Promise.resolve();
  return new Promise((resolve) => {
    const started = Date.now();
    const ro = new ResizeObserver(() => {
      if (ready()) {
        ro.disconnect();
        resolve();
      }
    });
    ro.observe(el);
    const tick = () => {
      if (ready()) {
        ro.disconnect();
        resolve();
        return;
      }
      if (Date.now() - started > timeoutMs) {
        ro.disconnect();
        resolve();
        return;
      }
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
}

export async function createCytoscapeRuntime(
  container: HTMLElement,
  theme: "light" | "dark" = "dark",
  opts?: { cancelled?: () => boolean },
): Promise<CytoscapeRuntime> {
  const bootToken = {};
  const bootHost = container as HTMLElement & { __cyBoot?: object };
  bootHost.__cyBoot = bootToken;
  const cancelled = () => opts?.cancelled?.() === true || bootHost.__cyBoot !== bootToken;

  await waitForSize(container);
  if (cancelled()) throw new Error("cancelled");

  container.style.width = "100%";
  container.style.height = "100%";

  const mod = await import("cytoscape");
  if (cancelled()) throw new Error("cancelled");
  const cytoscape = mod.default;
  const palette = graphPalette(theme);
  container.style.background = palette.bg;

  const cy: Core = cytoscape({
    container,
    elements: [],
    layout: { name: "preset", fit: false },
    style: stylesheet(palette),
    minZoom: 0.02,
    maxZoom: 6,
    wheelSensitivity: 1.2,
    boxSelectionEnabled: false,
    autoungrabify: true,
    // We own wheel zoom below — Cytoscape's handler no-ops while
    // `scrollingPage` is true (any window scroll), which breaks the graph pane.
    userZoomingEnabled: false,
    pixelRatio: "auto",
  });
  // A newer open replaced this container while cytoscape() was running.
  // That call already destroyed the newer canvas. Drop this one too so the
  // newer open can start clean, instead of leaving the pane blank.
  if (cancelled()) {
    try {
      cy.destroy();
    } catch {
      /* ignore */
    }
    throw new Error("cancelled");
  }

  let lastLayout: GraphLayout | null = null;
  let lastWh = { w: 0, h: 0 };
  let userAdjustedView = false;
  let suppressViewFlag = false;
  let fitGeneration = 0;
  /** True after a fit while the pane was actually on screen. */
  let hasFittedWithSize = false;
  let onFitted: (() => void) | null = null;
  /** Set in destroy(). A fit frame can still be queued after the pane closes. */
  let destroyed = false;
  let fitFailureLogged = false;

  cy.on("pan zoom", () => {
    // A fit while the pane is still hidden also fires pan. That must not
    // count as the user moving the camera, or the first real view never fits.
    if (!suppressViewFlag && hasFittedWithSize) userAdjustedView = true;
  });

  // Same step as FloorplanViewer — Cytoscape's pow(10, delta/250) was extreme
  // on Windows mice (deltaY ≈ 100 → ~3× per notch).
  const ZOOM_STEP = 1.12;
  const onWheel = (e: WheelEvent) => {
    e.preventDefault();
    e.stopPropagation();
    if (e.deltaY === 0) return;
    userAdjustedView = true;

    try {
      cy.resize();
      cy.userPanningEnabled(true);
    } catch {
      /* ignore */
    }

    const rect = container.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) return;

    const factor = e.deltaY > 0 ? 1 / ZOOM_STEP : ZOOM_STEP;
    const level = Math.min(Math.max(cy.zoom() * factor, cy.minZoom()), cy.maxZoom());
    cy.zoom({
      level,
      renderedPosition: {
        x: e.clientX - rect.left,
        y: e.clientY - rect.top,
      },
    });
  };
  container.addEventListener("wheel", onWheel, { passive: false, capture: true });

  /**
   * cy.fit() on a box that is still tiny clamps zoom to the minimum. The rooms
   * become a speck, or land outside the pane, and the canvas looks empty.
   * That result must not count as a finished fit.
   */
  const nodesAreReadable = (): boolean => {
    try {
      const w = container.clientWidth;
      const h = container.clientHeight;
      if (w < 120 || h < 120) return false;
      const zoom = cy.zoom();
      if (!Number.isFinite(zoom) || zoom <= cy.minZoom() * 1.01) return false;
      let readable = 0;
      let real = 0;
      cy.nodes().forEach((n) => {
        if (n.data("kind") === "label") return;
        real += 1;
        const b = n.renderedBoundingBox({ includeOverlays: false, includeLabels: false });
        if (b.w < 8 || b.h < 8) return;
        if (b.x2 < 4 || b.y2 < 4 || b.x1 > w - 4 || b.y1 > h - 4) return;
        readable += 1;
      });
      if (real === 0) return cy.elements().length > 0;
      return readable >= Math.min(3, real);
    } catch {
      return false;
    }
  };

  const fitViewport = (): boolean => {
    if (destroyed || !cy.elements().length) return false;
    if (!isOnScreen(container)) return false;
    const w = container.clientWidth;
    const h = container.clientHeight;
    if (w < 120 || h < 120) return false;
    suppressViewFlag = true;
    try {
      cy.resize();
      const pad = Math.min(48, Math.floor(Math.min(w, h) / 8));
      cy.fit(cy.elements(), pad);
      if (!nodesAreReadable()) return false;
      hasFittedWithSize = true;
      const fitted = onFitted;
      onFitted = null;
      fitted?.();
      return true;
    } catch (err) {
      // The pane is often closed, or the canvas is not ready, while the fit
      // loop is still running. An uncaught throw here takes down the page.
      if (!fitFailureLogged && !destroyed) {
        fitFailureLogged = true;
        console.error(err);
      }
      return false;
    } finally {
      requestAnimationFrame(() => {
        suppressViewFlag = false;
      });
    }
  };

  /** Replace elements; never changes camera (caller restores or fits). */
  const applyLayoutToCy = (layout: GraphLayout) => {
    const w = Math.max(container.clientWidth, 1);
    const h = Math.max(container.clientHeight, 1);
    lastWh = { w, h };
    const elements = layoutToCyElements(layout);

    suppressViewFlag = true;
    try {
      cy.batch(() => {
        cy.elements().remove();
        if (!elements.length) return;
        try {
          cy.add(elements);
        } catch (err) {
          // One bad edge used to wipe the draw that had just cleared the canvas.
          console.error(err);
          const nodes = elements.filter((el) => el.group === "nodes");
          const edges = elements.filter((el) => el.group !== "nodes");
          if (nodes.length) cy.add(nodes);
          for (const edge of edges) {
            try {
              cy.add(edge);
            } catch {
              /* skip the edge that cytoscape rejected */
            }
          }
        }
      });
      cy.resize();
    } finally {
      requestAnimationFrame(() => {
        suppressViewFlag = false;
      });
    }
  };

  const resize = () => {
    try {
      const w = container.clientWidth;
      const h = container.clientHeight;
      // Stale container metrics make pan/extents wrong after split resize.
      cy.resize();
      cy.userPanningEnabled(true);
      if (!lastLayout?.nodes.length) {
        lastWh = { w, h };
        return;
      }
      const sizeChanged = Math.abs(w - lastWh.w) > 4 || Math.abs(h - lastWh.h) > 4;
      lastWh = { w, h };
      // A fit that ran while the pane was hidden, or that left the rooms
      // outside the box, must run again. Size staying the same is not a reason
      // to keep that camera.
      if (!hasFittedWithSize || !nodesAreReadable()) {
        if (!userAdjustedView || !hasFittedWithSize) fitViewport();
        return;
      }
      if (sizeChanged && !userAdjustedView) {
        fitViewport();
      }
    } catch {
      /* ignore */
    }
  };

  const ro = new ResizeObserver(() => resize());
  ro.observe(container);
  window.addEventListener("resize", resize);
  // Docking the pane moves it onto the screen without always changing its
  // pixel size. ResizeObserver misses that, so the hidden fit would stick.
  const io = new IntersectionObserver((entries) => {
    if (entries.some((entry) => entry.isIntersecting)) resize();
  });
  io.observe(container);

  /** Marching dash offset for on-path edges (floorplan-style flow cue). */
  const PATH_DASH_PERIOD = 18;
  let pathDashOffset = 0;
  /** When no route is drawn, selection only touches the ids that changed. */
  let selectionIsLocal = true;
  let paintedSelected = new Set<string>();
  let paintedSelectedEdges = new Set<string>();
  let paintedFocused: string | null = null;
  /** Space nodes lit because the focused portal joins them. */
  let paintedAttached = new Set<string>();
  /** Node ids last painted removed, so a toggle touches that node and its links. */
  let paintedExcludedNodes = new Set<string>();
  /** Edge ids last removed on their own (not because an endpoint was removed). */
  let paintedExcludedEdges = new Set<string>();
  let latestExcludedNodes = new Set<string>();
  let latestExcludedEdges = new Set<string>();
  let pathAnimRaf = 0;
  const prefersReducedMotion =
    typeof window !== "undefined" &&
    window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;

  const stopPathAnim = () => {
    if (pathAnimRaf) cancelAnimationFrame(pathAnimRaf);
    pathAnimRaf = 0;
    cy.edges().forEach((e) => {
      try {
        e.removeStyle("line-dash-offset");
      } catch {
        /* ignore */
      }
    });
  };

  const startPathAnim = () => {
    if (prefersReducedMotion || pathAnimRaf) return;
    const tick = () => {
      if (destroyed) {
        pathAnimRaf = 0;
        return;
      }
      const onPath = cy.edges("[onPath = 1]");
      if (onPath.length === 0) {
        pathAnimRaf = 0;
        return;
      }
      // Negative offset moves dashes source→target in Cytoscape; flip with
      // pathDir so flow always matches the route order (start → end).
      pathDashOffset = (pathDashOffset + 0.65) % PATH_DASH_PERIOD;
      onPath.forEach((e) => {
        const dir = Number(e.data("pathDir")) || 1;
        e.style("line-dash-offset", -dir * pathDashOffset);
      });
      pathAnimRaf = requestAnimationFrame(tick);
    };
    pathAnimRaf = requestAnimationFrame(tick);
  };

  let focusGlowRaf = 0;
  const stopFocusGlow = () => {
    if (focusGlowRaf) cancelAnimationFrame(focusGlowRaf);
    focusGlowRaf = 0;
    cy.elements("[focused = 1]").forEach((el) => {
      try {
        el.removeStyle("overlay-opacity");
        el.removeStyle("overlay-padding");
      } catch {
        /* ignore */
      }
    });
  };
  const startFocusGlow = () => {
    if (prefersReducedMotion) return;
    if (cy.elements("[focused = 1]").length === 0) {
      stopFocusGlow();
      return;
    }
    if (focusGlowRaf) return;
    const t0 = performance.now();
    const tick = (now: number) => {
      if (destroyed) {
        focusGlowRaf = 0;
        return;
      }
      const focused = cy.elements("[focused = 1]");
      if (focused.length === 0) {
        focusGlowRaf = 0;
        return;
      }
      const wave = 0.5 + 0.5 * Math.sin(((now - t0) / 2400) * Math.PI * 2);
      focused.forEach((el) => {
        const opacity = 0.28 + 0.67 * wave;
        const pad = el.isEdge() ? 8 + 12 * wave : 6 + 8 * wave;
        el.style({
          "overlay-opacity": opacity,
          "overlay-padding": pad,
        });
      });
      focusGlowRaf = requestAnimationFrame(tick);
    };
    focusGlowRaf = requestAnimationFrame(tick);
  };

  let spaceHandler: ((nodeId: string) => void) | null = null;
  let edgeTapHandler: ((edgeId: string) => void) | null = null;
  let cxtHandler: ((nodeId: string) => void) | null = null;
  let edgeCxtHandler: ((edgeId: string) => void) | null = null;
  let backgroundTapHandler: (() => void) | null = null;
  let levelHopHandler: ((storeyId: string) => void) | null = null;

  const distToSeg = (
    px: number,
    py: number,
    x1: number,
    y1: number,
    x2: number,
    y2: number,
  ) => {
    const dx = x2 - x1;
    const dy = y2 - y1;
    const len2 = dx * dx + dy * dy;
    if (len2 === 0) return Math.hypot(px - x1, py - y1);
    const t = Math.max(0, Math.min(1, ((px - x1) * dx + (py - y1) * dy) / len2));
    return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
  };

  /**
   * Nodes first (rectangle bbox — stairs are wide/short, so an ellipse miss
   * used to drop the click). Edges only if the pointer is not on a node.
   * Vertical links into a stair have a fat overlay and otherwise steal the tap.
   */
  const pickGraphElement = (
    clientX: number,
    clientY: number,
  ): { kind: "node" | "edge"; id: string } | null => {
    const rect = container.getBoundingClientRect();
    const x = clientX - rect.left;
    const y = clientY - rect.top;
    let bestNode: { id: string; area: number } | null = null;
    for (const n of cy.nodes()) {
      if (n.data("kind") === "label") continue;
      const bb = n.renderedBoundingBox({ includeOverlays: false, includeLabels: false });
      if (x < bb.x1 || x > bb.x2 || y < bb.y1 || y > bb.y2) continue;
      const area = Math.max(1, (bb.x2 - bb.x1) * (bb.y2 - bb.y1));
      if (!bestNode || area < bestNode.area) bestNode = { id: n.id(), area };
    }
    if (bestNode) return { kind: "node", id: bestNode.id };
    let bestEdge: { id: string; dist: number } | null = null;
    for (const e of cy.edges()) {
      const src = e.renderedSourceEndpoint();
      const tgt = e.renderedTargetEndpoint();
      const mid = e.renderedMidpoint();
      const d = Math.min(
        distToSeg(x, y, src.x, src.y, tgt.x, tgt.y),
        Math.hypot(x - mid.x, y - mid.y),
      );
      if (d > 16) continue;
      if (!bestEdge || d < bestEdge.dist) bestEdge = { id: e.id(), dist: d };
    }
    return bestEdge ? { kind: "edge", id: bestEdge.id } : null;
  };

  // Cytoscape `tap` often never fires (1–2px jitter = pan) and stair nodes
  // lose to overlapping vertical-edge overlays. Own left-click here.
  let pointerDown: { x: number; y: number } | null = null;
  const onPointerDown = (e: PointerEvent) => {
    if (e.button !== 0) return;
    pointerDown = { x: e.clientX, y: e.clientY };
  };
  const onPointerUp = (e: PointerEvent) => {
    if (e.button !== 0 || !pointerDown) return;
    const dx = e.clientX - pointerDown.x;
    const dy = e.clientY - pointerDown.y;
    pointerDown = null;
    if (dx * dx + dy * dy > 16) return;
    const hit = pickGraphElement(e.clientX, e.clientY);
    if (hit?.kind === "node") {
      const id = hit.id;
      const hopStorey = levelHopStoreyId(id);
      if (hopStorey) {
        levelHopHandler?.(hopStorey);
        return;
      }
      if (
        id.startsWith("space:") ||
        id.startsWith("stair:") ||
        id.startsWith("lift:")
      ) {
        spaceHandler?.(id);
      }
      return;
    }
    if (hit?.kind === "edge") {
      edgeTapHandler?.(hit.id);
      return;
    }
    backgroundTapHandler?.();
  };
  container.addEventListener("pointerdown", onPointerDown);
  container.addEventListener("pointerup", onPointerUp);

  cy.on("tap", "edge", (evt) => {
    evt.stopPropagation();
  });
  cy.on("cxttap", "node", (evt) => {
    evt.preventDefault();
    const id = String(evt.target.id());
    if (
      !id.startsWith("space:") &&
      !id.startsWith("stair:") &&
      !id.startsWith("lift:")
    ) {
      return;
    }
    cxtHandler?.(id);
  });
  // Prefer edge target; also catch bubbled cxttap when the stroke is hard to hit.
  cy.on("cxttap", "edge", (evt) => {
    evt.preventDefault();
    evt.stopPropagation();
    const id = String(evt.target.id());
    if (!id) return;
    edgeCxtHandler?.(id);
  });
  // Stop the browser context menu over the canvas (right-click restore/remove).
  container.addEventListener("contextmenu", (e) => {
    e.preventDefault();
  });

  const paintExcluded = (
    nodeIds: ReadonlySet<string>,
    edgeIds: ReadonlySet<string>,
    force = false,
  ) => {
    latestExcludedNodes = new Set(nodeIds);
    latestExcludedEdges = new Set(edgeIds);
    if (force) {
      paintedExcludedNodes = new Set();
      paintedExcludedEdges = new Set();
    }
    const nodesOff: string[] = [];
    const nodesOn: string[] = [];
    for (const id of paintedExcludedNodes) {
      if (!nodeIds.has(id)) nodesOff.push(id);
    }
    for (const id of nodeIds) {
      if (!paintedExcludedNodes.has(id)) nodesOn.push(id);
    }
    const edgesOff: string[] = [];
    const edgesOn: string[] = [];
    for (const id of paintedExcludedEdges) {
      if (!edgeIds.has(id)) edgesOff.push(id);
    }
    for (const id of edgeIds) {
      if (!paintedExcludedEdges.has(id)) edgesOn.push(id);
    }
    paintedExcludedNodes = new Set(nodeIds);
    paintedExcludedEdges = new Set(edgeIds);
    if (!nodesOff.length && !nodesOn.length && !edgesOff.length && !edgesOn.length) return;

    const refreshEdges = new Set<string>();
    const paintNode = (id: string, excluded: 0 | 1) => {
      const el = cy.getElementById(id);
      if (el.empty() || !el.isNode()) return;
      if (el.data("kind") === "label") return;
      el.data("excluded", excluded);
      el.connectedEdges().forEach((edge) => {
        refreshEdges.add(edge.id());
      });
    };
    cy.batch(() => {
      for (const id of nodesOff) paintNode(id, 0);
      for (const id of nodesOn) paintNode(id, 1);
      for (const id of edgesOff) refreshEdges.add(id);
      for (const id of edgesOn) refreshEdges.add(id);
      for (const id of refreshEdges) {
        const edge = cy.getElementById(id);
        if (edge.empty() || !edge.isEdge()) continue;
        const src = String(edge.data("source"));
        const tgt = String(edge.data("target"));
        const endpointRemoved = nodeIds.has(src) || nodeIds.has(tgt);
        edge.data("excluded", edgeIds.has(id) || endpointRemoved ? 1 : 0);
        edge.data("parked", endpointRemoved ? 1 : 0);
      }
    });
  };

  return {
    setLayout(layout, opts) {
      try {
      lastLayout = layout;
      const shouldFit = opts?.fit === true;
      if (opts?.onFitted) onFitted = opts.onFitted;
      fitGeneration += 1;
      const gen = fitGeneration;

      if (!layout.nodes.length) {
        cy.elements().remove();
        hasFittedWithSize = false;
        return;
      }

      // Draw now. A deferred draw was easy to cancel, and the cancel left the
      // canvas empty while the legend still counted the rooms.
      const prevZoom = cy.zoom();
      const prevPan = { ...cy.pan() };
      const hadElements = cy.elements().length > 0;
      applyLayoutToCy(layout);
      try {
        paintExcluded(latestExcludedNodes, latestExcludedEdges, true);
      } catch {
        /* a paint miss must not skip the fit */
      }

      // A draw that has never been framed on screen must not keep the camera
      // from an earlier hidden fit. That is the blank pane.
      if (shouldFit || !hasFittedWithSize || !nodesAreReadable()) {
        if (shouldFit) {
          userAdjustedView = false;
          hasFittedWithSize = false;
        }
        const started = performance.now();
        const tryFit = () => {
          if (destroyed || fitGeneration !== gen || lastLayout !== layout) return;
          if (fitViewport()) return;
          if (performance.now() - started > 8000) return;
          requestAnimationFrame(tryFit);
        };
        tryFit();
        return;
      }

      if (hadElements) {
        suppressViewFlag = true;
        try {
          cy.zoom(prevZoom);
          cy.pan(prevPan);
        } finally {
          requestAnimationFrame(() => {
            suppressViewFlag = false;
          });
        }
      }
      } catch (err) {
        if (!fitFailureLogged && !destroyed) {
          fitFailureLogged = true;
          console.error(err);
        }
        // A failure after the canvas was cleared used to be swallowed. The
        // legend still counted rooms and the pane stayed empty.
        let drawn = 0;
        try {
          drawn = cy.nodes().length;
        } catch {
          drawn = 0;
        }
        if (drawn === 0 && layout.nodes.length > 0) throw err;
      }
    },
    hasFittedOnScreen() {
      return hasFittedWithSize;
    },
    setPath(
      pathNodeIds,
      pathEdgeIds = [],
      selectedNodeIds = [],
      selectedEdgeIds = [],
      focusedId = null,
    ) {
      const paintAttached = (focus: string | null) => {
        const next = new Map<string, string>();
        if (focus) {
          const el = cy.getElementById(focus);
          if (!el.empty() && el.isEdge()) {
            const heal = String(el.data("heal") ?? "");
            for (const end of [el.source(), el.target()]) {
              if (end.data("kind") === "space") next.set(end.id(), heal);
            }
          }
        }
        for (const id of paintedAttached) {
          if (next.has(id)) continue;
          const node = cy.getElementById(id);
          if (node.nonempty()) {
            node.data("attached", 0);
            node.data("attachedHeal", "");
          }
        }
        for (const [id, heal] of next) {
          const node = cy.getElementById(id);
          if (node.nonempty()) {
            node.data("attachedHeal", heal);
            node.data("attached", 1);
          }
        }
        paintedAttached = new Set(next.keys());
      };
      const hasPath = pathNodeIds.length > 0 || pathEdgeIds.length > 0;
      if (!hasPath && selectionIsLocal) {
        const selected = new Set(selectedNodeIds);
        const selectedEdges = new Set(selectedEdgeIds);
        const focus = focusedId ?? null;
        cy.batch(() => {
          for (const id of paintedSelected) {
            if (selected.has(id)) continue;
            const el = cy.getElementById(id);
            if (el.nonempty()) el.data("selected", 0);
          }
          for (const id of selected) {
            const el = cy.getElementById(id);
            if (el.nonempty()) el.data("selected", 1);
          }
          for (const id of paintedSelectedEdges) {
            if (selectedEdges.has(id)) continue;
            const el = cy.getElementById(id);
            if (el.nonempty()) el.data("selected", 0);
          }
          for (const id of selectedEdges) {
            const el = cy.getElementById(id);
            if (el.nonempty()) el.data("selected", 1);
          }
          if (paintedFocused && paintedFocused !== focus) {
            const prev = cy.getElementById(paintedFocused);
            if (prev.nonempty()) prev.data("focused", 0);
          }
          if (focus) {
            const next = cy.getElementById(focus);
            if (next.nonempty()) next.data("focused", 1);
          }
        });
        paintedSelected = selected;
        paintedSelectedEdges = selectedEdges;
        paintedFocused = focus;
        paintAttached(focus);
        stopPathAnim();
        return;
      }
      selectionIsLocal = !hasPath;
      const pathNodes = new Set(pathNodeIds);
      const selected = new Set(selectedNodeIds);
      const selectedEdges = new Set(selectedEdgeIds);
      const displayPath = pathNodeIds.filter(
        (id) =>
          id.startsWith("space:") || id.startsWith("stair:") || id.startsWith("lift:"),
      );
      // Ordered hops only (a→b), not the reverse — drives dash flow direction.
      const flowForward = new Set<string>();
      for (let i = 0; i < displayPath.length - 1; i++) {
        flowForward.add(`${displayPath[i]}|${displayPath[i + 1]}`);
      }
      const edgeIds = new Set(pathEdgeIds);

      cy.batch(() => {
        cy.nodes().forEach((n) => {
          if (n.data("kind") === "label") return;
          const id = n.id();
          n.data("onPath", pathNodes.has(id) ? 1 : 0);
          n.data("selected", selected.has(id) ? 1 : 0);
          n.data("focused", focusedId === id ? 1 : 0);
        });
        cy.edges().forEach((e) => {
          const src = String(e.data("source"));
          const tgt = String(e.data("target"));
          const forward = flowForward.has(`${src}|${tgt}`);
          const reverse = flowForward.has(`${tgt}|${src}`);
          const onPath = edgeIds.has(e.id()) || forward || reverse;
          e.data("onPath", onPath ? 1 : 0);
          e.data("pathDir", forward ? 1 : reverse ? -1 : 0);
          e.data("selected", selectedEdges.has(e.id()) ? 1 : 0);
          e.data("focused", focusedId === e.id() ? 1 : 0);
        });
      });
      if (cy.edges("[onPath = 1]").length > 0) startPathAnim();
      else stopPathAnim();
      cy.elements("[focused != 1]").forEach((el) => {
        try {
          el.removeStyle("overlay-opacity");
          el.removeStyle("overlay-padding");
        } catch {
          /* ignore */
        }
      });
      startFocusGlow();
      paintedSelected = selected;
      paintedSelectedEdges = selectedEdges;
      paintedFocused = focusedId ?? null;
      paintAttached(focusedId ?? null);
    },
    setExcluded(nodeIds, edgeIds) {
      paintExcluded(nodeIds, edgeIds);
    },
    readCenter(id) {
      try {
        const el = cy.getElementById(id);
        if (el.empty() || !el.isNode()) return null;
        const p = el.position();
        if (!Number.isFinite(p.x) || !Number.isFinite(p.y)) return null;
        return { x: p.x, y: p.y };
      } catch {
        return null;
      }
    },
    moveNodes(moves, animate) {
      if (destroyed || !moves.length) return;
      suppressViewFlag = true;
      try {
        cy.batch(() => {
          for (const move of moves) {
            const el = cy.getElementById(move.id);
            if (el.empty() || !el.isNode()) continue;
            if (!Number.isFinite(move.x) || !Number.isFinite(move.y)) continue;
            if (animate) {
              el.stop();
              el.animate({
                position: { x: move.x, y: move.y },
                duration: 180,
                easing: "ease-out",
              });
            } else {
              el.position({ x: move.x, y: move.y });
            }
          }
        });
      } catch (err) {
        console.error(err);
      } finally {
        window.setTimeout(() => {
          suppressViewFlag = false;
        }, animate ? 200 : 0);
      }
    },
    revealIfAutomatic() {
      if (destroyed || userAdjustedView) return;
      fitGeneration += 1;
      const gen = fitGeneration;
      const started = performance.now();
      const tryFit = () => {
        if (destroyed || fitGeneration !== gen || userAdjustedView) return;
        if (fitViewport()) return;
        if (performance.now() - started > 2000) return;
        requestAnimationFrame(tryFit);
      };
      tryFit();
    },
    setExcludedEdges(edgeIds) {
      cy.batch(() => {
        cy.edges().forEach((e) => {
          e.data("excluded", edgeIds.has(e.id()) ? 1 : 0);
        });
      });
    },
    setTheme(next) {
      const p = graphPalette(next);
      cy.style().fromJson(stylesheet(p)).update();
      container.style.background = p.bg;
    },
    resize,
    fit() {
      userAdjustedView = false;
      hasFittedWithSize = false;
      fitViewport();
    },
    destroy() {
      destroyed = true;
      fitGeneration += 1;
      try {
        stopPathAnim();
        stopFocusGlow();
      } catch {
        /* the instance may already have been replaced */
      }
      container.removeEventListener("wheel", onWheel, true);
      container.removeEventListener("pointerdown", onPointerDown);
      container.removeEventListener("pointerup", onPointerUp);
      window.removeEventListener("resize", resize);
      ro.disconnect();
      io.disconnect();
      // A second viewer can take this pane before the first one finishes
      // starting. Destroying the first one then wipes the canvas the second
      // one just drew, and the pane stays blank.
      const owner = (container as HTMLElement & { _cyreg?: { cy?: Core } })._cyreg?.cy;
      if (owner && owner !== cy) return;
      try {
        cy.destroy();
      } catch {
        /* ignore */
      }
    },
    onSpaceTap(handler) {
      spaceHandler = handler;
    },
    onEdgeTap(handler) {
      edgeTapHandler = handler;
    },
    onNodeCxtTap(handler) {
      cxtHandler = handler;
    },
    onEdgeCxtTap(handler) {
      edgeCxtHandler = handler;
    },
    onBackgroundTap(handler) {
      backgroundTapHandler = handler;
    },
    onLevelHop(handler) {
      levelHopHandler = handler;
    },
  };
}
