/**
 * Build Three.js world polylines for the route tube overlay (all storeys).
 * Pure: no Three / That Open imports.
 *
 * Placement is resolved ONCE per model from the whole-building footprint AABB —
 * never per route. Scoring individual routes made the tube jump between correct
 * and offset depending on which route was selected.
 *
 * Each storey with a usable path slice becomes its own polyline (own tube mesh).
 * Cross-storey gaps get a visual-only stair/lift splice (Plan A): the route data
 * stays per-floor; we only invent a 3D polyline so the blue tube looks connected
 * and follows the stair plan run.
 */

import { continuousPolylineForStorey, pointInPolygon } from "@/lib/geometric-path";
import { buildStoreyNavmesh, type StoreyNavmesh } from "@/lib/navmesh";
import { buildStoreyGrid, findGridPath, type StoreyGrid } from "@/lib/storey-grid";
import {
  elevationsForVerticalRemap,
  normalizeElevationsToMetres,
} from "@/lib/storey-elevations";
import {
  ifcPlanToThree,
  liftPlanPolylineToThree,
  planTranslationFromCentres,
  threeAabbCentre,
  type LiftPlanOptions,
  type Mat4Elements,
  type PlanBounds,
  type ThreeAabb,
  type ThreeCameraPosition,
} from "@/lib/viewer-camera-pose";
import type { FootprintsDocument, StairFootprint } from "@/types/footprints";
import type { ConnectivityGraph, RouteResult } from "@/types/graph";

/** Height of tube centreline above slab (metres). */
export const ROUTE_TUBE_HEIGHT_OFFSET_M = 0.7;

/** Floor run vs stair/lift shaft — drives tube colour in the viewer. */
export type RouteTubeRole = "floor" | "stair";

export type RouteTubeSegment = {
  points: ThreeCameraPosition[];
  role: RouteTubeRole;
};

export function footprintPlanBounds(doc: FootprintsDocument): PlanBounds | null {
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  let any = false;
  const push = (x: number, y: number) => {
    any = true;
    minX = Math.min(minX, x);
    minY = Math.min(minY, y);
    maxX = Math.max(maxX, x);
    maxY = Math.max(maxY, y);
  };
  for (const s of doc.spaces) {
    if (s.incomplete) continue;
    for (const p of s.polygon) push(p.x, p.y);
  }
  for (const d of doc.doors) {
    if (d.point && !d.incomplete) push(d.point.x, d.point.y);
  }
  for (const st of doc.stairs ?? []) {
    if (st.incomplete) continue;
    for (const p of st.polygon) push(p.x, p.y);
  }
  for (const w of doc.walls ?? []) {
    if (w.incomplete) continue;
    for (const p of w.polygon) push(p.x, p.y);
  }
  if (!any) return null;
  return { minX, maxX, minY, maxY };
}

export function storeysMetres(
  doc: FootprintsDocument,
  modelHeightM?: number,
): Array<{ global_id: string; elevation: number }> {
  const raw = doc.storeys ?? [];
  const withElev = raw.filter(
    (s): s is { global_id: string; name: string; elevation: number } =>
      s.elevation != null && Number.isFinite(s.elevation),
  );
  if (!withElev.length) return [];
  const { metres } = normalizeElevationsToMetres(
    withElev.map((s) => s.elevation),
    modelHeightM,
  );
  return withElev.map((s, i) => ({
    global_id: s.global_id,
    elevation: metres[i]!,
  }));
}

export function spaceStoreyIds(doc: FootprintsDocument): string[] {
  const ids: string[] = [];
  for (const s of doc.spaces) {
    if (s.incomplete || s.polygon.length < 3 || !s.storey_global_id) continue;
    ids.push(s.storey_global_id);
  }
  return ids;
}

export type BuildRouteTubeArgs = {
  route: RouteResult | null;
  footprints: FootprintsDocument | null;
  graph?: ConnectivityGraph | null;
  /**
   * @deprecated Ignored — 3D tube always draws every storey on the route.
   * Kept so call sites stay stable.
   */
  activeStoreyId?: string | "all";
  /** Fragments coordination inverse — preferred when it lands on the mesh. */
  coordInverse?: Mat4Elements | null;
  modelBounds?: ThreeAabb | null;
};

function isUsableCoordInverse(m: Mat4Elements | null | undefined): m is Mat4Elements {
  return Boolean(m && m.length >= 16);
}

function boxDiagonal(box: ThreeAabb): number {
  return Math.hypot(
    box.maxX - box.minX,
    box.maxY - box.minY,
    box.maxZ - box.minZ,
  );
}

/** Corners of the building plan AABB — the model-level probe. */
function planBoundsCorners(b: PlanBounds): Array<{ x: number; y: number }> {
  return [
    { x: b.minX, y: b.minY },
    { x: b.maxX, y: b.minY },
    { x: b.maxX, y: b.maxY },
    { x: b.minX, y: b.maxY },
  ];
}

/**
 * Distance from the mapped building centre to the model AABB centre, ignoring
 * height. Infinity when the mapping produced non-finite coordinates.
 */
function probePlanDistance(
  pts: ThreeCameraPosition[],
  box: ThreeAabb,
): number {
  if (!pts.length) return Number.POSITIVE_INFINITY;
  let x = 0;
  let z = 0;
  for (const p of pts) {
    if (!Number.isFinite(p.x) || !Number.isFinite(p.y) || !Number.isFinite(p.z)) {
      return Number.POSITIVE_INFINITY;
    }
    x += p.x;
    z += p.z;
  }
  const cx = x / pts.length;
  const cz = z / pts.length;
  return Math.hypot(
    cx - 0.5 * (box.minX + box.maxX),
    cz - 0.5 * (box.minZ + box.maxZ),
  );
}

/**
 * Choose the plan→Three mapping for a model. Depends only on model-level inputs
 * (building footprint, model AABB, coordination matrix), so every route in the
 * model gets the same placement.
 */
export function resolveRouteTubeLiftOptions(args: {
  planBounds: PlanBounds;
  probeElevationM: number;
  modelBounds: ThreeAabb;
  storeyElevationsM: number[];
  coordInverse?: Mat4Elements | null;
}): LiftPlanOptions {
  const { planBounds, probeElevationM, modelBounds, storeyElevationsM } = args;
  const base: LiftPlanOptions = {
    heightOffsetM: ROUTE_TUBE_HEIGHT_OFFSET_M,
    modelBounds,
    storeyElevationsM,
  };
  const corners = planBoundsCorners(planBounds);
  const probe = (opts: LiftPlanOptions) =>
    corners.map((c) => ifcPlanToThree(c.x, c.y, probeElevationM, opts));

  const delta = planTranslationFromCentres(
    threeAabbCentre(modelBounds),
    planBounds,
  );
  const centreDeltaOpts: LiftPlanOptions = {
    ...base,
    centreDelta:
      Math.abs(delta.x) < 0.05 && Math.abs(delta.y) < 0.05
        ? { x: 0, y: 0 }
        : delta,
  };

  if (!isUsableCoordInverse(args.coordInverse)) return centreDeltaOpts;

  // Accept the matrix only if it lands the building on the mesh; a wrong packing
  // leaves survey-scale models hundreds of kilometres away.
  const tolerance = Math.max(boxDiagonal(modelBounds) * 0.5, 5);
  const matrixOpts: LiftPlanOptions[] = [
    { ...base, coordInverse: args.coordInverse },
    { ...base, coordInverse: args.coordInverse, forceYupUncoord: true },
  ];

  let best: LiftPlanOptions | null = null;
  let bestDistance = Number.POSITIVE_INFINITY;
  for (const opts of matrixOpts) {
    const distance = probePlanDistance(probe(opts), modelBounds);
    if (distance < bestDistance) {
      bestDistance = distance;
      best = opts;
    }
  }

  return best && bestDistance <= tolerance ? best : centreDeltaOpts;
}

/** How many samples along a visual stair/lift splice (exclusive of endpoints). */
export const VERTICAL_SPLICE_SAMPLES = 10;

type PlanXY = { x: number; y: number };

/**
 * Principal axes of a stair plan polygon — same idea as the 2D tread glyph.
 * The major axis is the run the tube should follow in plan.
 */
export function stairRunFrame(polygon: readonly PlanXY[]): {
  cx: number;
  cy: number;
  ux: number;
  uy: number;
  vx: number;
  vy: number;
  uMin: number;
  uMax: number;
} | null {
  if (polygon.length < 3) return null;
  let cx = 0;
  let cy = 0;
  for (const p of polygon) {
    cx += p.x;
    cy += p.y;
  }
  cx /= polygon.length;
  cy /= polygon.length;

  let xx = 0;
  let xy = 0;
  let yy = 0;
  for (const p of polygon) {
    const dx = p.x - cx;
    const dy = p.y - cy;
    xx += dx * dx;
    xy += dx * dy;
    yy += dy * dy;
  }
  const det = Math.sqrt(Math.max(0, (xx - yy) * (xx - yy) + 4 * xy * xy));
  let ux = 2 * xy;
  let uy = yy - xx + det;
  if (Math.abs(ux) + Math.abs(uy) < 1e-12) {
    ux = 1;
    uy = 0;
  }
  const ul = Math.hypot(ux, uy) || 1;
  ux /= ul;
  uy /= ul;
  const vx = -uy;
  const vy = ux;

  let uMin = Infinity;
  let uMax = -Infinity;
  for (const p of polygon) {
    const u = (p.x - cx) * ux + (p.y - cy) * uy;
    if (u < uMin) uMin = u;
    if (u > uMax) uMax = u;
  }
  if (!(uMax > uMin)) return null;
  return { cx, cy, ux, uy, vx, vy, uMin, uMax };
}

function clamp(v: number, lo: number, hi: number): number {
  return Math.min(hi, Math.max(lo, v));
}

function dist2(a: PlanXY, b: PlanXY): number {
  const dx = a.x - b.x;
  const dy = a.y - b.y;
  return dx * dx + dy * dy;
}

/** Plan tips closer than this → treat as one shaft XY (vertical tube). */
const STAIR_PLAN_TIP_SEPARATION_M = 0.5;

function lerpPlanSamples(from: PlanXY, to: PlanXY, n: number): PlanXY[] {
  const out: PlanXY[] = [];
  for (let i = 0; i < n; i++) {
    const t = n === 1 ? 0 : i / (n - 1);
    out.push({
      x: from.x + (to.x - from.x) * t,
      y: from.y + (to.y - from.y) * t,
    });
  }
  return out;
}

/**
 * Visual-only plan samples for a stair run with no walk_path.
 *
 * - Same plan tip (typical spiral / shared stair centroid) → vertical: every
 *   sample keeps that XY; the caller only lerps elevation.
 * - Distinct plan tips → project onto the stair polygon's major axis and
 *   lerp along that centreline (the "diagonal" for a straight flight).
 * - No usable polygon, or tips that don't separate along the run → straight
 *   plan lerp from→to.
 *
 * Never invents a sweep along the major axis when tips coincide — that was
 * an arbitrary diagonal through the footprint.
 */
export function stairSplicePlanSamples(
  from: PlanXY,
  to: PlanXY,
  polygon: readonly PlanXY[] | null | undefined,
  samples = VERTICAL_SPLICE_SAMPLES,
): PlanXY[] {
  const n = Math.max(2, samples);
  if (Math.hypot(to.x - from.x, to.y - from.y) < STAIR_PLAN_TIP_SEPARATION_M) {
    // One plan location — vertical shaft (Z supplied by the caller).
    return Array.from({ length: n }, () => ({ x: from.x, y: from.y }));
  }

  const frame = polygon && polygon.length >= 3 ? stairRunFrame(polygon) : null;
  if (!frame) return lerpPlanSamples(from, to, n);

  const { cx, cy, ux, uy, uMin, uMax } = frame;
  const u0 = clamp((from.x - cx) * ux + (from.y - cy) * uy, uMin, uMax);
  const u1 = clamp((to.x - cx) * ux + (to.y - cy) * uy, uMin, uMax);
  // Tips differ in plan but not along the run axis (e.g. side-by-side) —
  // don't force a fake long-axis diagonal; just connect them.
  if (Math.abs(u1 - u0) < 0.4 * (uMax - uMin)) {
    return lerpPlanSamples(from, to, n);
  }

  const out: PlanXY[] = [];
  for (let i = 0; i < n; i++) {
    const t = i / (n - 1);
    const u = u0 + (u1 - u0) * t;
    out.push({ x: cx + u * ux, y: cy + u * uy });
  }
  return out;
}

type WalkSample = { x: number; y: number; z: number };

/**
 * Orient a walk path so it runs with the hop (from → to). Prefer elevation
 * when the hop clearly goes up/down — plan-only matching flips half-turn
 * flights the wrong way and breaks multi-flight chaining.
 */
export function orientWalkPath(
  walkPath: readonly WalkSample[],
  from: PlanXY,
  to: PlanXY,
  elevFrom?: number,
  elevTo?: number,
): WalkSample[] {
  if (walkPath.length < 2) return [...walkPath];
  const first = walkPath[0]!;
  const last = walkPath[walkPath.length - 1]!;
  if (
    elevFrom != null &&
    elevTo != null &&
    Number.isFinite(elevFrom) &&
    Number.isFinite(elevTo) &&
    Math.abs(elevFrom - elevTo) > 0.2
  ) {
    const forward =
      Math.abs(first.z - elevFrom) + Math.abs(last.z - elevTo) <=
      Math.abs(last.z - elevFrom) + Math.abs(first.z - elevTo);
    return forward ? [...walkPath] : [...walkPath].reverse();
  }
  const forward =
    dist2(from, first) + dist2(to, last) <= dist2(from, last) + dist2(to, first);
  return forward ? [...walkPath] : [...walkPath].reverse();
}

/**
 * Interpolate where segment a→b crosses elevation `z`.
 */
function sampleAtElevation(
  a: WalkSample,
  b: WalkSample,
  z: number,
): WalkSample | null {
  const dz = b.z - a.z;
  if (Math.abs(dz) < 1e-9) return null;
  const t = (z - a.z) / dz;
  if (t < -1e-6 || t > 1 + 1e-6) return null;
  return {
    x: a.x + t * (b.x - a.x),
    y: a.y + t * (b.y - a.y),
    z,
  };
}

function zInBand(z: number, lo: number, hi: number): boolean {
  return z >= lo && z <= hi;
}

/**
 * Keep the walk-path slice between two storey elevations (with a small pad).
 * Multi-floor shafts are separate IfcStair flights — each hop only needs the
 * portion that actually lives between those two floors.
 *
 * When a single IfcStair spans several storeys (e.g. Nordic L1→Parking→L2),
 * a hop that only covers the upper band must not keep lower tread samples:
 * pinning those tips to the hop elevations reverses Z and draws a zigzag
 * shaft straight through the well.
 */
export function clipWalkPathToElevations(
  walkPath: readonly WalkSample[],
  elevA: number,
  elevB: number,
  padM = 0.35,
): WalkSample[] {
  if (walkPath.length < 2) return [...walkPath];
  const lo = Math.min(elevA, elevB) - padM;
  const hi = Math.max(elevA, elevB) + padM;

  const span = walkPathZSpan(walkPath);
  if (!span || elevationOverlap(span.z0, span.z1, lo, hi) <= 0.05) {
    // Path Z may use a different datum than storey elevations — keep full path.
    return [...walkPath];
  }

  const clipped = walkPath.filter((p) => zInBand(p.z, lo, hi));
  if (clipped.length >= 2) return clipped;

  // Sparse samples on a short hop (parking mezzanine, etc.): walk edges and
  // keep the in-band portion, interpolating at the lo/hi crossings.
  const sliced: WalkSample[] = [];
  const push = (p: WalkSample) => {
    const last = sliced[sliced.length - 1];
    if (
      last &&
      Math.hypot(last.x - p.x, last.y - p.y, last.z - p.z) < 0.02
    ) {
      return;
    }
    sliced.push(p);
  };
  for (let i = 0; i < walkPath.length - 1; i++) {
    const a = walkPath[i]!;
    const b = walkPath[i + 1]!;
    const edge: WalkSample[] = [];
    if (zInBand(a.z, lo, hi)) edge.push(a);
    for (const bound of [lo, hi]) {
      const cross = sampleAtElevation(a, b, bound);
      if (!cross) continue;
      const zMin = Math.min(a.z, b.z) - 1e-6;
      const zMax = Math.max(a.z, b.z) + 1e-6;
      if (cross.z >= zMin && cross.z <= zMax) edge.push(cross);
    }
    if (zInBand(b.z, lo, hi)) edge.push(b);
    // Order along the climb/descent of this edge.
    edge.sort((p, q) =>
      b.z >= a.z ? p.z - q.z : q.z - p.z,
    );
    for (const p of edge) push(p);
  }
  if (sliced.length >= 2) return sliced;

  return [...walkPath];
}

function walkPathZSpan(path: readonly WalkSample[]): { z0: number; z1: number } | null {
  if (path.length < 2) return null;
  let z0 = Infinity;
  let z1 = -Infinity;
  for (const p of path) {
    if (p.z < z0) z0 = p.z;
    if (p.z > z1) z1 = p.z;
  }
  if (!(z1 > z0)) return null;
  return { z0, z1 };
}

function elevationOverlap(
  a0: number,
  a1: number,
  b0: number,
  b1: number,
): number {
  const lo = Math.max(Math.min(a0, a1), Math.min(b0, b1));
  const hi = Math.min(Math.max(a0, a1), Math.max(b0, b1));
  return Math.max(0, hi - lo);
}

/**
 * Pick the stair flight for one vertical hop. Prefers `preferredLinkId` when
 * its walk path overlaps the hop's elevation band; otherwise the stair whose
 * walk_path Z-span best covers that band (and is closest in plan).
 */
export function stairForVerticalHop(
  footprints: FootprintsDocument,
  from: PlanXY,
  to: PlanXY,
  elevFrom: number,
  elevTo: number,
  preferredLinkId?: string | null,
): StairFootprint | null {
  const hopLo = Math.min(elevFrom, elevTo);
  const hopHi = Math.max(elevFrom, elevTo);
  const mid = { x: 0.5 * (from.x + to.x), y: 0.5 * (from.y + to.y) };

  if (preferredLinkId?.startsWith("stair:")) {
    const preferred = stairByLinkId(footprints, preferredLinkId);
    if (preferred) {
      const span = preferred.walk_path?.length
        ? walkPathZSpan(preferred.walk_path)
        : null;
      // Same stair healed across only two storeys — take it. If its mesh is
      // clearly on another band, fall through to Z matching (stacked flights).
      if (!span || elevationOverlap(span.z0, span.z1, hopLo, hopHi) > 0.2) {
        return preferred;
      }
    }
  }

  let best: StairFootprint | null = null;
  let bestScore = -Infinity;
  for (const s of footprints.stairs ?? []) {
    if (s.incomplete && !(s.walk_path && s.walk_path.length >= 2)) continue;
    const span = s.walk_path?.length ? walkPathZSpan(s.walk_path) : null;
    let overlap = 0;
    if (span) {
      overlap = elevationOverlap(span.z0, span.z1, hopLo, hopHi);
    }
    let cx = 0;
    let cy = 0;
    const poly = s.polygon;
    if (poly.length >= 3) {
      for (const p of poly) {
        cx += p.x;
        cy += p.y;
      }
      cx /= poly.length;
      cy /= poly.length;
    } else if (s.walk_path && s.walk_path.length) {
      for (const p of s.walk_path) {
        cx += p.x;
        cy += p.y;
      }
      cx /= s.walk_path.length;
      cy /= s.walk_path.length;
    } else {
      continue;
    }
    const d = Math.sqrt(dist2(mid, { x: cx, y: cy }));
    // Overlap in metres dominates; nearer shafts win ties.
    const score = overlap * 10 - d;
    if (score > bestScore) {
      bestScore = score;
      best = s;
    }
  }
  return best ?? nearestStair(footprints, from, to);
}

/**
 * Oriented walk-path samples for one vertical hop (no space-centroid stubs).
 * Routing still uses space centroids; the tube follows the stair centreline.
 */
/**
 * Extend a tip to a target elevation along the climb direction in plan.
 *
 * Always march in XY when there is a real Z shortfall. The old behaviour
 * (keep XY for gaps ≤ 0.75 m) left the red shaft hanging mid-flight — a step
 * or two short of the slab — so the blue floor tube had to dogleg up to meet it.
 */
function extendTipToElevation(
  tip: WalkSample,
  toward: WalkSample,
  elev: number,
): WalkSample {
  const gap = elev - tip.z;
  const dz = tip.z - toward.z;
  if (Math.abs(gap) > 0.05 && Math.abs(dz) > 0.02) {
    const t = gap / dz;
    return {
      x: tip.x + t * (tip.x - toward.x),
      y: tip.y + t * (tip.y - toward.y),
      z: elev,
    };
  }
  return { x: tip.x, y: tip.y, z: elev };
}

/** Prefer an anchor with real ΔZ so flat tread pairs don't skew extrapolation. */
function climbToward(
  walk: readonly WalkSample[],
  which: "start" | "end",
): WalkSample {
  if (which === "start") {
    const tip = walk[0]!;
    for (let i = 1; i < walk.length; i++) {
      if (Math.abs(walk[i]!.z - tip.z) > 0.08) return walk[i]!;
    }
    return walk[1]!;
  }
  const tip = walk[walk.length - 1]!;
  for (let i = walk.length - 2; i >= 0; i--) {
    if (Math.abs(walk[i]!.z - tip.z) > 0.08) return walk[i]!;
  }
  return walk[walk.length - 2]!;
}

/**
 * Plan points past the storey, kept flat at `elev` out to the last tread.
 *
 * `above` runs from the height crossing toward the tip. A landing (long and
 * flat) ends the flight, so the run stops there. A vertical column adds no
 * plan and is skipped.
 */
function flatTailAtElevation(
  before: WalkSample,
  above: readonly WalkSample[],
  elev: number,
): WalkSample[] {
  const flats: WalkSample[] = [];
  let prev = before;
  for (const p of above) {
    const plan = Math.hypot(p.x - prev.x, p.y - prev.y);
    const dz = Math.abs(p.z - prev.z);
    if (dz < 0.04 && plan > 0.45) break;
    if (plan >= 0.02) flats.push({ x: p.x, y: p.y, z: elev });
    prev = p;
  }
  return flats;
}

/**
 * Trim or extend one end of a walk path so it meets `elev` without reversing Z.
 *
 * - Path short of the storey → extrapolate along the climb.
 * - Path already at the storey before the last tread → stay at that height
 *   and run flat out to the end of the last tread, instead of sloping on
 *   or stopping at the crossing.
 */
function meetElevationAtEnd(
  walk: WalkSample[],
  elev: number,
  which: "start" | "end",
): void {
  if (walk.length < 2) return;
  if (which === "start") {
    const first = walk[0]!;
    if (Math.abs(first.z - elev) <= 0.02) {
      walk[0] = { ...first, z: elev };
      return;
    }
    // Samples already above the storey. Keep their plan, flat, out to the
    // last tread — stopping at a landing.
    const overflow: WalkSample[] = [];
    while (walk.length >= 2) {
      const a = walk[0]!;
      const b = walk[1]!;
      const crosses =
        (a.z - elev) * (b.z - elev) <= 0 && Math.abs(a.z - b.z) > 1e-9;
      if (crosses) {
        const hit = sampleAtElevation(a, b, elev);
        if (hit) {
          const above = [a, ...overflow.reverse()];
          walk[0] = hit;
          for (const p of flatTailAtElevation(b, above, elev)) {
            const tip = walk[0]!;
            if (Math.hypot(tip.x - p.x, tip.y - p.y) < 0.02) continue;
            walk.unshift(p);
          }
          return;
        }
      }
      // Still entirely past elev on the same side as a → take a off the climb.
      if (
        Math.sign(a.z - elev) === Math.sign(b.z - elev) &&
        Math.abs(a.z - elev) > Math.abs(b.z - elev)
      ) {
        overflow.push(walk.shift()!);
        continue;
      }
      break;
    }
    if (walk.length < 2) return;
    const tip = walk[0]!;
    const toward = climbToward(walk, "start");
    if (Math.abs(tip.z - elev) > 0.02) {
      walk.unshift(extendTipToElevation(tip, toward, elev));
    } else {
      walk[0] = { ...tip, z: elev };
    }
    return;
  }

  const last = walk[walk.length - 1]!;
  if (Math.abs(last.z - elev) <= 0.02) {
    walk[walk.length - 1] = { ...last, z: elev };
    return;
  }
  const overflow: WalkSample[] = [];
  while (walk.length >= 2) {
    const b = walk[walk.length - 1]!;
    const a = walk[walk.length - 2]!;
    const crosses =
      (a.z - elev) * (b.z - elev) <= 0 && Math.abs(a.z - b.z) > 1e-9;
    if (crosses) {
      const hit = sampleAtElevation(a, b, elev);
      if (hit) {
        const above = [b, ...overflow.reverse()];
        walk[walk.length - 1] = hit;
        for (const p of flatTailAtElevation(a, above, elev)) {
          const tip = walk[walk.length - 1]!;
          if (Math.hypot(tip.x - p.x, tip.y - p.y) < 0.02) continue;
          walk.push(p);
        }
        return;
      }
    }
    if (
      Math.sign(a.z - elev) === Math.sign(b.z - elev) &&
      Math.abs(b.z - elev) > Math.abs(a.z - elev)
    ) {
      overflow.push(walk.pop()!);
      continue;
    }
    break;
  }
  if (walk.length < 2) return;
  const tip = walk[walk.length - 1]!;
  const toward = climbToward(walk, "end");
  if (Math.abs(tip.z - elev) > 0.02) {
    walk.push(extendTipToElevation(tip, toward, elev));
  } else {
    walk[walk.length - 1] = { ...tip, z: elev };
  }
}

/**
 * Meet the higher storey at the upper tip, then stay at that height out to
 * the last tread. The lower tip stays on the walk line: the first nosing is
 * often below the slab, and snapping it up is why the tube used to stop
 * partway down the flight.
 */
export function pinWalkTipsToStoreys(
  walk: readonly WalkSample[],
  elevFrom: number,
  elevTo: number,
): WalkSample[] {
  if (walk.length < 2) return [...walk];
  const out = walk.map((p) => ({ ...p }));
  const high = Math.max(elevFrom, elevTo);
  const which: "start" | "end" =
    out[0]!.z >= out[out.length - 1]!.z ? "start" : "end";
  meetElevationAtEnd(out, high, which);
  return out;
}

/**
 * Storey-band clip drops nosings below the slab. Walk back down riser-sized
 * steps (stop at a landing or a storey-sized drop) and keep them — that
 * lowest sample is the first step.
 */
function clipKeepingFlightBottom(
  walkPath: readonly WalkSample[],
  elevA: number,
  elevB: number,
): WalkSample[] {
  const clipped = clipWalkPathToElevations(walkPath, elevA, elevB);
  const low = Math.min(elevA, elevB);
  const high = Math.max(elevA, elevB);
  const span = walkPathZSpan(walkPath);
  if (
    !span ||
    elevationOverlap(span.z0, span.z1, low - 0.35, high + 0.35) <= 0.05
  ) {
    return clipped;
  }

  const inBand: number[] = [];
  walkPath.forEach((p, i) => {
    if (p.z >= low - 0.35 && p.z <= high + 0.35) inBand.push(i);
  });
  if (inBand.length < 2) return clipped;

  const keep = new Set(inBand);
  const stack = [...inBand];
  while (stack.length) {
    const i = stack.pop()!;
    for (const j of [i - 1, i + 1]) {
      if (j < 0 || j >= walkPath.length || keep.has(j)) continue;
      const a = walkPath[i]!;
      const b = walkPath[j]!;
      if (b.z >= a.z - 0.03) continue;
      const dz = a.z - b.z;
      const plan = Math.hypot(a.x - b.x, a.y - b.y);
      if (dz < 0.04 && plan > 0.45) continue;
      if (dz > 0.42) continue;
      if (low - b.z > 3.2) continue;
      keep.add(j);
      stack.push(j);
    }
  }
  const ordered = [...keep]
    .sort((a, b) => a - b)
    .map((i) => ({ ...walkPath[i]! }));
  return ordered.length >= 2 ? ordered : clipped;
}

/**
 * plan/|dz| below this is a vertical end column, not a tread.
 * A 200/250 stair is ~1.25; Smiley's mesh line sits near 0.6. 0.35 is ~70°.
 */
const VERTICAL_STUB_MAX_RUN_RATIO = 0.35;
const VERTICAL_STUB_MIN_DZ_M = 0.08;
/** Ignore a one-sample kink; Duplex's stub is several risers. */
const VERTICAL_STUB_MIN_RISE_M = 0.2;
/** Real flight pitch. Landings and leftover vertical bits are not a slope. */
const FLIGHT_RUN_RATIO_MIN = 0.45;
const FLIGHT_RUN_RATIO_MAX = 3.5;

function stepRunRatio(a: WalkSample, b: WalkSample): number | null {
  const dz = Math.abs(b.z - a.z);
  if (dz < 1e-6) return null;
  return Math.hypot(b.x - a.x, b.y - a.y) / dz;
}

function isVerticalStubStep(a: WalkSample, b: WalkSample): boolean {
  const dz = Math.abs(b.z - a.z);
  if (dz < VERTICAL_STUB_MIN_DZ_M) return false;
  const plan = Math.hypot(b.x - a.x, b.y - a.y);
  return plan / dz < VERTICAL_STUB_MAX_RUN_RATIO;
}

function segmentHitT(
  p: WalkSample,
  q: WalkSample,
  a: PlanXY,
  b: PlanXY,
): number | null {
  const rx = q.x - p.x;
  const ry = q.y - p.y;
  const sx = b.x - a.x;
  const sy = b.y - a.y;
  const den = rx * sy - ry * sx;
  if (Math.abs(den) < 1e-12) return null;
  const apx = a.x - p.x;
  const apy = a.y - p.y;
  const t = (apx * sy - apy * sx) / den;
  const u = (apx * ry - apy * rx) / den;
  if (t < 0 || t > 1 || u < 0 || u > 1) return null;
  return t;
}

/** Stop a slope extension on the stair outline so it cannot cross the room. */
function clampTipToStair(
  anchor: WalkSample,
  tip: WalkSample,
  polygon: readonly PlanXY[] | null | undefined,
): WalkSample {
  if (!polygon || polygon.length < 3) return tip;
  if (pointInPolygon(tip.x, tip.y, polygon)) return tip;
  let best = 1;
  const n = polygon.length;
  for (let i = 0; i < n; i++) {
    const t = segmentHitT(anchor, tip, polygon[i]!, polygon[(i + 1) % n]!);
    if (t != null && t > 1e-4 && t < best) best = t;
  }
  if (best >= 1) return tip;
  return {
    x: anchor.x + best * (tip.x - anchor.x),
    y: anchor.y + best * (tip.y - anchor.y),
    z: anchor.z + best * (tip.z - anchor.z),
  };
}

/**
 * Authored walking lines are often shorter than the flight. Their Z is still
 * the full mesh height, so both ends become a vertical column and the sloped
 * tube starts several treads up (Duplex). Continue that same slope until the
 * column's own Z — the first / last tread — and stop at the stair outline.
 *
 * A line that already slopes onto the tread (Smiley West) has no column, so
 * it is left alone. This does not aim at the storey slab.
 */
function unrollVerticalEndStubs(
  walk: readonly WalkSample[],
  polygon?: readonly PlanXY[] | null,
): { walk: WalkSample[]; lowOverhang: number; highTread: WalkSample | null } {
  if (walk.length < 4) {
    return { walk: walk.map((p) => ({ ...p })), lowOverhang: 0, highTread: null };
  }
  const asc = walk[0]!.z <= walk[walk.length - 1]!.z;
  const seq = (asc ? walk : [...walk].reverse()).map((p) => ({ ...p }));
  const low = replaceVerticalStub(seq, "low", polygon);
  const high = replaceVerticalStub(seq, "high", polygon);
  return {
    walk: asc ? seq : seq.reverse(),
    lowOverhang: low.lowOverhang,
    highTread: high.highTread,
  };
}

/**
 * Continue the high tip, flat, until it sits as far past the last tread as
 * the low tip sits past the first. A high-end unroll that already did that
 * is left alone.
 */
function matchHighOverhang(
  walk: readonly WalkSample[],
  overhang: number,
  highTread: WalkSample | null,
): WalkSample[] {
  if (!(overhang > 0.02) || walk.length < 2) return walk.map((p) => ({ ...p }));
  const out = walk.map((p) => ({ ...p }));
  const atStart = out[0]!.z >= out[out.length - 1]!.z;
  const tip = atStart ? out[0]! : out[out.length - 1]!;
  let already = 0;
  let ux = 0;
  let uy = 0;
  if (highTread) {
    const dx = tip.x - highTread.x;
    const dy = tip.y - highTread.y;
    already = Math.hypot(dx, dy);
    if (already > 1e-6) {
      ux = dx / already;
      uy = dy / already;
    }
  }
  const extra = overhang - already;
  if (extra <= 0.02) return out;
  if (already <= 1e-6) {
    let prev: WalkSample | null = null;
    if (atStart) {
      for (let i = 1; i < out.length; i++) {
        if (Math.hypot(out[i]!.x - tip.x, out[i]!.y - tip.y) > 0.05) {
          prev = out[i]!;
          break;
        }
      }
    } else {
      for (let i = out.length - 2; i >= 0; i--) {
        if (Math.hypot(out[i]!.x - tip.x, out[i]!.y - tip.y) > 0.05) {
          prev = out[i]!;
          break;
        }
      }
    }
    if (!prev) return out;
    const dx = tip.x - prev.x;
    const dy = tip.y - prev.y;
    const len = Math.hypot(dx, dy);
    if (len < 1e-6) return out;
    ux = dx / len;
    uy = dy / len;
  }
  const ext: WalkSample = {
    x: tip.x + ux * extra,
    y: tip.y + uy * extra,
    z: tip.z,
  };
  if (atStart) out.unshift(ext);
  else out.push(ext);
  return out;
}

/** How far a replaced tip sits beyond its tread, and that tread on the high end. */
function replaceVerticalStub(
  seq: WalkSample[],
  end: "low" | "high",
  polygon?: readonly PlanXY[] | null,
): { lowOverhang: number; highTread: WalkSample | null } {
  const none = { lowOverhang: 0, highTread: null as WalkSample | null };
  const forward = end === "low";
  const last = seq.length - 1;
  let anchor = forward ? 0 : last;
  const step = forward ? 1 : -1;
  let rise = 0;
  while (true) {
    const nxt = anchor + step;
    if (nxt < 0 || nxt >= seq.length) return none;
    if (!isVerticalStubStep(seq[anchor]!, seq[nxt]!)) break;
    rise += Math.abs(seq[nxt]!.z - seq[anchor]!.z);
    anchor = nxt;
  }
  if (anchor === (forward ? 0 : last) || rise < VERTICAL_STUB_MIN_RISE_M) return none;

  // The sample right next to the column is often a short transition.
  // Prefer the first real tread pitch along the flight.
  const slope = flightSlope(seq, anchor, forward ? 1 : -1);
  if (!slope) return none;

  const targetZ = forward ? seq[0]!.z : seq[last]!.z;
  const { from, fromIdx, to } = slope;
  const t = (targetZ - from.z) / (to.z - from.z);
  if (!Number.isFinite(t)) return none;
  const raw: WalkSample = {
    x: from.x + t * (to.x - from.x),
    y: from.y + t * (to.y - from.y),
    z: targetZ,
  };
  const tip = clampTipToStair(from, raw, polygon);
  if (Math.hypot(tip.x - from.x, tip.y - from.y, tip.z - from.z) < 0.02) return none;

  // `from` is often still on the vertical column. The tread is the first
  // sample that has actually moved in plan.
  const column = forward ? seq[0]! : seq[last]!;
  const fromOnColumn = Math.hypot(from.x - column.x, from.y - column.y) < 0.08;
  const tread = fromOnColumn ? to : from;
  const beyondTread = Math.hypot(tip.x - tread.x, tip.y - tread.y);
  const treadPt = { x: tread.x, y: tread.y, z: tread.z };
  if (forward) {
    seq.splice(0, fromIdx, tip);
  } else {
    seq.splice(fromIdx + 1, seq.length - fromIdx - 1, tip);
  }
  if (end === "low") return { lowOverhang: beyondTread, highTread: null };
  return { lowOverhang: 0, highTread: treadPt };
}

function flightSlope(
  seq: readonly WalkSample[],
  anchor: number,
  dir: 1 | -1,
): { from: WalkSample; fromIdx: number; to: WalkSample } | null {
  let fallback: { from: WalkSample; fromIdx: number; to: WalkSample } | null = null;
  let rose = 0;
  for (let i = anchor; ; i += dir) {
    const j = i + dir;
    if (j < 0 || j >= seq.length) break;
    const a = seq[i]!;
    const b = seq[j]!;
    const ratio = stepRunRatio(a, b);
    const dz = Math.abs(b.z - a.z);
    rose += dz;
    if (ratio != null && dz >= VERTICAL_STUB_MIN_DZ_M) {
      const hit = { from: a, fromIdx: i, to: b };
      if (ratio >= 0.7 && ratio <= 2.2) return hit;
      if (
        fallback == null &&
        ratio >= FLIGHT_RUN_RATIO_MIN &&
        ratio <= FLIGHT_RUN_RATIO_MAX
      ) {
        fallback = hit;
      }
    }
    if (rose > 1.0) break;
  }
  return fallback;
}

/**
 * Drop centimetre-scale sideways noise on an authored walking line.
 * A turn leaves the end-to-end chord by much more than this, so it is kept.
 */
function straightenAuthoredWalk(walk: readonly WalkSample[]): WalkSample[] {
  if (walk.length < 3) return walk.map((p) => ({ ...p }));
  const a = walk[0]!;
  const b = walk[walk.length - 1]!;
  const abx = b.x - a.x;
  const aby = b.y - a.y;
  const ab2 = abx * abx + aby * aby;
  if (ab2 < 1e-4) return walk.map((p) => ({ ...p }));
  let maxDev = 0;
  for (const p of walk) {
    const t = ((p.x - a.x) * abx + (p.y - a.y) * aby) / ab2;
    const dx = p.x - (a.x + t * abx);
    const dy = p.y - (a.y + t * aby);
    maxDev = Math.max(maxDev, Math.hypot(dx, dy));
  }
  if (maxDev > 0.2) return walk.map((p) => ({ ...p }));
  return walk.map((p) => {
    const t = ((p.x - a.x) * abx + (p.y - a.y) * aby) / ab2;
    return { x: a.x + t * abx, y: a.y + t * aby, z: p.z };
  });
}

/**
 * How far the low tip sits in front of the stair outline.
 * A walking line can start there with no vertical stub, so the stub measure
 * alone misses it.
 */
function outsideLowOverhang(
  walk: readonly WalkSample[],
  polygon?: readonly PlanXY[] | null,
): number {
  if (!polygon || polygon.length < 3 || walk.length < 2) return 0;
  const ring = polygon as { x: number; y: number }[];
  const asc = walk[0]!.z <= walk[walk.length - 1]!.z;
  const seq = asc ? walk : [...walk].reverse();
  if (pointInPolygon(seq[0]!.x, seq[0]!.y, ring)) return 0;
  let dist = 0;
  for (let i = 1; i < seq.length; i++) {
    const a = seq[i - 1]!;
    const b = seq[i]!;
    const step = Math.hypot(b.x - a.x, b.y - a.y);
    if (pointInPolygon(b.x, b.y, ring)) {
      let tHit = 1;
      for (let e = 0; e < ring.length; e++) {
        const t = segmentHitT(a, b, ring[e]!, ring[(e + 1) % ring.length]!);
        if (t != null && t < tHit) tHit = t;
      }
      return dist + step * tHit;
    }
    dist += step;
    if (dist > 1.5) return 0;
  }
  return 0;
}

/** Bottom overhang of the whole stair, not of one storey slice. */
function stairBottomOverhang(
  walkPath: readonly WalkSample[],
  from: PlanXY,
  to: PlanXY,
  elevFrom: number,
  elevTo: number,
  polygon?: readonly PlanXY[] | null,
  method?: string | null,
): { stub: number; outside: number } {
  const oriented = orientWalkPath(walkPath, from, to, elevFrom, elevTo);
  const drawn = method === "ifc_walking_line" ? straightenAuthoredWalk(oriented) : oriented;
  const unrolled = unrollVerticalEndStubs(drawn, polygon);
  return {
    stub: unrolled.lowOverhang,
    outside: outsideLowOverhang(unrolled.walk, polygon),
  };
}

/** Distance from `origin` to the outline along `toward`, or null if it misses. */
function rayRingDistance(
  origin: PlanXY,
  toward: PlanXY,
  ring: readonly { x: number; y: number }[],
  reach: number,
): number | null {
  const p: WalkSample = { x: origin.x, y: origin.y, z: 0 };
  const q: WalkSample = {
    x: origin.x + toward.x * reach,
    y: origin.y + toward.y * reach,
    z: 0,
  };
  let best = Infinity;
  for (let e = 0; e < ring.length; e++) {
    const t = segmentHitT(p, q, ring[e]!, ring[(e + 1) % ring.length]!);
    if (t != null && t > 1e-3 && t * reach < best) best = t * reach;
  }
  return Number.isFinite(best) ? best : null;
}

/**
 * The bottom tip sits `outside` metres in front of the stair. Put the arrival
 * tip the same distance past the far side. A tip already buried in the flight
 * only needs the short gap closed; a long gap is a landing, not the last tread.
 */
function pushHighTipPastOutline(
  walk: readonly WalkSample[],
  outside: number,
  polygon?: readonly PlanXY[] | null,
): WalkSample[] {
  if (!(outside > 0.02) || !polygon || polygon.length < 3 || walk.length < 2) {
    return walk.map((p) => ({ ...p }));
  }
  const out = walk.map((p) => ({ ...p }));
  const atStart = out[0]!.z >= out[out.length - 1]!.z;
  const tip = atStart ? out[0]! : out[out.length - 1]!;
  let prev: WalkSample | null = null;
  if (atStart) {
    for (let i = 1; i < out.length; i++) {
      if (Math.hypot(out[i]!.x - tip.x, out[i]!.y - tip.y) > 0.05) {
        prev = out[i]!;
        break;
      }
    }
  } else {
    for (let i = out.length - 2; i >= 0; i--) {
      if (Math.hypot(out[i]!.x - tip.x, out[i]!.y - tip.y) > 0.05) {
        prev = out[i]!;
        break;
      }
    }
  }
  if (!prev) return out;
  const dx = tip.x - prev.x;
  const dy = tip.y - prev.y;
  const len = Math.hypot(dx, dy);
  if (len < 1e-6) return out;
  const dir = { x: dx / len, y: dy / len };
  const ring = polygon as { x: number; y: number }[];
  const inside = pointInPolygon(tip.x, tip.y, ring);
  let signed: number | null;
  if (inside) {
    const hit = rayRingDistance(tip, dir, ring, 3);
    if (hit == null || hit > 1.2) return out;
    signed = -hit;
  } else {
    const back = rayRingDistance(tip, { x: -dir.x, y: -dir.y }, ring, 3);
    if (back != null) signed = back;
    else if (
      pointInPolygon(tip.x - dir.x * 0.05, tip.y - dir.y * 0.05, ring)
    ) {
      signed = 0;
    } else return out;
  }
  const need = outside - signed;
  if (need <= 0.02) return out;
  const moved: WalkSample = {
    x: tip.x + dir.x * need,
    y: tip.y + dir.y * need,
    z: tip.z,
  };
  if (atStart) out[0] = moved;
  else out[out.length - 1] = moved;
  return out;
}

export function walkPathSamplesForHop(args: {
  from: PlanXY;
  to: PlanXY;
  elevFrom: number;
  elevTo: number;
  walkPath: readonly WalkSample[];
  /** Stair outline. Slope extensions stop on this edge. */
  stairPolygon?: readonly PlanXY[] | null;
  walkPathMethod?: string | null;
}): WalkSample[] {
  // Clip to this hop's elevation band first. One IfcStair can span several
  // storeys; using the whole centreline then pinning tips reverses Z and
  // zigzags through the well. When mesh Z and storey elevs disagree
  // (Trapelo / survey offsets), clipWalkPathToElevations keeps the full path.
  const band = clipKeepingFlightBottom(
    args.walkPath,
    args.elevFrom,
    args.elevTo,
  );
  const oriented = orientWalkPath(
    band,
    args.from,
    args.to,
    args.elevFrom,
    args.elevTo,
  );
  // Cached footprints may already contain the footprint snap. A line the
  // author drew straight stays on that chord; a real turn is left alone.
  const drawn =
    args.walkPathMethod === "ifc_walking_line"
      ? straightenAuthoredWalk(oriented)
      : oriented;
  const unrolled = unrollVerticalEndStubs(drawn, args.stairPolygon);
  const pinned = pinWalkTipsToStoreys(unrolled.walk, args.elevFrom, args.elevTo);
  // An upper slice starts inside the stair, so its own low tip has no
  // overhang. Copy the bottom of the whole stair, and apply it only where
  // this slice meets the next storey.
  const stair = stairBottomOverhang(
    args.walkPath,
    args.from,
    args.to,
    args.elevFrom,
    args.elevTo,
    args.stairPolygon,
    args.walkPathMethod,
  );
  const outside = Math.max(
    stair.outside,
    outsideLowOverhang(pinned, args.stairPolygon),
  );
  const lowZ = Math.min(...args.walkPath.map((p) => p.z));
  const sliceLowZ = Math.min(...pinned.map((p) => p.z));
  const includesBottom = Math.abs(sliceLowZ - lowZ) < 0.35;
  const overhang = Math.max(
    unrolled.lowOverhang,
    outside,
    includesBottom ? 0 : stair.stub,
  );
  const matched = matchHighOverhang(pinned, overhang, unrolled.highTread);
  return pushHighTipPastOutline(matched, outside, args.stairPolygon);
}

function pushTubeSegment(
  out: RouteTubeSegment[],
  samples: WalkSample[],
  role: RouteTubeRole,
  liftOpts: LiftPlanOptions,
): void {
  const lifted = liftWalkSamples(samples, liftOpts);
  if (lifted.length >= 2) out.push({ points: lifted, role });
}

function liftWalkSamples(
  samples: readonly WalkSample[],
  liftOpts: LiftPlanOptions,
): ThreeCameraPosition[] {
  return samples.map((p) => ifcPlanToThree(p.x, p.y, p.z, liftOpts));
}

/**
 * Lift a visual stair/lift splice into Three. Prefers an extracted 3D walk
 * centreline (follows half-turns / spirals). Without a walk path: vertical
 * tube when plan tips coincide, else major-axis / straight plan lerp.
 * Does not change route data.
 *
 * Walk-path splices stay on the stair centreline — they do **not** detour
 * through the healed space centroid (that was why multi-flight shafts looked
 * broken at each landing). Use {@link appendVerticalTubeSplices} to bridge
 * consecutive flights and only stub into the floor tubes at the shaft ends.
 */
export function buildVerticalTubeSplice(args: {
  from: PlanXY;
  to: PlanXY;
  elevFrom: number;
  elevTo: number;
  kind: "stair" | "lift";
  walkPath?: readonly WalkSample[] | null;
  walkPathMethod?: string | null;
  stairPolygon?: readonly PlanXY[] | null;
  liftOpts: LiftPlanOptions;
  samples?: number;
}): ThreeCameraPosition[] {
  const {
    from,
    to,
    elevFrom,
    elevTo,
    kind,
    walkPath,
    walkPathMethod,
    stairPolygon,
    liftOpts,
    samples = VERTICAL_SPLICE_SAMPLES,
  } = args;

  if (kind === "stair" && walkPath && walkPath.length >= 2) {
    return liftWalkSamples(
      walkPathSamplesForHop({
        from,
        to,
        elevFrom,
        elevTo,
        walkPath,
        walkPathMethod,
        stairPolygon,
      }),
      liftOpts,
    );
  }

  const n = Math.max(2, samples);
  const plan =
    kind === "stair"
      ? stairSplicePlanSamples(from, to, stairPolygon, n)
      : Array.from({ length: n }, (_, i) => {
          const t = i / (n - 1);
          return {
            x: from.x + (to.x - from.x) * t,
            y: from.y + (to.y - from.y) * t,
          };
        });

  return plan.map((p, i) => {
    const t = i / (n - 1);
    const elev = elevFrom + (elevTo - elevFrom) * t;
    return ifcPlanToThree(p.x, p.y, elev, liftOpts);
  });
}

function almostSamePlan(a: PlanXY, b: PlanXY, epsM = 0.05): boolean {
  return dist2(a, b) <= epsM * epsM;
}

function appendSample(chain: WalkSample[], p: WalkSample, epsM = 0.05): void {
  const last = chain[chain.length - 1];
  if (
    last &&
    Math.hypot(last.x - p.x, last.y - p.y, last.z - p.z) <= epsM
  ) {
    return;
  }
  chain.push(p);
}

function stairByLinkId(footprints: FootprintsDocument, linkId: string) {
  if (!linkId.startsWith("stair:")) return null;
  const gid = linkId.slice("stair:".length);
  return footprints.stairs?.find((s) => s.global_id === gid) ?? null;
}

function nearestStair(
  footprints: FootprintsDocument,
  a: PlanXY,
  b: PlanXY,
): StairFootprint | null {
  const mid = { x: 0.5 * (a.x + b.x), y: 0.5 * (a.y + b.y) };
  let best: StairFootprint | null = null;
  let bestD = Infinity;
  for (const s of footprints.stairs ?? []) {
    if (s.incomplete || s.polygon.length < 3) continue;
    let cx = 0;
    let cy = 0;
    for (const p of s.polygon) {
      cx += p.x;
      cy += p.y;
    }
    cx /= s.polygon.length;
    cy /= s.polygon.length;
    const d = dist2(mid, { x: cx, y: cy });
    if (d < bestD) {
      bestD = d;
      best = s;
    }
  }
  return best;
}

function elevationForStorey(
  metres: Array<{ global_id: string; elevation: number }>,
  storeyId: string,
): number {
  return metres.find((s) => s.global_id === storeyId)?.elevation ?? 0;
}

function sharedLiftContext(
  footprints: FootprintsDocument,
  modelBounds: ThreeAabb,
  coordInverse: Mat4Elements | null | undefined,
): {
  metres: Array<{ global_id: string; elevation: number }>;
  liftOpts: LiftPlanOptions;
} | null {
  const planBounds = footprintPlanBounds(footprints);
  if (!planBounds) return null;
  const modelHeightM = modelBounds.maxY - modelBounds.minY;
  const metres = storeysMetres(footprints, modelHeightM);
  const storeyElevationsM = elevationsForVerticalRemap(
    metres,
    spaceStoreyIds(footprints),
  );
  const liftOpts = resolveRouteTubeLiftOptions({
    planBounds,
    probeElevationM: storeyElevationsM.length
      ? Math.min(...storeyElevationsM)
      : metres.length
        ? Math.min(...metres.map((s) => s.elevation))
        : 0,
    modelBounds,
    storeyElevationsM,
    coordInverse: coordInverse ?? null,
  });
  return { metres, liftOpts };
}

type VerticalHop = {
  /** Index of the storey segment this hop leaves. */
  segFrom: number;
  /** Index of the storey segment this hop enters. */
  segTo: number;
  from: PlanXY;
  to: PlanXY;
  elevFrom: number;
  elevTo: number;
  kind: "stair" | "lift";
  walk: WalkSample[] | null;
  stairPolygon: readonly PlanXY[] | null;
};

/** How far (m) a floor vertex may sit from the stair tip before we keep it. */
const STAIR_APPROACH_MIN_M = 0.55;
/** Drop near-tip vertices that bend more than this (degrees from straight). */
const STAIR_APPROACH_MAX_TURN_DEG = 35;
/** Only trim sharp corners inside this radius of the tip (m). */
const STAIR_APPROACH_CORNER_RADIUS_M = 4.0;

function planTurnDeg(prev: PlanXY, mid: PlanXY, next: PlanXY): number {
  const ax = mid.x - prev.x;
  const ay = mid.y - prev.y;
  const bx = next.x - mid.x;
  const by = next.y - mid.y;
  const la = Math.hypot(ax, ay);
  const lb = Math.hypot(bx, by);
  if (la < 1e-9 || lb < 1e-9) return 0;
  const cos = Math.min(1, Math.max(-1, (ax * bx + ay * by) / (la * lb)));
  return (Math.acos(cos) * 180) / Math.PI;
}

/**
 * Drop the healed space-centroid landing and aim the floor run at the stair
 * walk-path end (or lift shaft tip) instead. Routing still uses centroids;
 * the tube does not.
 *
 * Only swapping the last point left a lateral dogleg whenever the navmesh
 * approached from the side of the flight ("weird curve" into the red shaft).
 * Trim near-tip vertices that are too close or turn too hard so the blue tube
 * meets the middle-bottom of the stairs in one clean segment.
 *
 * `side: "entry"` — path walks toward the stair (replace last point).
 * `side: "exit"` — path leaves the stair (replace first point).
 */
export function retargetFloorRunToStairEnd(
  points: readonly PlanXY[],
  stairEnd: PlanXY,
  side: "entry" | "exit",
): PlanXY[] {
  const tip = { x: stairEnd.x, y: stairEnd.y };
  if (points.length === 0) return [tip];
  if (points.length === 1) {
    const only = points[0]!;
    if (almostSamePlan(only, tip)) return [tip];
    return side === "entry" ? [only, tip] : [tip, only];
  }

  if (side === "entry") {
    const pts = points.slice(0, -1);
    while (pts.length >= 1) {
      const last = pts[pts.length - 1]!;
      const d = Math.hypot(last.x - tip.x, last.y - tip.y);
      if (d < STAIR_APPROACH_MIN_M) {
        pts.pop();
        continue;
      }
      if (pts.length >= 2 && d < STAIR_APPROACH_CORNER_RADIUS_M) {
        const prev = pts[pts.length - 2]!;
        if (planTurnDeg(prev, last, tip) > STAIR_APPROACH_MAX_TURN_DEG) {
          pts.pop();
          continue;
        }
      }
      break;
    }
    return [...pts, tip];
  }

  const pts = points.slice(1);
  while (pts.length >= 1) {
    const first = pts[0]!;
    const d = Math.hypot(first.x - tip.x, first.y - tip.y);
    if (d < STAIR_APPROACH_MIN_M) {
      pts.shift();
      continue;
    }
    if (pts.length >= 2 && d < STAIR_APPROACH_CORNER_RADIUS_M) {
      const next = pts[1]!;
      if (planTurnDeg(tip, first, next) > STAIR_APPROACH_MAX_TURN_DEG) {
        pts.shift();
        continue;
      }
    }
    break;
  }
  return [tip, ...pts];
}

/**
 * Append a floor run that meets the stair at `stairEnd` (walk-path tip).
 * The junction uses the stair tip's Z so the tube does not dip to the
 * storey elevation at a room centroid.
 */
function appendFloorRunToStair(
  chain: WalkSample[],
  points: readonly PlanXY[],
  floorElevation: number,
  stairEnd: WalkSample,
  side: "entry" | "exit",
): void {
  const retargeted = retargetFloorRunToStairEnd(points, stairEnd, side);
  if (side === "entry") {
    for (let i = 0; i < retargeted.length; i++) {
      const p = retargeted[i]!;
      const isTip = i === retargeted.length - 1;
      appendSample(chain, {
        x: p.x,
        y: p.y,
        z: isTip ? stairEnd.z : floorElevation,
      });
    }
  } else {
    for (let i = 0; i < retargeted.length; i++) {
      const p = retargeted[i]!;
      const isTip = i === 0;
      appendSample(chain, {
        x: p.x,
        y: p.y,
        z: isTip ? stairEnd.z : floorElevation,
      });
    }
  }
}

/**
 * Walk the landing between two flight tips the same way a floor route does:
 * one A* on that storey's grid. A straight join cuts through walls.
 * Returns null when there is no grid path, so the caller keeps the chord.
 */
const landingGrids = new WeakMap<
  FootprintsDocument,
  Map<string, { graph: ConnectivityGraph; mesh: StoreyNavmesh; grid: StoreyGrid }>
>();

function landingAStar(
  footprints: FootprintsDocument,
  graph: ConnectivityGraph,
  storeyId: string,
  from: PlanXY,
  to: PlanXY,
): PlanXY[] | null {
  let byStorey = landingGrids.get(footprints);
  if (!byStorey) {
    byStorey = new Map();
    landingGrids.set(footprints, byStorey);
  }
  let packed = byStorey.get(storeyId);
  if (!packed || packed.graph !== graph) {
    const mesh = buildStoreyNavmesh(footprints, graph, storeyId);
    if (!mesh.regions.length) return null;
    packed = { graph, mesh, grid: buildStoreyGrid(mesh, footprints) };
    byStorey.set(storeyId, packed);
  }
  const path = findGridPath(packed.grid, packed.mesh, from, to);
  if (!path.found || path.points.length < 2) return null;
  return path.points;
}

/**
 * Build route tubes for a multi-storey navmesh path.
 *
 * Floor runs (blue) and stair/lift climbs (red) are separate segments that
 * meet at the walk-path tips — so you can see exactly where the shaft starts
 * and ends between storeys. Between two flights the landing is an A* walk
 * on that floor, not a straight chord.
 *
 * Callers should not also lift the consumed floor segments on their own.
 */
export function appendVerticalTubeSplices(args: {
  /** @deprecated Ignored — floors are composed with shafts below. Kept for call-site stability. */
  floorPolylines?: ThreeCameraPosition[][];
  segments: readonly { storeyId: string; points: PlanXY[] }[];
  footprints: FootprintsDocument;
  metres: Array<{ global_id: string; elevation: number }>;
  liftOpts: LiftPlanOptions;
  verticalLinkIds?: readonly string[] | null;
  /** Used to walk the landing between two flights. Without it the join stays a chord. */
  graph?: ConnectivityGraph | null;
}): RouteTubeSegment[] {
  const { segments, footprints, metres, liftOpts, verticalLinkIds, graph } = args;
  if (segments.length < 1) return [];

  const verticals = (verticalLinkIds ?? []).filter(
    (id) => id.startsWith("stair:") || id.startsWith("lift:"),
  );
  const hops: VerticalHop[] = [];
  let hopIdx = 0;
  for (let i = 0; i < segments.length - 1; i++) {
    const a = segments[i]!;
    const b = segments[i + 1]!;
    if (a.storeyId === b.storeyId) continue;
    if (a.points.length < 1 || b.points.length < 1) continue;
    const from = a.points[a.points.length - 1]!;
    const to = b.points[0]!;
    const elevFrom = elevationForStorey(metres, a.storeyId);
    const elevTo = elevationForStorey(metres, b.storeyId);
    const linkId = verticals[hopIdx++];
    const kind: "stair" | "lift" =
      linkId?.startsWith("lift:") ? "lift" : "stair";
    const stair =
      kind === "stair"
        ? stairForVerticalHop(
            footprints,
            from,
            to,
            elevFrom,
            elevTo,
            linkId ?? null,
          )
        : null;
    const rawWalk =
      stair?.walk_path && stair.walk_path.length >= 2 ? stair.walk_path : null;
    const stairPolygon =
      stair?.polygon && stair.polygon.length >= 3 ? stair.polygon : null;
    const walk = rawWalk
      ? walkPathSamplesForHop({
          from,
          to,
          elevFrom,
          elevTo,
          walkPath: rawWalk,
          walkPathMethod: stair?.walk_path_method,
          stairPolygon,
        })
      : null;
    hops.push({
      segFrom: i,
      segTo: i + 1,
      from,
      to,
      elevFrom,
      elevTo,
      kind,
      walk: walk && walk.length >= 2 ? walk : null,
      stairPolygon: stair && !stair.incomplete ? stair.polygon : null,
    });
  }

  const out: RouteTubeSegment[] = [];
  const consumed = new Set<number>();

  let i = 0;
  while (i < hops.length) {
    const hop = hops[i]!;

    if (!hop.walk) {
      // No walk_path: vertical when tips share XY; major-axis diagonal only
      // when start/end are distinct in plan. Build shaft first, then retarget
      // blue floors onto those endpoints.
      const shaft: WalkSample[] = [];
      const plan =
        hop.kind === "stair"
          ? stairSplicePlanSamples(
              hop.from,
              hop.to,
              hop.stairPolygon,
              VERTICAL_SPLICE_SAMPLES,
            )
          : lerpPlanSamples(hop.from, hop.to, Math.max(2, VERTICAL_SPLICE_SAMPLES));
      for (let s = 0; s < plan.length; s++) {
        const t = plan.length === 1 ? 0 : s / (plan.length - 1);
        const p = plan[s]!;
        appendSample(shaft, {
          x: p.x,
          y: p.y,
          z: hop.elevFrom + (hop.elevTo - hop.elevFrom) * t,
        });
      }
      if (shaft.length < 2) {
        i += 1;
        continue;
      }
      const entryTip = shaft[0]!;
      const exitTip = shaft[shaft.length - 1]!;

      const entry: WalkSample[] = [];
      appendFloorRunToStair(
        entry,
        segments[hop.segFrom]!.points,
        hop.elevFrom,
        entryTip,
        "entry",
      );
      pushTubeSegment(out, entry, "floor", liftOpts);
      pushTubeSegment(out, shaft, "stair", liftOpts);

      const exit: WalkSample[] = [];
      appendFloorRunToStair(
        exit,
        segments[hop.segTo]!.points,
        hop.elevTo,
        exitTip,
        "exit",
      );
      pushTubeSegment(out, exit, "floor", liftOpts);

      consumed.add(hop.segFrom);
      consumed.add(hop.segTo);
      i += 1;
      continue;
    }

    // Consecutive walk-path hops → one red shaft; blue floors always meet
    // that shaft's tips (never the healed space centroid).
    let j = i + 1;
    while (j < hops.length && hops[j]!.walk) j += 1;
    const lastHop = hops[j - 1]!;

    const shaft: WalkSample[] = [];
    for (const p of hop.walk) appendSample(shaft, p);
    for (let k = i + 1; k < j; k++) {
      const prev = hops[k - 1]!;
      const next = hops[k]!;
      const prevTip = prev.walk?.[prev.walk.length - 1];
      const nextTip = next.walk?.[0];
      if (
        graph &&
        prev.kind === "stair" &&
        next.kind === "stair" &&
        prevTip &&
        nextTip
      ) {
        const walked = landingAStar(
          footprints,
          graph,
          segments[next.segFrom]!.storeyId,
          prevTip,
          nextTip,
        );
        if (walked) {
          const z = next.elevFrom;
          for (const p of walked) appendSample(shaft, { x: p.x, y: p.y, z });
        }
      }
      for (const p of next.walk!) appendSample(shaft, p);
    }
    if (shaft.length < 2) {
      i = j;
      continue;
    }
    const entryTip = shaft[0]!;
    const exitTip = shaft[shaft.length - 1]!;

    const entry: WalkSample[] = [];
    appendFloorRunToStair(
      entry,
      segments[hop.segFrom]!.points,
      hop.elevFrom,
      entryTip,
      "entry",
    );
    pushTubeSegment(out, entry, "floor", liftOpts);
    pushTubeSegment(out, shaft, "stair", liftOpts);

    const exit: WalkSample[] = [];
    appendFloorRunToStair(
      exit,
      segments[lastHop.segTo]!.points,
      lastHop.elevTo,
      exitTip,
      "exit",
    );
    pushTubeSegment(out, exit, "floor", liftOpts);

    consumed.add(hop.segFrom);
    consumed.add(lastHop.segTo);
    for (let k = i; k < j; k++) {
      if (k > i) consumed.add(hops[k]!.segFrom);
    }
    i = j;
  }

  // Any storey run not absorbed into a shaft (same-floor-only leftover).
  for (let s = 0; s < segments.length; s++) {
    if (consumed.has(s)) continue;
    const seg = segments[s]!;
    if (seg.points.length < 1) continue;
    const pts =
      seg.points.length >= 2
        ? seg.points
        : [seg.points[0]!, seg.points[0]!];
    if (pts.length === 2 && almostSamePlan(pts[0]!, pts[1]!)) continue;
    const elevation = elevationForStorey(metres, seg.storeyId);
    const lifted = liftPlanPolylineToThree([...pts], elevation, liftOpts);
    if (lifted.length >= 2) out.push({ points: lifted, role: "floor" });
  }

  return out;
}

/**
 * One lifted polyline per storey that has a usable path slice on the route,
 * plus visual-only stair/lift splices between floors when the route names them.
 */
export function buildRouteTubePolylines(
  args: BuildRouteTubeArgs,
): RouteTubeSegment[] | null {
  const { route, footprints, graph, modelBounds, coordInverse } = args;

  if (!route?.node_ids?.length || !footprints || !modelBounds) {
    return null;
  }

  const ctx = sharedLiftContext(footprints, modelBounds, coordInverse);
  if (!ctx) return null;
  const { metres, liftOpts } = ctx;

  const storeyIds = [
    ...metres.map((s) => s.global_id),
    ...(footprints.storeys ?? []).map((s) => s.global_id),
  ];

  const seen = new Set<string>();
  const segments: { storeyId: string; points: PlanXY[] }[] = [];

  // Walk the route's node list so floor tubes (and splices) follow path order,
  // not the document's storey table order.
  const routeStoreyOrder: string[] = [];
  for (const id of route.node_ids) {
    if (id.startsWith("space:")) {
      const gid = id.slice("space:".length);
      const space = footprints.spaces.find((s) => s.global_id === gid);
      const sid = space?.storey_global_id;
      if (sid && routeStoreyOrder[routeStoreyOrder.length - 1] !== sid) {
        routeStoreyOrder.push(sid);
      }
    }
  }
  const orderedIds = routeStoreyOrder.length
    ? routeStoreyOrder
    : storeyIds;

  for (const id of orderedIds) {
    if (seen.has(id)) continue;
    seen.add(id);
    const line = continuousPolylineForStorey(
      route.node_ids,
      footprints,
      id,
      graph,
    );
    if (line.points.length < 2) continue;
    segments.push({ storeyId: id, points: line.points });
  }

  const verticalLinkIds = route.node_ids.filter(
    (id) => id.startsWith("stair:") || id.startsWith("lift:"),
  );
    const withSplices = appendVerticalTubeSplices({
      segments,
      footprints,
      metres,
      liftOpts,
      verticalLinkIds,
      graph,
    });

  return withSplices.length ? withSplices : null;
}

/**
 * Click-to-click navmesh route → 3D tube polylines, with Plan A stair/lift splices
 * between cross-storey segments. Route `segments` / `points` are unchanged.
 */
export function buildNavmeshRouteTubePolylines(args: {
  segments?: readonly { storeyId: string; points: PlanXY[] }[] | null;
  points?: readonly PlanXY[] | null;
  storeyId?: string | null;
  graphNodeIds?: readonly string[] | null;
  footprints: FootprintsDocument | null;
  modelBounds?: ThreeAabb | null;
  coordInverse?: Mat4Elements | null;
  /** Landing between flights is an A* walk on this graph. */
  graph?: ConnectivityGraph | null;
}): RouteTubeSegment[] | null {
  const {
    segments,
    points,
    storeyId,
    graphNodeIds,
    footprints,
    modelBounds,
    coordInverse,
    graph,
  } = args;
  if (!footprints || !modelBounds) return null;

  if (segments?.length) {
    const ctx = sharedLiftContext(footprints, modelBounds, coordInverse);
    if (!ctx) return null;
    const { metres, liftOpts } = ctx;
    const usable: { storeyId: string; points: PlanXY[] }[] = [];
    for (const seg of segments) {
      if (seg.points.length < 1) continue;
      // Keep single-point landings as hop anchors; drawing is handled inside
      // appendVerticalTubeSplices (absorbed into the shaft or skipped).
      const pts =
        seg.points.length >= 2
          ? [...seg.points]
          : [seg.points[0]!, seg.points[0]!];
      usable.push({ storeyId: seg.storeyId, points: pts });
    }
    if (!usable.length) return null;
    const withSplices = appendVerticalTubeSplices({
      segments: usable,
      footprints,
      metres,
      liftOpts,
      verticalLinkIds: graphNodeIds ?? null,
      graph,
    });
    return withSplices.length ? withSplices : null;
  }

  return buildPlanRouteTubePolylines({
    points: points ? [...points] : null,
    storeyId,
    footprints,
    modelBounds,
    coordInverse: coordInverse ?? null,
  });
}

/**
 * Lift a click-to-click plan polyline (one storey) into Three for the blue tube.
 */
export function buildPlanRouteTubePolylines(args: {
  points: Array<{ x: number; y: number }> | null | undefined;
  storeyId: string | null | undefined;
  footprints: FootprintsDocument | null;
  modelBounds?: ThreeAabb | null;
  coordInverse?: Mat4Elements | null;
}): RouteTubeSegment[] | null {
  const { points, storeyId, footprints, modelBounds, coordInverse } = args;
  if (!points || points.length < 2 || !storeyId || !footprints || !modelBounds) {
    return null;
  }

  const planBounds = footprintPlanBounds(footprints);
  if (!planBounds) return null;

  const modelHeightM = modelBounds.maxY - modelBounds.minY;
  const metres = storeysMetres(footprints, modelHeightM);
  const storeyElevationsM = elevationsForVerticalRemap(
    metres,
    spaceStoreyIds(footprints),
  );
  const liftOpts = resolveRouteTubeLiftOptions({
    planBounds,
    probeElevationM: storeyElevationsM.length
      ? Math.min(...storeyElevationsM)
      : metres.length
        ? Math.min(...metres.map((s) => s.elevation))
        : 0,
    modelBounds,
    storeyElevationsM,
    coordInverse: coordInverse ?? null,
  });

  const elevation = metres.find((s) => s.global_id === storeyId)?.elevation ?? 0;
  const lifted = liftPlanPolylineToThree(points, elevation, liftOpts);
  return lifted.length >= 2 ? [{ points: lifted, role: "floor" }] : null;
}

/**
 * @deprecated Prefer {@link buildRouteTubePolylines}. Returns the first storey
 * polyline only (legacy single-tube callers / tests).
 */
export function buildActiveStoreyRouteTubePoints(
  args: BuildRouteTubeArgs,
): ThreeCameraPosition[] | null {
  const all = buildRouteTubePolylines(args);
  return all?.[0]?.points ?? null;
}
