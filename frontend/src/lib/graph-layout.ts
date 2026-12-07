import type { EntitiesExtract } from "@/api/models";
import type { ConnectivityGraph, GraphEdge, GraphNode, StoreyBand } from "@/types/graph";
import { LEGEND } from "@/lib/legend-colors";

/** Minimum center-to-center gap in layout units (prevents overlap after framing). */
export const LAYOUT_NODE_W = 72;
export const LAYOUT_NODE_H = 72;
export const LAYOUT_PORTAL_W = 88;
export const LAYOUT_PORTAL_H = 48;
/** Extra gap between node bounding boxes (in addition to node size). */
export const LAYOUT_NODE_GAP_X = 56;
export const LAYOUT_NODE_GAP_Y = 48;
/** Vertical gap between storey bands (empty air between clusters). */
export const LAYOUT_BAND_GAP = 64;
export const LAYOUT_GUTTER_X = 168;
export const LAYOUT_TOP_PAD = 48;
export const LAYOUT_BOTTOM_PAD = 36;

/** Map edge method/kind → viewer heal colour channel. */
export function healKindForEdge(
  method: GraphEdge["method"],
  kind: GraphEdge["kind"],
  inferred: boolean,
): "ifc" | "door" | "space" | "stair" | undefined {
  // Authored IFC door links (and collapsed viz-door from IFC) → orange channel.
  if (kind === "space_door" || method === "geom_door_space") {
    return inferred || method === "geom_door_space" ? "door" : "ifc";
  }
  if (!inferred) return undefined;
  if (method === "geom_stair_space" || kind === "vertical") return "stair";
  if (
    method === "geom_opening_space" ||
    method === "topologicpy_adjacency" ||
    kind === "space_space"
  ) {
    return "space";
  }
  // Fallback: other inferred methods (legacy) → space channel.
  return "space";
}

export function deriveStoreyBands(
  graph: ConnectivityGraph,
  entities?: EntitiesExtract | null,
): StoreyBand[] {
  const used = new Set<string>();
  let hasUnassigned = false;
  for (const node of graph.nodes) {
    if (node.kind !== "space") continue;
    if (node.storey_global_id) used.add(node.storey_global_id);
    else hasUnassigned = true;
  }

  let bands: StoreyBand[] = [];

  if (entities?.storeys?.length) {
    bands = [...entities.storeys]
      .filter((s) => used.has(s.global_id))
      .map((s) => ({
        id: s.global_id,
        label: s.name || s.global_id.slice(0, 8),
        elevation: s.elevation ?? 0,
      }))
      .sort((a, b) => b.elevation - a.elevation);
  }

  if (!bands.length && used.size) {
    bands = [...used]
      .sort()
      .map((id, index) => ({
        id,
        label: `Storey ${id.slice(0, 8)}`,
        elevation: used.size - index,
      }));
  }

  if (hasUnassigned || !bands.length) {
    bands.push({
      id: "__none__",
      label: bands.length ? "Unassigned" : "All spaces",
      elevation: -Infinity,
    });
  }

  return bands;
}

/** Above this many rooms the open graph draws one level, the one the plan shows. */
export const LEVEL_GRAPH_ROOM_LIMIT = 500;

export function spaceCount(graph: ConnectivityGraph): number {
  let n = 0;
  for (const node of graph.nodes) if (node.kind === "space") n += 1;
  return n;
}

/** `levelhop/{stairId}/{storeyId}` — stair ids are `stair:…` and contain no slash. */
export function levelHopId(stairId: string, storeyId: string): string {
  return `levelhop/${stairId}/${storeyId}`;
}

export function levelHopStoreyId(id: string): string | null {
  if (!id.startsWith("levelhop/")) return null;
  const slash = id.lastIndexOf("/");
  if (slash < "levelhop/".length) return null;
  return id.slice(slash + 1);
}

export type LevelHop = {
  id: string;
  stairId: string;
  storeyId: string;
  label: string;
};

function hopPrefix(hereElev: number, thereElev: number): string {
  if (thereElev > hereElev + 0.05) return "↑ ";
  if (thereElev < hereElev - 0.05) return "↓ ";
  return "";
}

/**
 * Rooms on `storeyId`, the doors and stairs that touch them, and a hop chip
 * for each other level a stair reaches. The other level's rooms stay out of
 * the canvas. Clicking a chip is the caller's job (`levelHopStoreyId`).
 */
export function graphScopedToLevel(
  graph: ConnectivityGraph,
  storeyId: string,
  bands: StoreyBand[],
): { graph: ConnectivityGraph; hops: LevelHop[] } {
  const nodeById = new Map(graph.nodes.map((n) => [n.id, n]));
  const keepSpaces = new Set<string>();
  for (const node of graph.nodes) {
    if (node.kind === "space" && node.storey_global_id === storeyId) keepSpaces.add(node.id);
  }

  const adj = new Map<string, string[]>();
  const link = (from: string, to: string) => {
    const list = adj.get(from);
    if (list) list.push(to);
    else adj.set(from, [to]);
  };
  for (const edge of graph.edges) {
    link(edge.source, edge.target);
    link(edge.target, edge.source);
  }

  const keep = new Set(keepSpaces);
  for (const node of graph.nodes) {
    if (node.kind !== "door") continue;
    const touch = (adj.get(node.id) ?? []).some((id) => keepSpaces.has(id));
    if (touch || node.storey_global_id === storeyId) keep.add(node.id);
  }

  const hereElev = bands.find((b) => b.id === storeyId)?.elevation ?? 0;
  const hops: LevelHop[] = [];
  const seenHop = new Set<string>();
  for (const node of graph.nodes) {
    if (node.kind !== "stair" && node.kind !== "lift") continue;
    const others = adj.get(node.id) ?? [];
    const touchesHere =
      others.some((id) => keepSpaces.has(id)) || node.storey_global_id === storeyId;
    if (!touchesHere) continue;
    keep.add(node.id);
    for (const otherId of others) {
      const other = nodeById.get(otherId);
      if (!other || other.kind !== "space" || !other.storey_global_id) continue;
      if (other.storey_global_id === storeyId) continue;
      const id = levelHopId(node.id, other.storey_global_id);
      if (seenHop.has(id)) continue;
      seenHop.add(id);
      const band = bands.find((b) => b.id === other.storey_global_id);
      const name = band?.label || other.storey_global_id.slice(0, 8);
      hops.push({
        id,
        stairId: node.id,
        storeyId: other.storey_global_id,
        label: `${hopPrefix(hereElev, band?.elevation ?? hereElev)}${name}`,
      });
    }
  }

  return {
    graph: {
      ...graph,
      nodes: graph.nodes.filter((n) => keep.has(n.id)),
      edges: graph.edges.filter((e) => keep.has(e.source) && keep.has(e.target)),
    },
    hops,
  };
}

export type DisplayGraph = {
  nodes: GraphNode[];
  edges: Array<GraphEdge & { collapsed?: boolean }>;
};

/**
 * Hide door nodes for readability; replace each space–door–space bridge with
 * a direct viz edge. Multiple doors between the same room pair stay as
 * separate edges (drawn as parallel links in the graph viewer / separate
 * navmesh portals) — rooms can genuinely have more than one door between them.
 */
export function toDisplayGraph(graph: ConnectivityGraph): DisplayGraph {
  const nodes = graph.nodes.filter((n) => n.kind === "space" || n.kind === "stair" || n.kind === "lift");
  const visible = new Set(nodes.map((n) => n.id));
  const edges: DisplayGraph["edges"] = [];
  const seenIds = new Set<string>();

  const pushEdge = (edge: DisplayGraph["edges"][number]) => {
    if (seenIds.has(edge.id)) return;
    seenIds.add(edge.id);
    edges.push(edge);
  };

  for (const edge of graph.edges) {
    if (visible.has(edge.source) && visible.has(edge.target)) {
      pushEdge({ ...edge });
    }
  }

  const spacesByDoor = new Map<string, string[]>();
  /** doorId → spaceId → link is inferred (geometry heal / non-IFC). */
  const doorSpaceInferred = new Map<string, Map<string, boolean>>();
  for (const edge of graph.edges) {
    const doorId = edge.source.startsWith("door:")
      ? edge.source
      : edge.target.startsWith("door:")
        ? edge.target
        : null;
    const spaceId = edge.source.startsWith("space:")
      ? edge.source
      : edge.target.startsWith("space:")
        ? edge.target
        : null;
    if (!doorId || !spaceId || !visible.has(spaceId)) continue;
    const list = spacesByDoor.get(doorId) ?? [];
    if (!list.includes(spaceId)) list.push(spaceId);
    spacesByDoor.set(doorId, list);

    const inferred =
      Boolean(edge.inferred) ||
      edge.method === "geom_door_space" ||
      edge.method !== "ifc_rel_space_boundary";
    const bySpace = doorSpaceInferred.get(doorId) ?? new Map<string, boolean>();
    bySpace.set(spaceId, Boolean(bySpace.get(spaceId)) || inferred);
    doorSpaceInferred.set(doorId, bySpace);
  }

  for (const [doorId, spaces] of spacesByDoor) {
    const flags = doorSpaceInferred.get(doorId);
    for (let i = 0; i < spaces.length; i++) {
      for (let j = i + 1; j < spaces.length; j++) {
        const a = spaces[i];
        const b = spaces[j];
        if (!a || !b) continue;
        // Door heal channel if either door↔space side was geometry-healed.
        const inferred = Boolean(flags?.get(a) || flags?.get(b));
        // Stable endpoint order in the id so A–B and B–A don't fork two ids.
        const lo = a < b ? a : b;
        const hi = a < b ? b : a;
        pushEdge({
          id: `viz-door:${doorId}:${lo}:${hi}`,
          kind: "space_door",
          source: a,
          target: b,
          method: inferred ? "geom_door_space" : "ifc_rel_space_boundary",
          bidirectional: true,
          inferred,
          collapsed: true,
        });
      }
    }
  }

  return { nodes, edges };
}

/**
 * Map soft-disabled display edges to real graph edge ids for routing.
 *
 * The viewer collapses each door↔space↔door into a synthetic `viz-door:…`
 * edge (one per door). Blocking a display id expands to:
 * - every direct graph edge between the display endpoints
 * - both legs of that door (and any other door bridging the same pair when
 *   the blocked id is a pair-level space_space edge)
 */
const pairKey = (a: string, b: string): string => (a < b ? `${a}|${b}` : `${b}|${a}`);

export function blockedEdgeIdsFromExclusions(
  graph: ConnectivityGraph,
  excludedEdgeIds: ReadonlySet<string>,
): string[] {
  if (!excludedEdgeIds.size) return [];

  const display = toDisplayGraph(graph);
  const displayById = new Map(display.edges.map((e) => [e.id, e]));

  // Indexed once so blockPair below doesn't rescan every graph edge (and
  // every door) per excluded edge — on a real building this used to be
  // O(excludedEdges * doors * totalEdges), compounding fast the moment a
  // user excludes even a handful of edges in a what-if session.
  const spacesByDoor = new Map<string, Set<string>>();
  const edgesByNode = new Map<string, GraphEdge[]>();
  for (const edge of graph.edges) {
    const doorId = edge.source.startsWith("door:")
      ? edge.source
      : edge.target.startsWith("door:")
        ? edge.target
        : null;
    const spaceId = edge.source.startsWith("space:")
      ? edge.source
      : edge.target.startsWith("space:")
        ? edge.target
        : null;
    if (doorId && spaceId) {
      const set = spacesByDoor.get(doorId) ?? new Set<string>();
      set.add(spaceId);
      spacesByDoor.set(doorId, set);
    }
    for (const nodeId of [edge.source, edge.target]) {
      const list = edgesByNode.get(nodeId) ?? [];
      list.push(edge);
      edgesByNode.set(nodeId, list);
    }
  }

  // doorId(s) linking a given pair of spaces, so blockPair only visits doors
  // actually relevant to that pair instead of every door in the model.
  const doorsByPair = new Map<string, string[]>();
  for (const [doorId, spaces] of spacesByDoor) {
    const spaceList = [...spaces];
    for (let i = 0; i < spaceList.length; i++) {
      for (let j = i + 1; j < spaceList.length; j++) {
        const key = pairKey(spaceList[i]!, spaceList[j]!);
        const list = doorsByPair.get(key) ?? [];
        list.push(doorId);
        doorsByPair.set(key, list);
      }
    }
  }

  const blocked = new Set<string>();

  const blockPair = (a: string, b: string) => {
    for (const edge of edgesByNode.get(a) ?? []) {
      if (
        (edge.source === a && edge.target === b) ||
        (edge.source === b && edge.target === a)
      ) {
        blocked.add(edge.id);
      }
    }
    for (const doorId of doorsByPair.get(pairKey(a, b)) ?? []) {
      for (const edge of edgesByNode.get(doorId) ?? []) {
        const ends = new Set([edge.source, edge.target]);
        if (ends.has(doorId) && (ends.has(a) || ends.has(b))) {
          blocked.add(edge.id);
        }
      }
    }
  };

  for (const eid of excludedEdgeIds) {
    const displayEdge = displayById.get(eid);
    if (displayEdge) {
      blockPair(displayEdge.source, displayEdge.target);
      continue;
    }
    // Raw graph edge id (or stale id) — still forward it.
    blocked.add(eid);
    const real = graph.edges.find((e) => e.id === eid);
    if (real) blockPair(real.source, real.target);
  }

  return [...blocked];
}

export type LayoutNode = {
  id: string;
  kind: "label" | "space" | "stair" | "lift" | "hop";
  label: string;
  x: number;
  y: number;
  w: number;
  h: number;
  /** Geometry rules: candidate nested parent (red circle in viewer). */
  nestedParent?: boolean;
  /**
   * Old nested rule: at least one contained child, but those children cover
   * less than half the parent (orange circle). Current nested parents stay red.
   */
  legacyNested?: boolean;
  /** Temporarily removed from the live network (parked in the right-hand grid). */
  excluded?: boolean;
};

export type LayoutEdge = {
  id: string;
  source: string;
  target: string;
  vertical: boolean;
  inferred?: boolean;
  /** Heal colour channel: door=yellow, space=green, stair=purple. */
  heal?: "ifc" | "door" | "space" | "stair";
  /** Soft-removed (right-click): drawn dashed, ignored by routing. */
  excluded?: boolean;
};

export type GraphLayout = {
  nodes: LayoutNode[];
  edges: LayoutEdge[];
  width: number;
  height: number;
  /** Center-to-center cell size used by framing to enforce min screen margins. */
  cellW: number;
  cellH: number;
};

/** Connected components over undirected edges (nodes with no edges are singletons). */
function connectedComponents(
  nodeIds: string[],
  edges: Array<{ source: string; target: string }>,
): string[][] {
  const idSet = new Set(nodeIds);
  const adj = new Map<string, string[]>();
  for (const id of nodeIds) adj.set(id, []);
  for (const e of edges) {
    if (!idSet.has(e.source) || !idSet.has(e.target) || e.source === e.target) continue;
    adj.get(e.source)!.push(e.target);
    adj.get(e.target)!.push(e.source);
  }

  const seen = new Set<string>();
  const comps: string[][] = [];
  for (const id of nodeIds) {
    if (seen.has(id)) continue;
    const stack = [id];
    const comp: string[] = [];
    seen.add(id);
    while (stack.length) {
      const cur = stack.pop()!;
      comp.push(cur);
      for (const nb of adj.get(cur) ?? []) {
        if (seen.has(nb)) continue;
        seen.add(nb);
        stack.push(nb);
      }
    }
    comp.sort((a, b) => a.localeCompare(b));
    comps.push(comp);
  }
  comps.sort((a, b) => b.length - a.length || a[0]!.localeCompare(b[0]!));
  return comps;
}

/** Stable 0..1 from id — keeps force seeds deterministic across reloads. */
function hash01(s: string): number {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return (h >>> 0) / 4294967296;
}

/** Minimum clear air between node bounding-box edges (layout units ≈ px at 1:1). */
export const LAYOUT_MIN_EDGE_GAP = 20;

/**
 * Hard constraint: push pairs apart until center distance >= minCenterDist.
 * Runs after soft forces so gravity cannot leave nodes overlapping.
 */
function enforceMinCenterSeparation(
  positions: Array<{ id: string; x: number; y: number }>,
  minCenterDist: number,
  rounds = 60,
): void {
  const n = positions.length;
  if (n < 2 || minCenterDist <= 0) return;
  for (let round = 0; round < rounds; round++) {
    let moved = false;
    for (let i = 0; i < n; i++) {
      for (let j = i + 1; j < n; j++) {
        const a = positions[i]!;
        const b = positions[j]!;
        let dx = a.x - b.x;
        let dy = a.y - b.y;
        let dist = Math.hypot(dx, dy);
        if (dist < 1e-8) {
          dx = (hash01(`${a.id}|${b.id}`) - 0.5) || 0.01;
          dy = (hash01(`${b.id}|${a.id}`) - 0.5) || 0.01;
          dist = Math.hypot(dx, dy) || 0.01;
        }
        if (dist >= minCenterDist) continue;
        const push = (minCenterDist - dist) / 2;
        const ux = (dx / dist) * push;
        const uy = (dy / dist) * push;
        a.x += ux;
        a.y += uy;
        b.x -= ux;
        b.y -= uy;
        moved = true;
      }
    }
    if (!moved) break;
  }
}

/**
 * Force-directed layout for one connected component (local XY, centred near origin).
 * Springs + repulsion + gravity → compact “blob” clusters, then a hard min-gap pass.
 */
function forceLayoutComponent(
  nodeIds: string[],
  edges: Array<{ source: string; target: string }>,
): Map<string, { x: number; y: number }> {
  const n = nodeIds.length;
  const out = new Map<string, { x: number; y: number }>();
  if (n === 0) return out;
  if (n === 1) {
    out.set(nodeIds[0]!, { x: 0, y: 0 });
    return out;
  }

  const ideal = LAYOUT_NODE_W + LAYOUT_NODE_GAP_X; // ~128
  // Soft target during sim; hard pass below uses the same floor.
  const minSep = LAYOUT_NODE_W + LAYOUT_MIN_EDGE_GAP;
  const repulsion = ideal * 1.35;
  const iterations = Math.min(400, 160 + n * 14);

  const idSet = new Set(nodeIds);
  const localEdges = edges.filter((e) => idSet.has(e.source) && idSet.has(e.target));

  const radius = Math.max(ideal * 0.85, ideal * 0.4 * Math.sqrt(n));
  const pos = nodeIds.map((id, i) => {
    const base = (2 * Math.PI * i) / n;
    const jitter = (hash01(id) - 0.5) * (Math.PI / Math.max(n, 1));
    const a = base + jitter;
    const r = radius * (0.85 + hash01(`${id}:r`) * 0.3);
    return { id, x: Math.cos(a) * r, y: Math.sin(a) * r };
  });
  const index = new Map(pos.map((p, i) => [p.id, i]));

  for (let iter = 0; iter < iterations; iter++) {
    const cooling = 1 - iter / iterations;
    const temp = 12 * cooling + 0.5;
    const fx = new Float64Array(n);
    const fy = new Float64Array(n);

    for (let i = 0; i < n; i++) {
      for (let j = i + 1; j < n; j++) {
        let dx = pos[i]!.x - pos[j]!.x;
        let dy = pos[i]!.y - pos[j]!.y;
        let dist = Math.hypot(dx, dy);
        if (dist < 1e-6) {
          dx = (hash01(`${pos[i]!.id}|${pos[j]!.id}`) - 0.5) * 0.01;
          dy = (hash01(`${pos[j]!.id}|${pos[i]!.id}`) - 0.5) * 0.01;
          dist = Math.hypot(dx, dy) || 0.01;
        }
        const rep = (repulsion * repulsion) / (dist * dist);
        // Strong separation so gravity cannot pin nodes on top of each other mid-sim.
        const sep = dist < minSep ? ((minSep - dist) / dist) * 12 : 0;
        const f = rep + sep;
        const ux = (dx / dist) * f;
        const uy = (dy / dist) * f;
        fx[i]! += ux;
        fy[i]! += uy;
        fx[j]! -= ux;
        fy[j]! -= uy;
      }
    }

    for (const e of localEdges) {
      const i = index.get(e.source);
      const j = index.get(e.target);
      if (i == null || j == null || i === j) continue;
      const dx = pos[j]!.x - pos[i]!.x;
      const dy = pos[j]!.y - pos[i]!.y;
      const dist = Math.hypot(dx, dy) || 0.01;
      // Do not pull springs tighter than the hard min gap.
      const springTarget = Math.max(ideal, minSep);
      const f = ((dist - springTarget) / springTarget) * 0.75;
      const ux = (dx / dist) * f;
      const uy = (dy / dist) * f;
      fx[i]! += ux;
      fy[i]! += uy;
      fx[j]! -= ux;
      fy[j]! -= uy;
    }

    // Pull toward the group's own centre so a wide group fills in above
    // and below. The links still decide who sits next to whom.
    const gravity = 0.07 + 0.06 * cooling;
    for (let i = 0; i < n; i++) {
      fx[i]! -= pos[i]!.x * gravity;
      fy[i]! -= pos[i]!.y * gravity;
    }

    for (let i = 0; i < n; i++) {
      let dx = fx[i]!;
      let dy = fy[i]!;
      const mag = Math.hypot(dx, dy);
      if (mag > temp) {
        dx = (dx / mag) * temp;
        dy = (dy / mag) * temp;
      }
      pos[i]!.x += dx;
      pos[i]!.y += dy;
    }
  }

  enforceMinCenterSeparation(pos, minSep);
  for (const p of pos) out.set(p.id, { x: p.x, y: p.y });
  return out;
}

/** 1 when every direction around the floor reaches a similar radius. */
function floorRoundness(members: Array<{ x: number; y: number }>): number {
  const n = members.length;
  if (n < 4) return 1;
  let cx = 0;
  let cy = 0;
  for (const p of members) {
    cx += p.x;
    cy += p.y;
  }
  cx /= n;
  cy /= n;
  const sectors = 16;
  const maxIn = new Array<number>(sectors).fill(0);
  let maxR = 0;
  for (const p of members) {
    const x = p.x - cx;
    const y = p.y - cy;
    const rad = Math.hypot(x, y);
    maxR = Math.max(maxR, rad);
    const ang = Math.atan2(y, x);
    const s = Math.floor(((ang + Math.PI) / (2 * Math.PI)) * sectors) % sectors;
    maxIn[s] = Math.max(maxIn[s]!, rad);
  }
  if (maxR < 1) return 1;
  let covered = 0;
  let minSide = Infinity;
  for (const reach of maxIn) {
    if (reach > maxR * 0.55) {
      covered += 1;
      minSide = Math.min(minSide, reach);
    }
  }
  const coverage = covered / sectors;
  const even = minSide === Infinity ? 0 : minSide / maxR;
  return Math.min(coverage, even);
}

/**
 * Settle this floor's rooms inside one circle. Springs keep linked rooms
 * near each other. The wall is what makes the outline round.
 */
function relaxFloorIntoCircle(
  members: Array<{ id: string; x: number; y: number }>,
  edges: Array<{ source: string; target: string }>,
): void {
  const n = members.length;
  if (n < 4) return;
  const minSep = LAYOUT_NODE_W + LAYOUT_MIN_EDGE_GAP;
  const outer = Math.max(minSep * 1.15, minSep * 0.58 * Math.sqrt(n));
  let cx = 0;
  let cy = 0;
  for (const p of members) {
    cx += p.x;
    cy += p.y;
  }
  cx /= n;
  cy /= n;
  for (const p of members) {
    p.x -= cx;
    p.y -= cy;
  }

  const index = new Map(members.map((p, i) => [p.id, i]));
  const localEdges = edges.filter((e) => index.has(e.source) && index.has(e.target));
  const iterations = Math.min(90, 36 + n);
  for (let iter = 0; iter < iterations; iter++) {
    const fx = new Float64Array(n);
    const fy = new Float64Array(n);
    for (let i = 0; i < n; i++) {
      for (let j = i + 1; j < n; j++) {
        let dx = members[i]!.x - members[j]!.x;
        let dy = members[i]!.y - members[j]!.y;
        let dist = Math.hypot(dx, dy);
        if (dist < 1e-6) {
          dx = 1;
          dy = 0.2;
          dist = Math.hypot(dx, dy);
        }
        const overlap = dist < minSep ? ((minSep - dist) / dist) * 8 : 0;
        const spread = ((minSep * minSep) / (dist * dist)) * 0.2;
        const f = overlap + spread;
        const ux = (dx / dist) * f;
        const uy = (dy / dist) * f;
        fx[i] = (fx[i] ?? 0) + ux;
        fy[i] = (fy[i] ?? 0) + uy;
        fx[j] = (fx[j] ?? 0) - ux;
        fy[j] = (fy[j] ?? 0) - uy;
      }
    }
    for (const e of localEdges) {
      const i = index.get(e.source)!;
      const j = index.get(e.target)!;
      const dx = members[j]!.x - members[i]!.x;
      const dy = members[j]!.y - members[i]!.y;
      const dist = Math.hypot(dx, dy) || 0.01;
      const f = ((dist - minSep) / minSep) * 0.32;
      const ux = (dx / dist) * f;
      const uy = (dy / dist) * f;
      fx[i] = (fx[i] ?? 0) + ux;
      fy[i] = (fy[i] ?? 0) + uy;
      fx[j] = (fx[j] ?? 0) - ux;
      fy[j] = (fy[j] ?? 0) - uy;
    }
    for (let i = 0; i < n; i++) {
      fx[i] = (fx[i] ?? 0) - members[i]!.x * 0.035;
      fy[i] = (fy[i] ?? 0) - members[i]!.y * 0.035;
      let dx = fx[i] ?? 0;
      let dy = fy[i] ?? 0;
      const mag = Math.hypot(dx, dy);
      if (mag > 16) {
        dx = (dx / mag) * 16;
        dy = (dy / mag) * 16;
      }
      members[i]!.x += dx;
      members[i]!.y += dy;
      const rad = Math.hypot(members[i]!.x, members[i]!.y);
      if (rad > outer) {
        members[i]!.x *= outer / rad;
        members[i]!.y *= outer / rad;
      }
    }
  }
  for (let pass = 0; pass < 4; pass++) {
    enforceMinCenterSeparation(members, minSep, 16);
    for (const p of members) {
      const rad = Math.hypot(p.x, p.y);
      if (rad > outer) {
        p.x *= outer / rad;
        p.y *= outer / rad;
      }
    }
  }
}

/** A small floor is settled into a circle when its rooms do not already form one.
 *  A large floor keeps the circle pack. The settle pulls a big cloud into the
 *  middle and stacks rooms, which is what broke LOWZONE level 4. */
function roundFloorIntoCircle(
  out: Map<string, { x: number; y: number }>,
  edges: Array<{ source: string; target: string }>,
): void {
  const members = [...out.entries()].map(([id, p]) => ({ id, x: p.x, y: p.y }));
  if (members.length < 4 || members.length > 80) return;
  if (floorRoundness(members) >= 0.78) return;
  relaxFloorIntoCircle(members, edges);
  for (const p of members) out.set(p.id, { x: p.x, y: p.y });
}

/** Hairline between the outermost room of one group and the next. */
const BODY_GAP = 8;
/** Gap between the room cloud and the stair/lift column on the right. */
const PORTAL_COLUMN_GAP = LAYOUT_NODE_GAP_X * 1.25;

type LayoutBody = {
  id: string;
  /** Radius of the circle that contains every room in the group. */
  r: number;
  /** Room count. A large cluster barely moves; a single room is pushed to its edge. */
  mass: number;
  members: Array<{ id: string; x: number; y: number }>;
};

type PlacedBody = LayoutBody & { x: number; y: number };

/** True when two circles would sit on top of each other. */
function circlesCollide(
  a: { r: number },
  ax: number,
  ay: number,
  b: { r: number; x: number; y: number },
): boolean {
  return Math.hypot(ax - b.x, ay - b.y) < a.r + b.r + BODY_GAP;
}

function clampToDisk(p: PlacedBody, diskR: number): void {
  const limit = Math.max(0, diskR - p.r);
  const dist = Math.hypot(p.x, p.y);
  if (dist > limit && dist > 1e-8) {
    p.x *= limit / dist;
    p.y *= limit / dist;
  }
}

/**
 * Next circle along the open side of the anchor. The innermost free ring is
 * filled first, and each circle takes the most open angle on that ring, so
 * pairs and single rooms share the top, the bottom, and the far side.
 */
function spotBesideAnchor(
  p: PlacedBody,
  anchor: PlacedBody,
  placed: PlacedBody[],
  diskR: number,
): { x: number; y: number } | null {
  const minDist = anchor.r + p.r + BODY_GAP;
  const sweep0 = 0.4;
  const sweep1 = Math.PI * 2 - 0.4;
  for (let dist = minDist; dist <= diskR + anchor.r; dist += 12) {
    const angleSteps = Math.max(28, Math.min(64, Math.ceil(dist / 18)));
    let best: { x: number; y: number; score: number } | null = null;
    for (let s = 0; s < angleSteps; s++) {
      const ang = sweep0 + ((s + 0.5) * (sweep1 - sweep0)) / angleSteps;
      const x = anchor.x + Math.cos(ang) * dist;
      const y = anchor.y + Math.sin(ang) * dist;
      const outside = Math.hypot(x, y) + p.r > diskR - 0.5;
      // A small floor's circle is only a little larger than the main group, so
      // the first ring sits just outside that circle. Keep those rooms on the
      // open side, touching the group, instead of pushing them further out.
      const openSide = ang >= Math.PI / 2 - 0.25 && ang <= (3 * Math.PI) / 2 + 0.25;
      if (outside && !(dist <= minDist + 1 && openSide)) continue;
      if (circlesCollide(p, x, y, anchor)) continue;
      let nearest = Infinity;
      let blocked = false;
      for (const q of placed) {
        const gap = Math.hypot(x - q.x, y - q.y);
        if (gap < p.r + q.r + BODY_GAP) {
          blocked = true;
          break;
        }
        nearest = Math.min(nearest, gap - q.r);
      }
      if (blocked) continue;
      if (!best || nearest > best.score) best = { x, y, score: nearest };
    }
    if (best) return { x: best.x, y: best.y };
  }
  return null;
}

/**
 * One filled circle. The largest group sits on the right. Smaller groups and
 * unlinked rooms are mixed around the rest of that circle.
 */
function packFilledCircle(pos: PlacedBody[]): void {
  if (pos.length < 2) return;
  let anchor = pos[0]!;
  for (const p of pos) if (p.mass > anchor.mass) anchor = p;
  let sumR2 = 0;
  let maxR = 0;
  for (const p of pos) {
    const r = p.r + BODY_GAP / 2;
    sumR2 += r * r;
    maxR = Math.max(maxR, p.r);
  }
  let diskR = Math.max(maxR, Math.sqrt(sumR2 / 0.82));

  const rest = pos.filter((p) => p !== anchor);
  rest.sort((a, b) => b.mass - a.mass || a.id.localeCompare(b.id));
  const mixed: PlacedBody[] = [];
  for (let i = 0, j = rest.length - 1; i <= j; ) {
    mixed.push(rest[i]!);
    i += 1;
    if (i <= j) {
      mixed.push(rest[j]!);
      j -= 1;
    }
  }

  for (let attempt = 0; attempt < 8; attempt++) {
    const limit = Math.max(0, diskR - anchor.r);
    anchor.x = limit;
    anchor.y = 0;
    const placed: PlacedBody[] = [];
    let fitted = true;
    for (const p of mixed) {
      const spot = spotBesideAnchor(p, anchor, placed, diskR);
      if (!spot) {
        fitted = false;
        break;
      }
      p.x = spot.x;
      p.y = spot.y;
      placed.push(p);
    }
    if (fitted) return;
    diskR *= 1.05;
  }
}

/**
 * The largest group sits on the right of one circle. Smaller groups and
 * unlinked rooms are mixed through the rest of that circle.
 */
function forceLayoutBodies(bodies: LayoutBody[]): Map<string, { x: number; y: number }> {
  const n = bodies.length;
  const out = new Map<string, { x: number; y: number }>();
  if (n === 0) return out;
  if (n === 1) {
    out.set(bodies[0]!.id, { x: 0, y: 0 });
    return out;
  }

  const pos = bodies.map((body) => ({ ...body, x: 0, y: 0 }));
  packFilledCircle(pos);
  for (const p of pos) out.set(p.id, { x: p.x, y: p.y });
  return out;
}

/**
 * Each connected group of two or more rooms is its own spring layout.
 * The largest group sits on the right of one circle. Smaller groups and
 * unlinked rooms are mixed through the rest of that circle. Stairs stay
 * in a column and are not part of either layout.
 */
function forceLayoutStorey(
  nodeIds: string[],
  edges: Array<{ source: string; target: string }>,
): Map<string, { x: number; y: number }> {
  const out = new Map<string, { x: number; y: number }>();
  if (!nodeIds.length) return out;

  const bodies: LayoutBody[] = [];
  for (const ids of connectedComponents(nodeIds, edges)) {
    if (ids.length < 2) {
      const id = ids[0]!;
      bodies.push({
        id,
        r: LAYOUT_NODE_W / 2,
        mass: 1,
        members: [{ id, x: 0, y: 0 }],
      });
      continue;
    }
    const local = forceLayoutComponent(ids, edges);
    let cx = 0;
    let cy = 0;
    for (const id of ids) {
      const p = local.get(id)!;
      cx += p.x;
      cy += p.y;
    }
    cx /= ids.length;
    cy /= ids.length;
    let r = 0;
    const members = ids.map((id) => {
      const p = local.get(id)!;
      const x = p.x - cx;
      const y = p.y - cy;
      r = Math.max(r, Math.hypot(x, y));
      return { id, x, y };
    });
    bodies.push({
      id: ids[0]!,
      r: r + LAYOUT_NODE_W / 2,
      mass: ids.length,
      members,
    });
  }

  const centers = forceLayoutBodies(bodies);
  for (const body of bodies) {
    const center = centers.get(body.id) ?? { x: 0, y: 0 };
    for (const member of body.members) {
      out.set(member.id, { x: center.x + member.x, y: center.y + member.y });
    }
  }
  roundFloorIntoCircle(out, edges);
  return out;
}

/**
 * One entry per storey membership. Exclusion and edge edits reuse it so a
 * right-click does not re-simulate every floor (LOWZONE is ~200 rooms ×
 * 400 force iterations × 28 storeys — several seconds on the main thread).
 */
const STOREY_LAYOUT_CACHE_MAX = 64;
const storeyLayoutCache = new Map<string, Map<string, { x: number; y: number }>>();

function cachedForceLayoutStorey(
  modelId: string,
  nodeIds: string[],
  edges: Array<{ source: string; target: string }>,
): Map<string, { x: number; y: number }> {
  const key = `bodies-v15\0${modelId}\0${[...nodeIds].sort().join("\0")}`;
  const hit = storeyLayoutCache.get(key);
  if (hit) {
    storeyLayoutCache.delete(key);
    storeyLayoutCache.set(key, hit);
    return hit;
  }
  const local = forceLayoutStorey(nodeIds, edges);
  storeyLayoutCache.set(key, local);
  while (storeyLayoutCache.size > STOREY_LAYOUT_CACHE_MAX) {
    const oldest = storeyLayoutCache.keys().next().value;
    if (oldest === undefined) break;
    storeyLayoutCache.delete(oldest);
  }
  return local;
}

/**
 * Force layout for one floor's participating rooms. The cache key includes
 * the springs, so dropping a room or a link is a new arrangement, and putting
 * the same set back is instant.
 */
const REFLOW_CACHE_MAX = 32;
const reflowCache = new Map<string, Map<string, { x: number; y: number }>>();

export function layoutMemberEntries(
  modelId: string,
  nodeIds: string[],
  edges: Array<{ source: string; target: string }>,
): Array<[string, { x: number; y: number }]> {
  const ids = [...nodeIds].sort();
  const edgeKey = edges
    .map((e) => (e.source < e.target ? `${e.source}\0${e.target}` : `${e.target}\0${e.source}`))
    .sort()
    .join("\n");
  const key = `reflow-v1\0${modelId}\0${ids.join("\0")}\0${edgeKey}`;
  const hit = reflowCache.get(key);
  if (hit) {
    reflowCache.delete(key);
    reflowCache.set(key, hit);
    return [...hit.entries()];
  }
  const local = forceLayoutStorey(ids, edges);
  reflowCache.set(key, local);
  while (reflowCache.size > REFLOW_CACHE_MAX) {
    const oldest = reflowCache.keys().next().value;
    if (oldest === undefined) break;
    reflowCache.delete(oldest);
  }
  return [...local.entries()];
}

/** One spring per remaining room pair. Disabled links and parked rooms drop out. */
export function memberSprings(
  edges: Array<{ id: string; source: string; target: string; vertical?: boolean }>,
  active: ReadonlySet<string>,
  excludedEdgeIds: ReadonlySet<string>,
): Array<{ source: string; target: string }> {
  const seen = new Set<string>();
  const out: Array<{ source: string; target: string }> = [];
  for (const edge of edges) {
    if (edge.vertical) continue;
    if (!active.has(edge.source) || !active.has(edge.target)) continue;
    if (excludedEdgeIds.has(edge.id)) continue;
    const a = edge.source < edge.target ? edge.source : edge.target;
    const b = edge.source < edge.target ? edge.target : edge.source;
    const key = `${a}|${b}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({ source: edge.source, target: edge.target });
  }
  return out;
}

/**
 * Level-banded layout: each storey is force-directed; bands stack top→bottom
 * in elevation order with a fixed {@link LAYOUT_BAND_GAP} between levels.
 * Removed nodes stay in this sim so opening the graph can reuse the cached
 * arrangement. The viewer slides them into the side grid itself, and Live
 * recomputes the floor without them off the main thread.
 */
export function buildGraphLayout(
  graph: ConnectivityGraph,
  bands: StoreyBand[],
  excludedIds: ReadonlySet<string> = new Set(),
  excludedEdgeIds: ReadonlySet<string> = new Set(),
): GraphLayout {
  const display = toDisplayGraph(graph);
  const bandIndex = new Map(bands.map((b, i) => [b.id, i]));
  const nodes: LayoutNode[] = [];

  const spacesByStorey = new Map<string, GraphNode[]>();
  for (const node of display.nodes) {
    if (node.kind !== "space") continue;
    const raw = node.storey_global_id ?? "__none__";
    const key = bandIndex.has(raw) ? raw : "__none__";
    const list = spacesByStorey.get(key) ?? [];
    list.push(node);
    spacesByStorey.set(key, list);
  }
  for (const list of spacesByStorey.values()) {
    list.sort((a, b) => (a.name || a.global_id).localeCompare(b.name || b.global_id));
  }

  const cellW = LAYOUT_NODE_W + LAYOUT_NODE_GAP_X;
  const cellH = LAYOUT_NODE_H + LAYOUT_NODE_GAP_Y;

  // Room links only. Stair edges are vertical and the stairs themselves
  // are stacked on the right, so they must not pull rooms across the floor.
  // Excluded endpoints stay in the sim so a later removal hits the cache.
  const layoutEdges: Array<{ source: string; target: string }> = [];
  const seenEdge = new Set<string>();
  for (const edge of display.edges) {
    if (edge.kind === "vertical") continue;
    const a = edge.source < edge.target ? edge.source : edge.target;
    const b = edge.source < edge.target ? edge.target : edge.source;
    const key = `${a}|${b}`;
    if (seenEdge.has(key)) continue;
    seenEdge.add(key);
    layoutEdges.push({ source: edge.source, target: edge.target });
  }

  const spaceById = new Map(
    display.nodes.filter((n) => n.kind === "space").map((n) => [n.id, n]),
  );
  const portalsByBand = new Map<number, GraphNode[]>();
  for (const portal of display.nodes) {
    if (portal.kind !== "stair" && portal.kind !== "lift") continue;
    let bandIdx: number | null = null;
    const raw = portal.storey_global_id;
    if (raw && bandIndex.has(raw)) {
      bandIdx = bandIndex.get(raw)!;
    } else {
      let bestElev = -Infinity;
      for (const edge of display.edges) {
        const otherId =
          edge.source === portal.id ? edge.target : edge.target === portal.id ? edge.source : null;
        if (!otherId) continue;
        const space = spaceById.get(otherId);
        if (!space) continue;
        const key = space.storey_global_id ?? "__none__";
        const idx = bandIndex.get(key) ?? bandIndex.get("__none__");
        if (idx == null) continue;
        const elev = bands[idx]?.elevation ?? -idx;
        if (elev > bestElev) {
          bestElev = elev;
          bandIdx = idx;
        }
      }
    }
    if (bandIdx == null) bandIdx = Math.max(0, bands.length - 1);
    const list = portalsByBand.get(bandIdx) ?? [];
    list.push(portal);
    portalsByBand.set(bandIdx, list);
  }
  for (const list of portalsByBand.values()) {
    list.sort((a, b) => (a.name || a.id).localeCompare(b.name || b.id));
  }

  type BandPack = {
    band: StoreyBand;
    height: number;
    /** Right edge of room nodes in band-local coordinates. */
    contentRight: number;
    placements: Array<{ node: GraphNode; x: number; y: number }>;
  };

  const packs: BandPack[] = bands.map((band, bandIdx) => {
    const siblings = spacesByStorey.get(band.id) ?? [];
    const stairCount = portalsByBand.get(bandIdx)?.length ?? 0;
    const stackGap = 12;
    const stackH =
      stairCount * LAYOUT_PORTAL_H + Math.max(0, stairCount - 1) * stackGap;
    if (!siblings.length) {
      return {
        band,
        height: Math.max(LAYOUT_TOP_PAD + cellH + LAYOUT_BOTTOM_PAD, stackH + 32),
        contentRight: 0,
        placements: [],
      };
    }

    const ids = siblings.map((s) => s.id);
    const local = cachedForceLayoutStorey(graph.model_id, ids, layoutEdges);

    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (const id of ids) {
      const p = local.get(id)!;
      minX = Math.min(minX, p.x);
      minY = Math.min(minY, p.y);
      maxX = Math.max(maxX, p.x);
      maxY = Math.max(maxY, p.y);
    }
    const halfW = LAYOUT_NODE_W / 2;
    const halfH = LAYOUT_NODE_H / 2;
    minX -= halfW;
    minY -= halfH;
    maxX += halfW;
    maxY += halfH;

    const contentH = Math.max(maxY - minY, LAYOUT_NODE_H, stackH);
    const top = siblings.length <= 2 ? 36 : LAYOUT_TOP_PAD;
    const bottom = siblings.length <= 2 ? 28 : LAYOUT_BOTTOM_PAD;
    const height = top + contentH + bottom;

    const placements = siblings.map((node) => {
      const p = local.get(node.id)!;
      return {
        node,
        x: p.x - halfW - minX,
        y: p.y - halfH - minY + top,
      };
    });
    const contentRight = Math.max(0, ...placements.map((p) => p.x + LAYOUT_NODE_W));

    return { band, height, contentRight, placements };
  });

  let yCursor = 0;
  const bandOriginY: number[] = [];
  packs.forEach((pack) => {
    bandOriginY.push(yCursor);
    yCursor += pack.height + LAYOUT_BAND_GAP;
  });

  const maxClusterRight =
    LAYOUT_GUTTER_X + Math.max(LAYOUT_NODE_W * 2, ...packs.map((p) => p.contentRight));
  const portalColumnX = maxClusterRight + PORTAL_COLUMN_GAP;

  packs.forEach((pack, i) => {
    const originY = bandOriginY[i] ?? 0;
    nodes.push({
      id: `label:${pack.band.id}`,
      kind: "label",
      label: pack.band.label,
      x: 16,
      y: originY + pack.height / 2 - 12,
      w: 140,
      h: 24,
    });

    for (const { node, x, y } of pack.placements) {
      const label = node.name || node.global_id.slice(0, 8);
      nodes.push({
        id: node.id,
        kind: "space",
        label: label.length > 20 ? `${label.slice(0, 18)}…` : label,
        x: LAYOUT_GUTTER_X + x,
        y: originY + y,
        w: LAYOUT_NODE_W,
        h: LAYOUT_NODE_H,
        nestedParent: Boolean(node.nested_parent),
        excluded: excludedIds.has(node.id),
      });
    }

    const list = portalsByBand.get(i) ?? [];
    const stackGap = 12;
    const totalStack = list.length * LAYOUT_PORTAL_H + Math.max(0, list.length - 1) * stackGap;
    let stairY = originY + Math.max(16, (pack.height - totalStack) / 2);
    for (const portal of list) {
      const raw = portal.name || portal.kind;
      nodes.push({
        id: portal.id,
        kind: portal.kind as "stair" | "lift",
        label: raw.length > 16 ? `${raw.slice(0, 14)}…` : raw,
        x: portalColumnX,
        y: stairY,
        w: LAYOUT_PORTAL_W,
        h: LAYOUT_PORTAL_H,
        excluded: excludedIds.has(portal.id),
      });
      stairY += LAYOUT_PORTAL_H + stackGap;
    }
  });

  const byId = new Map(nodes.map((n) => [n.id, n]));
  const edges: LayoutEdge[] = [];
  const seenEdgeIds = new Set<string>();
  for (const edge of display.edges) {
    if (!byId.has(edge.source) || !byId.has(edge.target)) continue;
    if (seenEdgeIds.has(edge.id)) continue;
    seenEdgeIds.add(edge.id);
    const inferred =
      Boolean(edge.inferred) || edge.method !== "ifc_rel_space_boundary";
    const heal = healKindForEdge(edge.method, edge.kind, inferred);
    edges.push({
      id: edge.id,
      source: edge.source,
      target: edge.target,
      vertical: edge.kind === "vertical",
      inferred,
      // exactOptionalPropertyTypes: omit the key rather than set it to
      // undefined — `heal` being absent and `heal: undefined` aren't the
      // same thing under this flag, and LayoutEdge declares it optional.
      ...(heal !== undefined ? { heal } : {}),
      excluded:
        excludedEdgeIds.has(edge.id) ||
        excludedIds.has(edge.source) ||
        excludedIds.has(edge.target),
    });
  }

  let maxX = 480;
  let maxY = 360;
  for (const n of nodes) {
    maxX = Math.max(maxX, n.x + n.w + 48);
    maxY = Math.max(maxY, n.y + n.h + 48);
  }

  return { nodes, edges, width: maxX, height: maxY, cellW, cellH };
}

const LEVEL_HOP_W = 96;
const LEVEL_HOP_H = 36;
const LEVEL_HOP_GAP = 28;

/** Place one chip to the right of each stair, labelled with the other level. */
export function withLevelHops(layout: GraphLayout, hops: LevelHop[]): GraphLayout {
  if (!hops.length) return layout;
  const nodes = layout.nodes.slice();
  const edges = layout.edges.slice();
  const byStair = new Map<string, LevelHop[]>();
  for (const hop of hops) {
    const list = byStair.get(hop.stairId) ?? [];
    list.push(hop);
    byStair.set(hop.stairId, list);
  }
  let width = layout.width;
  let height = layout.height;
  for (const [stairId, list] of byStair) {
    const stair = nodes.find((n) => n.id === stairId);
    if (!stair) continue;
    list.forEach((hop, i) => {
      const label = hop.label.length > 18 ? `${hop.label.slice(0, 16)}…` : hop.label;
      const x = stair.x + stair.w + LEVEL_HOP_GAP;
      const y = stair.y + i * (LEVEL_HOP_H + 8);
      nodes.push({
        id: hop.id,
        kind: "hop",
        label,
        x,
        y,
        w: LEVEL_HOP_W,
        h: LEVEL_HOP_H,
      });
      edges.push({
        id: `link:${hop.id}`,
        source: stairId,
        target: hop.id,
        vertical: true,
        inferred: true,
        heal: "stair",
      });
      width = Math.max(width, x + LEVEL_HOP_W + 24);
      height = Math.max(height, y + LEVEL_HOP_H + 24);
    });
  }
  return { ...layout, nodes, edges, width, height };
}

/** Rooms per column in the right-hand grid of removed nodes. */
export const PARKED_GRID_ROWS = 12;
const PARKED_GRID_GAP_X = 16;
const PARKED_GRID_GAP_Y = 12;
const PARKED_GRID_MARGIN = 28;

function bandTop(siblingCount: number): number {
  return siblingCount <= 2 ? 36 : LAYOUT_TOP_PAD;
}

/** Band origin used when this floor was first placed, recovered from its rooms. */
export function floorOriginY(roomTopYs: number[], siblingCount: number): number {
  if (!roomTopYs.length) return 0;
  return Math.min(...roomTopYs) - bandTop(siblingCount);
}

/**
 * Turn one floor's force-layout centres into the same top-left coordinates
 * `buildGraphLayout` uses, anchored to that floor's band.
 */
export function placedMemberTopLefts(
  local: Array<[string, { x: number; y: number }]>,
  originY: number,
  siblingCount: number,
): Array<{ id: string; x: number; y: number }> {
  if (!local.length) return [];
  const halfW = LAYOUT_NODE_W / 2;
  const halfH = LAYOUT_NODE_H / 2;
  let minX = Infinity;
  let minY = Infinity;
  for (const [, p] of local) {
    minX = Math.min(minX, p.x);
    minY = Math.min(minY, p.y);
  }
  minX -= halfW;
  minY -= halfH;
  const top = bandTop(siblingCount);
  return local.map(([id, p]) => ({
    id,
    x: LAYOUT_GUTTER_X + (p.x - halfW - minX),
    y: originY + (p.y - halfH - minY + top),
  }));
}

export type ReflowBox = {
  id: string;
  kind: string;
  x: number;
  y: number;
  w: number;
  h: number;
  storeyId: string | null;
};

/**
 * New centres for the rooms still in the sim, plus the stair column and the
 * level chips that sit on it. Removed rooms are not in `local`.
 */
export function floorReflowCenters(opts: {
  nodes: ReflowBox[];
  storeyId: string;
  parkedIds: ReadonlySet<string>;
  local: Array<[string, { x: number; y: number }]>;
  hops: Array<{ id: string; stairId: string }>;
}): Array<{ id: string; x: number; y: number }> {
  const onFloor = opts.nodes.filter((n) => n.kind === "space" && n.storeyId === opts.storeyId);
  if (!onFloor.length || !opts.local.length) return [];
  const originY = floorOriginY(
    onFloor.map((n) => n.y),
    onFloor.length,
  );
  const topLefts = placedMemberTopLefts(opts.local, originY, onFloor.length);
  const byId = new Map(opts.nodes.map((n) => [n.id, n]));
  const moves: Array<{ id: string; x: number; y: number }> = [];
  let roomRight = 0;
  for (const p of topLefts) {
    const n = byId.get(p.id);
    const w = n?.w ?? LAYOUT_NODE_W;
    const h = n?.h ?? LAYOUT_NODE_H;
    moves.push({ id: p.id, x: p.x + w / 2, y: p.y + h / 2 });
    roomRight = Math.max(roomRight, p.x + w);
  }
  const minY = Math.min(...onFloor.map((n) => n.y));
  const maxY = Math.max(...onFloor.map((n) => n.y + n.h));
  const stairX = roomRight + PORTAL_COLUMN_GAP;
  const stairIds = new Set<string>();
  for (const n of opts.nodes) {
    if (n.kind !== "stair" && n.kind !== "lift") continue;
    if (opts.parkedIds.has(n.id)) continue;
    if (n.y + n.h < minY - 8 || n.y > maxY + 8) continue;
    stairIds.add(n.id);
    moves.push({ id: n.id, x: stairX + n.w / 2, y: n.y + n.h / 2 });
  }
  for (const hop of opts.hops) {
    if (!stairIds.has(hop.stairId)) continue;
    const stair = byId.get(hop.stairId);
    const node = byId.get(hop.id);
    if (!stair || !node) continue;
    const x = stairX + stair.w + LEVEL_HOP_GAP;
    moves.push({ id: hop.id, x: x + node.w / 2, y: node.y + node.h / 2 });
  }
  return moves;
}

/** Stack removed rooms in a grid to the right of everything still in the circle. */
export function rightHandGrid(
  occupied: Array<{ x: number; y: number; w: number; h: number }>,
  parked: Array<{ id: string; label: string; w: number; h: number }>,
): Array<{ id: string; x: number; y: number }> {
  if (!parked.length) return [];
  let right = 0;
  let top = Infinity;
  for (const n of occupied) {
    right = Math.max(right, n.x + n.w);
    top = Math.min(top, n.y);
  }
  if (!Number.isFinite(top)) top = LAYOUT_TOP_PAD;
  const sorted = [...parked].sort((a, b) => a.label.localeCompare(b.label) || a.id.localeCompare(b.id));
  return sorted.map((node, i) => {
    const col = Math.floor(i / PARKED_GRID_ROWS);
    const row = i % PARKED_GRID_ROWS;
    return {
      id: node.id,
      x: right + PARKED_GRID_MARGIN + col * (node.w + PARKED_GRID_GAP_X),
      y: top + row * (node.h + PARKED_GRID_GAP_Y),
    };
  });
}

/** Cosmograph-inspired palette for Cytoscape (light / dark). */
export type GraphThemePalette = {
  bg: string;
  label: string;
  spaceFill: string;
  spaceLabel: string;
  spaceBorder: string;
  portalFill: string;
  portalLabel: string;
  portalBorder: string;
  edge: string;
  edgeOpacity: number;
  vertical: string;
  verticalOpacity: number;
  path: string;
  /** Route-hop outline ring (underlay) — not a fill. White on dark paper. */
  pathUnderlay: string;
  /** Selected node fill (sky). */
  selectedFill: string;
  selectedLabel: string;
  /** Rooms joined by the focused portal. */
  attachedFill: string;
  attachedLabel: string;
  ifcDoor: string;
  doorHeal: string;
  spaceHeal: string;
  stairHeal: string;
  disabled: string;
};

export function graphPalette(theme: "light" | "dark"): GraphThemePalette {
  if (theme === "dark") {
    return {
      bg: "#0F1117",
      label: "#94A3B8",
      spaceFill: "#2D3748",
      spaceLabel: "#E2E8F0",
      spaceBorder: "#475569",
      portalFill: "#4C1D95",
      portalLabel: "#EDE9FE",
      portalBorder: LEGEND.stair,
      edge: "#64748B",
      edgeOpacity: 0.9,
      vertical: LEGEND.stair,
      verticalOpacity: 0.55,
      path: LEGEND.routeSoft,
      pathUnderlay: "#FFFFFF",
      selectedFill: LEGEND.selected,
      selectedLabel: "#0C4A6E",
      attachedFill: LEGEND.portalAttached,
      attachedLabel: "#3F3A00",
      ifcDoor: LEGEND.ifcDoor,
      doorHeal: LEGEND.doorHeal,
      spaceHeal: LEGEND.spaceHeal,
      stairHeal: LEGEND.stair,
      disabled: LEGEND.disabled,
    };
  }
  return {
    bg: "#FFFFFF",
    label: "#64748B",
    spaceFill: "#E2E8F0",
    spaceLabel: "#1E293B",
    // Same slate as IFC space strokes on the floorplan (`#64748b`).
    spaceBorder: "#64748B",
    portalFill: "#EDE9FE",
    portalLabel: "#5B21B6",
    portalBorder: LEGEND.stair,
    edge: "#94A3B8",
    edgeOpacity: 0.95,
    vertical: LEGEND.stair,
    verticalOpacity: 0.55,
    path: LEGEND.route,
    // Light paper: keep the route-blue hop they liked. Sky selection
    // fill vs this ring is readable here; a black ring is not.
    pathUnderlay: LEGEND.route,
    selectedFill: LEGEND.selectedFill,
    selectedLabel: "#0C4A6E",
    attachedFill: LEGEND.portalAttached,
    attachedLabel: "#3F3A00",
    ifcDoor: LEGEND.ifcDoor,
    doorHeal: LEGEND.doorHeal,
    spaceHeal: LEGEND.spaceHeal,
    stairHeal: LEGEND.stair,
    disabled: LEGEND.disabled,
  };
}

/** @deprecated use graphPalette */
export const cyPalette = graphPalette;
