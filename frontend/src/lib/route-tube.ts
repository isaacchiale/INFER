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

import { inPlanFrame, planFrameFromCore, sampleSmoothPolyline } from "@/lib/floorplan-camera";
import { continuousPolylineForStorey, pointInPolygon } from "@/lib/geometric-path";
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
  /** Door centres the corner fillet must not cut away. */
  pins?: ThreeCameraPosition[];
};

export function footprintPlanBounds(doc: FootprintsDocument): PlanBounds | null {
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  let any = false;
  const core: { x: number; y: number }[] = [];
  for (const s of doc.spaces) {
    if (s.incomplete) continue;
    for (const p of s.polygon) core.push(p);
  }
  const frame = planFrameFromCore(core);
  const push = (x: number, y: number) => {
    if (frame && !inPlanFrame({ x, y }, frame)) return;
    any = true;
    minX = Math.min(minX, x);
    minY = Math.min(minY, y);
    maxX = Math.max(maxX, x);
    maxY = Math.max(maxY, y);
  };
  for (const p of core) push(p.x, p.y);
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

/**
 * A tread-slice line often starts on the first tread, one riser above the
 * landing. LOWZONE's stair is split into kerbs and landings, so that point
 * sits outside the piece outline and an inside-only lead never runs. Step
 * back one tread past the nosing and drop to the landing. A line already at
 * floor height, a vertical column, or a tip several risers up is left alone.
 */
function extendBuriedFlightStart(
  walk: readonly WalkSample[],
  polygon: readonly PlanXY[] | null | undefined,
  elevFrom: number,
  elevTo: number,
): WalkSample[] {
  if (!polygon || polygon.length < 3 || walk.length < 3) return walk.map((p) => ({ ...p }));
  const ring = polygon as { x: number; y: number }[];
  const out = walk.map((p) => ({ ...p }));
  const lowAtStart = out[0]!.z <= out[out.length - 1]!.z;
  const seq = lowAtStart ? out : [...out].reverse();
  const tip = seq[0]!;
  // A vertical end column is the authored-line case. Unroll owns that tip.
  {
    let column = 0;
    let prev = tip;
    for (let i = 1; i < seq.length; i++) {
      const p = seq[i]!;
      const dz = p.z - prev.z;
      const step = Math.hypot(p.x - prev.x, p.y - prev.y);
      prev = p;
      if (dz < 0.08) continue;
      if (step / dz < 0.35) {
        column += dz;
        if (column >= 0.2) return out;
        continue;
      }
      break;
    }
  }

  let plan = 0;
  let rise = 0;
  let prev = tip;
  let ux = 0;
  let uy = 0;
  for (let i = 1; i < seq.length; i++) {
    const p = seq[i]!;
    plan += Math.hypot(p.x - prev.x, p.y - prev.y);
    rise += p.z - prev.z;
    prev = p;
    if (rise > 0.12 && plan > 0.15) {
      const len = Math.hypot(p.x - tip.x, p.y - tip.y);
      if (len < 1e-6) return out;
      ux = (p.x - tip.x) / len;
      uy = (p.y - tip.y) / len;
      break;
    }
  }
  if (ux === 0 && uy === 0) return out;
  const runRatio = plan / rise;
  if (runRatio < 0.45 || runRatio > 3.5) return out;
  const going = Math.min(0.35, Math.max(0.2, plan * (0.17 / rise)));
  const riser = Math.min(0.22, Math.max(0.12, rise * (going / plan)));

  const floor = Math.min(elevFrom, elevTo);
  const above = tip.z - floor;
  const stepsAbove = above / riser;
  // On the landing already, or high enough that this is not the first tread.
  if (stepsAbove <= 0.55 || stepsAbove > 2.6) return out;

  // Only a nearby front edge counts. A far hit is the other side of the landing.
  let clearance = 0;
  if (pointInPolygon(tip.x, tip.y, ring)) {
    const inside = rayRingDistance(tip, { x: -ux, y: -uy }, ring, 1.2);
    if (inside != null && inside <= going * 1.4) clearance = inside;
  }
  const dist = clearance + going * (stepsAbove + 1);
  const zLand = Math.max(floor, tip.z - riser * (dist / going));
  const lead: WalkSample = {
    x: tip.x - ux * dist,
    y: tip.y - uy * dist,
    z: zLand,
  };
  if (lowAtStart) out.unshift(lead);
  else out.push(lead);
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
  // Before the vertical-column unroll. A Duplex stub is already aimed at the
  // first tread; stretching it again drops the tip through the floor. A slice
  // that simply starts inside the outline still needs the lead-in.
  const led = extendBuriedFlightStart(
    drawn,
    args.stairPolygon,
    args.elevFrom,
    args.elevTo,
  );
  const unrolled = unrollVerticalEndStubs(led, args.stairPolygon);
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
  doors?: readonly DoorAim[],
): void {
  const lifted = liftWalkSamples(samples, liftOpts);
  if (lifted.length < 2) return;
  const pins: ThreeCameraPosition[] = [];
  if (doors?.length) {
    for (const sample of samples) {
      for (const door of doors) {
        if (Math.hypot(sample.x - door.x, sample.y - door.y) > 0.02) continue;
        pins.push(ifcPlanToThree(sample.x, sample.y, sample.z, liftOpts));
      }
    }
  }
  out.push(pins.length ? { points: lifted, role, pins } : { points: lifted, role });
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

function isRailingName(name: string | null | undefined): boolean {
  return /rail|raling|balustr|handrail|guard/i.test(name ?? "");
}

function closestOnRing(
  p: PlanXY,
  ring: readonly PlanXY[],
): { x: number; y: number; d: number } {
  let bestD = Infinity;
  let bx = p.x;
  let by = p.y;
  for (let i = 0; i < ring.length; i++) {
    const a = ring[i]!;
    const b = ring[(i + 1) % ring.length]!;
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const l2 = dx * dx + dy * dy;
    const t =
      l2 < 1e-12
        ? 0
        : Math.max(0, Math.min(1, ((p.x - a.x) * dx + (p.y - a.y) * dy) / l2));
    const x = a.x + t * dx;
    const y = a.y + t * dy;
    const d = Math.hypot(p.x - x, p.y - y);
    if (d < bestD) {
      bestD = d;
      bx = x;
      by = y;
    }
  }
  return { x: bx, y: by, d: bestD };
}

function segmentHitsRing(a: PlanXY, b: PlanXY, ring: readonly PlanXY[]): boolean {
  if (ring.length < 3) return false;
  if (pointInPolygon(a.x, a.y, ring) || pointInPolygon(b.x, b.y, ring)) return true;
  const p: WalkSample = { x: a.x, y: a.y, z: 0 };
  const q: WalkSample = { x: b.x, y: b.y, z: 0 };
  for (let i = 0; i < ring.length; i++) {
    if (segmentHitT(p, q, ring[i]!, ring[(i + 1) % ring.length]!) != null) return true;
  }
  return false;
}

function planPolylineHitsRing(points: readonly PlanXY[], ring: readonly PlanXY[]): boolean {
  for (let i = 1; i < points.length; i++) {
    if (segmentHitsRing(points[i - 1]!, points[i]!, ring)) return true;
  }
  return false;
}

/**
 * Railing hulls near this polyline. A flight climbs into the next storey's
 * rail, so a storey whose elevation sits within the sample band counts.
 */
function railingRingsNear(
  footprints: FootprintsDocument,
  samples: readonly WalkSample[],
): PlanXY[][] {
  if (samples.length < 2) return [];
  let x0 = Infinity;
  let y0 = Infinity;
  let x1 = -Infinity;
  let y1 = -Infinity;
  let z0 = Infinity;
  let z1 = -Infinity;
  for (const p of samples) {
    if (p.x < x0) x0 = p.x;
    if (p.y < y0) y0 = p.y;
    if (p.x > x1) x1 = p.x;
    if (p.y > y1) y1 = p.y;
    if (p.z < z0) z0 = p.z;
    if (p.z > z1) z1 = p.z;
  }
  const elevOf = new Map<string, number>();
  for (const s of footprints.storeys ?? []) {
    if (s.elevation != null && Number.isFinite(s.elevation)) elevOf.set(s.global_id, s.elevation);
  }
  const rings: PlanXY[][] = [];
  for (const item of footprints.furniture ?? []) {
    if (item.incomplete || !isRailingName(item.name)) continue;
    const elev = item.storey_global_id ? elevOf.get(item.storey_global_id) : undefined;
    if (elev != null && (elev > z1 + 1.2 || elev + 3.2 < z0 - 0.4)) continue;
    const polys = [item.polygon, ...(item.parts ?? [])];
    for (const poly of polys) {
      if (poly.length < 3) continue;
      let ix0 = Infinity;
      let iy0 = Infinity;
      let ix1 = -Infinity;
      let iy1 = -Infinity;
      for (const p of poly) {
        if (p.x < ix0) ix0 = p.x;
        if (p.y < iy0) iy0 = p.y;
        if (p.x > ix1) ix1 = p.x;
        if (p.y > iy1) iy1 = p.y;
      }
      if (ix1 < x0 - 2 || ix0 > x1 + 2 || iy1 < y0 - 2 || iy0 > y1 + 2) continue;
      rings.push(poly);
    }
  }
  return rings;
}

/**
 * Centreline clearance for the landing curve. The drawn tube radius is
 * 0.14 m, so the mesh stays off the obstacle.
 */
const CURVE_CLEAR_M = 0.4;
/**
 * Railing footprints are convex hulls. A long edge that is not parallel to
 * the chord is the empty span across an L, not a bar. Short edges, and long
 * edges that lie along the chord, are the metal.
 */
const RAIL_EDGE_MAX_M = 0.9;
/** Hits this close to a pinned flight tip cannot be curved away. */
const CURVE_TIP_IGNORE_M = 0.2;
/** Sagitta as a fraction of half the chord. 1 is a semicircle. */
const CURVE_DEFAULT_K = 0.42;
const CURVE_KS = [0.18, 0.28, 0.36, 0.42, 0.5, 0.58, 0.66, 0.74, 0.82, 0.9, 1];

function unitPlan(from: PlanXY, to: PlanXY): PlanXY | null {
  const dx = to.x - from.x;
  const dy = to.y - from.y;
  const len = Math.hypot(dx, dy);
  if (len < 0.2) return null;
  return { x: dx / len, y: dy / len };
}

/** Direction of travel arriving at `from`, from the chain already built. */
function arrivalDir(chain: readonly WalkSample[], from: WalkSample): PlanXY | null {
  for (let i = chain.length - 1; i >= 0; i--) {
    const dir = unitPlan(chain[i]!, from);
    if (dir) return dir;
  }
  return null;
}

/**
 * +1 bulges to the left of the chord (from → to), -1 to the right.
 * 0 means the flights do not turn in plan, so the join stays straight.
 */
function landingTurnSide(
  chain: readonly WalkSample[],
  from: WalkSample,
  to: WalkSample,
  depart: WalkSample | null,
): number {
  const dx = to.x - from.x;
  const dy = to.y - from.y;
  const len = Math.hypot(dx, dy);
  if (len < 0.25) return 0;
  const nx = -dy / len;
  const ny = dx / len;
  const arrive = arrivalDir(chain, from);
  const leave = depart ? unitPlan(to, depart) : null;
  let score = 0;
  let w = 0;
  if (arrive) {
    score += (arrive.x * nx + arrive.y * ny) * 1.2;
    w += 1.2;
  }
  if (leave) {
    score -= leave.x * nx + leave.y * ny;
    w += 1;
  }
  if (w === 0) return 0;
  const avg = score / w;
  if (Math.abs(avg) < 0.35) return 0;
  return avg > 0 ? 1 : -1;
}

/**
 * Circular arc from `from` to `to`. `k` is the sagitta as a fraction of
 * half the chord: 0 is the chord, 1 is a semicircle. Endpoints stay on
 * the flight tips.
 */
function arcLandingSamples(
  from: WalkSample,
  to: WalkSample,
  side: number,
  k: number,
  n = 17,
): WalkSample[] {
  const dx = to.x - from.x;
  const dy = to.y - from.y;
  const len = Math.hypot(dx, dy);
  const h = Math.max(0, k) * (len / 2);
  const count = Math.max(3, n);
  const last = count - 1;
  if (h < 0.02 || len < 1e-4) {
    const straight: WalkSample[] = [];
    for (let i = 0; i < count; i++) {
      const t = i / last;
      straight.push({
        x: from.x + dx * t,
        y: from.y + dy * t,
        z: from.z + (to.z - from.z) * t,
      });
    }
    return straight;
  }
  const radius = (len * len) / (8 * h) + h / 2;
  const nx = -dy / len;
  const ny = dx / len;
  const mx = (from.x + to.x) / 2;
  const my = (from.y + to.y) / 2;
  const cx = mx - side * nx * (radius - h);
  const cy = my - side * ny * (radius - h);
  const a0 = Math.atan2(from.y - cy, from.x - cx);
  const a1 = Math.atan2(to.y - cy, to.x - cx);
  let sweep = a1 - a0;
  while (sweep > Math.PI) sweep -= 2 * Math.PI;
  while (sweep < -Math.PI) sweep += 2 * Math.PI;
  const mid = a0 + sweep / 2;
  const bulge =
    (cx + radius * Math.cos(mid) - mx) * nx * side +
    (cy + radius * Math.sin(mid) - my) * ny * side;
  if (bulge < 0) sweep += sweep > 0 ? -2 * Math.PI : 2 * Math.PI;
  const out: WalkSample[] = [];
  for (let i = 0; i < count; i++) {
    const t = i / last;
    const ang = a0 + sweep * t;
    out.push({
      x: i === 0 ? from.x : i === last ? to.x : cx + radius * Math.cos(ang),
      y: i === 0 ? from.y : i === last ? to.y : cy + radius * Math.sin(ang),
      z: from.z + (to.z - from.z) * t,
    });
  }
  return out;
}

function kPreference(k: number): number {
  const d = Math.abs(k - CURVE_DEFAULT_K);
  return k <= CURVE_DEFAULT_K ? d : d + 1e-4;
}

function pointSegDist(p: PlanXY, a: PlanXY, b: PlanXY): { d: number; t: number } {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const l2 = dx * dx + dy * dy;
  const t = l2 < 1e-12 ? 0 : Math.max(0, Math.min(1, ((p.x - a.x) * dx + (p.y - a.y) * dy) / l2));
  return { d: Math.hypot(p.x - (a.x + t * dx), p.y - (a.y + t * dy)), t };
}

function segSegDist(a: PlanXY, b: PlanXY, c: PlanXY, d: PlanXY): { d: number; t: number } {
  const hit = segmentHitT({ x: a.x, y: a.y, z: 0 }, { x: b.x, y: b.y, z: 0 }, c, d);
  if (hit != null) return { d: 0, t: hit };
  const ac = pointSegDist(c, a, b);
  const ad = pointSegDist(d, a, b);
  const ca = pointSegDist(a, c, d);
  const cb = pointSegDist(b, c, d);
  let best = ac;
  if (ad.d < best.d) best = ad;
  if (ca.d < best.d) best = { d: ca.d, t: 0 };
  if (cb.d < best.d) best = { d: cb.d, t: 1 };
  return best;
}

/**
 * How close the curve comes to railing metal. The hull interior is the empty
 * landing beside the bars, so only the outline counts, and only the edges
 * that are actually bars.
 */
function railEdgeGap(samples: readonly WalkSample[], rings: readonly (readonly PlanXY[])[]): number {
  if (samples.length < 2 || rings.length === 0) return 0;
  const ax = samples[0]!.x;
  const ay = samples[0]!.y;
  const bx = samples[samples.length - 1]!.x;
  const by = samples[samples.length - 1]!.y;
  const chordLen = Math.hypot(bx - ax, by - ay) || 1;
  const ux = (bx - ax) / chordLen;
  const uy = (by - ay) / chordLen;
  let gap = 0;
  for (const ring of rings) {
    for (let e = 0; e < ring.length; e++) {
      const c = ring[e]!;
      const d = ring[(e + 1) % ring.length]!;
      const elen = Math.hypot(d.x - c.x, d.y - c.y);
      if (elen < 0.05) continue;
      const parallel = Math.abs(((d.x - c.x) / elen) * ux + ((d.y - c.y) / elen) * uy) > 0.85;
      if (elen > RAIL_EDGE_MAX_M && !parallel) continue;
      for (let i = 1; i < samples.length; i++) {
        const a = samples[i - 1]!;
        const b = samples[i]!;
        const segLen = Math.hypot(b.x - a.x, b.y - a.y);
        if (segLen < 1e-6) continue;
        const hit = segSegDist(a, b, c, d);
        const along = hit.t * segLen;
        const fromTip =
          i === 1 ? along : i === samples.length - 1 ? segLen - along : CURVE_TIP_IGNORE_M + 1;
        if (fromTip < CURVE_TIP_IGNORE_M) continue;
        if (hit.d < CURVE_CLEAR_M) gap += CURVE_CLEAR_M - hit.d;
      }
    }
  }
  return gap;
}

/** How far the curve sits inside a solid obstacle or inside its clearance band. */
function solidGap(samples: readonly WalkSample[], rings: readonly (readonly PlanXY[])[]): number {
  let gap = 0;
  for (const ring of rings) {
    if (ring.length < 3) continue;
    for (let i = 1; i < samples.length - 1; i++) {
      const p = samples[i]!;
      if (pointInPolygon(p.x, p.y, ring)) {
        gap += closestOnRing(p, ring).d + CURVE_CLEAR_M;
        continue;
      }
      const d = closestOnRing(p, ring).d;
      if (d < CURVE_CLEAR_M) gap += CURVE_CLEAR_M - d;
    }
    for (let i = 1; i < samples.length; i++) {
      const a = samples[i - 1]!;
      const b = samples[i]!;
      if (!segmentHitsRing(a, b, ring)) continue;
      const aIn = pointInPolygon(a.x, a.y, ring);
      const bIn = pointInPolygon(b.x, b.y, ring);
      if (i === 1 && aIn && !bIn) continue;
      if (i === samples.length - 1 && bIn && !aIn) continue;
      if (!aIn && !bIn) gap += CURVE_CLEAR_M;
    }
  }
  return gap;
}

function wallRingsNear(
  footprints: FootprintsDocument,
  samples: readonly WalkSample[],
): PlanXY[][] {
  if (samples.length < 2) return [];
  let x0 = Infinity;
  let y0 = Infinity;
  let x1 = -Infinity;
  let y1 = -Infinity;
  let z0 = Infinity;
  let z1 = -Infinity;
  for (const p of samples) {
    if (p.x < x0) x0 = p.x;
    if (p.y < y0) y0 = p.y;
    if (p.x > x1) x1 = p.x;
    if (p.y > y1) y1 = p.y;
    if (p.z < z0) z0 = p.z;
    if (p.z > z1) z1 = p.z;
  }
  const elevOf = new Map<string, number>();
  for (const s of footprints.storeys ?? []) {
    if (s.elevation != null && Number.isFinite(s.elevation)) elevOf.set(s.global_id, s.elevation);
  }
  const rings: PlanXY[][] = [];
  for (const wall of footprints.walls ?? []) {
    if (wall.incomplete || wall.polygon.length < 3) continue;
    const elev = wall.storey_global_id ? elevOf.get(wall.storey_global_id) : undefined;
    if (elev != null && (elev > z1 + 1.2 || elev + 3.2 < z0 - 0.4)) continue;
    let ix0 = Infinity;
    let iy0 = Infinity;
    let ix1 = -Infinity;
    let iy1 = -Infinity;
    for (const p of wall.polygon) {
      if (p.x < ix0) ix0 = p.x;
      if (p.y < iy0) iy0 = p.y;
      if (p.x > ix1) ix1 = p.x;
      if (p.y > iy1) iy1 = p.y;
    }
    if (ix1 < x0 - 2 || ix0 > x1 + 2 || iy1 < y0 - 2 || iy0 > y1 + 2) continue;
    rings.push(wall.polygon);
  }
  return rings;
}

/** True when the ring swallows both the chord and a full semicircle. */
function ringWrapsTurn(
  ring: readonly PlanXY[],
  from: WalkSample,
  to: WalkSample,
  side: number,
): boolean {
  const mid = { x: (from.x + to.x) / 2, y: (from.y + to.y) / 2 };
  if (!pointInPolygon(mid.x, mid.y, ring)) return false;
  const peak = arcLandingSamples(from, to, side, 1, 3)[1]!;
  return pointInPolygon(peak.x, peak.y, ring);
}

function landingRailRings(
  footprints: FootprintsDocument,
  from: WalkSample,
  to: WalkSample,
  side: number,
): PlanXY[][] {
  const probe = arcLandingSamples(from, to, side, 1.15, 8);
  return railingRingsNear(footprints, probe).filter((ring) => ring.length >= 2);
}

function landingWallRings(
  footprints: FootprintsDocument,
  from: WalkSample,
  to: WalkSample,
  side: number,
): PlanXY[][] {
  const probe = arcLandingSamples(from, to, side, 1.15, 8);
  const rings: PlanXY[][] = [];
  for (const ring of wallRingsNear(footprints, probe)) {
    if (ring.length < 3) continue;
    if (pointInPolygon(from.x, from.y, ring) && pointInPolygon(to.x, to.y, ring)) continue;
    if (ringWrapsTurn(ring, from, to, side)) continue;
    rings.push(ring);
  }
  return rings;
}

/**
 * Arc across the turn. Starts flatter than a semicircle. A railing on the
 * bend pushes the arc out until the centreline clears the bars; a wall stops
 * it from going rounder. Among curves that clear, the one nearest the default
 * wins, and a tie goes to the flatter curve.
 */
function fittedLandingCurve(
  from: WalkSample,
  to: WalkSample,
  side: number,
  footprints: FootprintsDocument,
): WalkSample[] {
  const rails = landingRailRings(footprints, from, to, side);
  const walls = landingWallRings(footprints, from, to, side);
  let bestClear: WalkSample[] | null = null;
  let bestPref = Infinity;
  let bestScore = Infinity;
  let bestScorePref = Infinity;
  let bestScoreSamples = arcLandingSamples(from, to, side, CURVE_DEFAULT_K);
  for (const k of CURVE_KS) {
    const samples = arcLandingSamples(from, to, side, k);
    const railsGap = railEdgeGap(samples, rails);
    const wallsGap = solidGap(samples, walls);
    const pref = kPreference(k);
    if (railsGap <= 1e-4 && wallsGap <= 1e-4 && pref < bestPref) {
      bestPref = pref;
      bestClear = samples;
    }
    const score = wallsGap * 8 + railsGap;
    if (score < bestScore - 1e-4 || (Math.abs(score - bestScore) <= 1e-4 && pref < bestScorePref)) {
      bestScore = score;
      bestScorePref = pref;
      bestScoreSamples = samples;
    }
  }
  return bestClear ?? bestScoreSamples;
}

/** Leaf centre the walk actually used. A shortcut farther out misses the opening. */
const DOOR_PASS_M = 0.4;
/**
 * Straight run through the leaf, each side of the centre. The bend starts
 * at the end of this run, in the room.
 */
const DOOR_THROUGH_M = 0.2;
/**
 * Vertices this close to the leaf are the crossing itself and are replaced
 * by that run. Farther out, the walk's wall clearance is kept.
 */
const DOOR_DROP_M = 0.35;

type DoorAim = PlanXY & { nx: number; ny: number };

function distToPlanSegment(p: PlanXY, a: PlanXY, b: PlanXY): number {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const l2 = dx * dx + dy * dy;
  if (l2 < 1e-12) return Math.hypot(p.x - a.x, p.y - a.y);
  const t = Math.max(0, Math.min(1, ((p.x - a.x) * dx + (p.y - a.y) * dy) / l2));
  return Math.hypot(p.x - (a.x + t * dx), p.y - (a.y + t * dy));
}

function distToPlanPolyline(p: PlanXY, pts: readonly PlanXY[]): number {
  if (pts.length === 0) return Infinity;
  if (pts.length === 1) return Math.hypot(p.x - pts[0]!.x, p.y - pts[0]!.y);
  let best = Infinity;
  for (let i = 1; i < pts.length; i++) {
    best = Math.min(best, distToPlanSegment(p, pts[i - 1]!, pts[i]!));
  }
  return best;
}

function doorPointsForStorey(
  footprints: FootprintsDocument,
  storeyId: string,
): DoorAim[] {
  const out: DoorAim[] = [];
  for (const door of footprints.doors ?? []) {
    if (door.incomplete || !door.point || door.storey_global_id !== storeyId) continue;
    const n = door.normal;
    const len = n ? Math.hypot(n.x, n.y) : 0;
    out.push({
      x: door.point.x,
      y: door.point.y,
      nx: len > 1e-6 && n ? n.x / len : 0,
      ny: len > 1e-6 && n ? n.y / len : 0,
    });
  }
  return out;
}

/**
 * True when the walk passes through a door and `shortened` does not.
 * The stair shortcut drops vertices within a few metres of the flight tip;
 * on this building that tip sits about a metre from the door, so the chord
 * runs beside the leaf.
 */
function shortcutMissesUsedDoor(
  walk: readonly PlanXY[],
  shortened: readonly PlanXY[],
  doors: readonly PlanXY[],
): boolean {
  for (const door of doors) {
    if (distToPlanPolyline(door, walk) > DOOR_PASS_M) continue;
    if (distToPlanPolyline(door, shortened) > DOOR_PASS_M) return true;
  }
  return false;
}

function orientCrossing(axis: PlanXY, before: readonly PlanXY[], after: readonly PlanXY[], door: PlanXY): PlanXY {
  const anchor = before.length ? before[before.length - 1] : null;
  const ahead = after.length ? after[0] : null;
  const dir = anchor && ahead
    ? { x: ahead.x - anchor.x, y: ahead.y - anchor.y }
    : anchor
      ? { x: door.x - anchor.x, y: door.y - anchor.y }
      : ahead
        ? { x: ahead.x - door.x, y: ahead.y - door.y }
        : null;
  if (dir && dir.x * axis.x + dir.y * axis.y < 0) return { x: -axis.x, y: -axis.y };
  return axis;
}

function dedupePlan(points: readonly PlanXY[]): PlanXY[] {
  const out: PlanXY[] = [];
  for (const p of points) {
    const last = out[out.length - 1];
    if (last && Math.hypot(last.x - p.x, last.y - p.y) <= 0.05) continue;
    out.push(p);
  }
  return out;
}

/**
 * Replace the local approach with a straight run through the leaf centre.
 * Only the crossing itself is replaced. The walk on either side, including
 * its clearance from walls, stays.
 */
function pinPlanThroughDoors(
  plan: readonly PlanXY[],
  walk: readonly PlanXY[],
  doors: readonly DoorAim[],
  tip: PlanXY,
): PlanXY[] {
  let pts = plan;
  for (const door of doors) {
    if (distToPlanPolyline(door, walk) > DOOR_PASS_M) continue;
    // The walk already curves through this door. A straight stub here is the kink.
    if (distToPlanPolyline(door, pts) <= DOOR_PASS_M) continue;
    if (pts.length < 2) continue;
    let bestI = 1;
    let bestD = Infinity;
    for (let i = 1; i < pts.length; i++) {
      const d = distToPlanSegment(door, pts[i - 1]!, pts[i]!);
      if (d < bestD) {
        bestD = d;
        bestI = i;
      }
    }
    const isTip = (p: PlanXY) => Math.hypot(p.x - tip.x, p.y - tip.y) <= 0.05;
    const keep = (p: PlanXY) => isTip(p) || Math.hypot(p.x - door.x, p.y - door.y) > DOOR_DROP_M;
    const before = pts.slice(0, bestI).filter(keep);
    const after = pts.slice(bestI).filter(keep);
    let axis = { x: door.nx, y: door.ny };
    if (Math.hypot(axis.x, axis.y) < 1e-6) {
      const a = before.length ? before[before.length - 1] : null;
      const b = after.length ? after[0] : null;
      const dx = a ? door.x - a.x : b ? b.x - door.x : 0;
      const dy = a ? door.y - a.y : b ? b.y - door.y : 1;
      const len = Math.hypot(dx, dy) || 1;
      axis = { x: dx / len, y: dy / len };
    }
    axis = orientCrossing(axis, before, after, door);
    const centre = { x: door.x, y: door.y };
    const entry = { x: door.x - axis.x * DOOR_THROUGH_M, y: door.y - axis.y * DOOR_THROUGH_M };
    const exit = { x: door.x + axis.x * DOOR_THROUGH_M, y: door.y + axis.y * DOOR_THROUGH_M };
    pts = dedupePlan([...before, entry, centre, exit, ...after]);
  }
  return pts;
}

/**
 * Append a floor run that meets the stair at `stairEnd` (walk-path tip).
 * The junction uses the stair tip's Z so the tube does not dip to the
 * storey elevation at a room centroid.
 *
 * The navmesh walk already goes around railings. Retargeting onto the
 * flight tip can throw that detour away; if the shortcut crosses a rail,
 * keep the walk. A door the walk used is then pinned to the leaf centre,
 * with a straight run long enough that the bend into the stair happens
 * outside the frame.
 */
function appendFloorRunToStair(
  chain: WalkSample[],
  points: readonly PlanXY[],
  floorElevation: number,
  stairEnd: WalkSample,
  side: "entry" | "exit",
  rings: readonly (readonly PlanXY[])[] = [],
  doorPoints: readonly DoorAim[] = [],
): void {
  const retargeted = retargetFloorRunToStairEnd(points, stairEnd, side);
  const hits = (pts: readonly PlanXY[]) => rings.some((ring) => planPolylineHitsRing(pts, ring));
  const trimmed = hits(retargeted) && !hits(points) ? [...points] : retargeted;
  const tip = { x: stairEnd.x, y: stairEnd.y };
  const withTip = (pts: readonly PlanXY[]): PlanXY[] =>
    side === "entry" ? [...pts.slice(0, -1), tip] : [tip, ...pts.slice(1)];
  let plan = withTip(trimmed);
  if (shortcutMissesUsedDoor(points, plan, doorPoints)) {
    plan = withTip(points);
    // The door was the endpoint the tip swap removed.
    if (shortcutMissesUsedDoor(points, plan, doorPoints)) {
      plan = side === "entry" ? [...points, tip] : [tip, ...points];
    }
  }
  plan = sampleSmoothPolyline(pinPlanThroughDoors(plan, points, doorPoints, tip));
  for (let i = 0; i < plan.length; i++) {
    const p = plan[i]!;
    const isTip = side === "entry" ? i === plan.length - 1 : i === 0;
    appendSample(chain, {
      x: p.x,
      y: p.y,
      z: isTip ? stairEnd.z : floorElevation,
    });
  }
}

/** Partial flights closer than this to the hop height are already one climb. */
const HOP_COVERED_FRACTION = 0.75;
/** Another round of the same shaft, in plan, not a stair across the floor. */
const LANDING_SHAFT_M = 8;
/** Kerbs are thinner than this. A landing slab is the piece the thread follows. */
const LANDING_MIN_SLAB_M2 = 2;

function polygonArea(poly: readonly PlanXY[]): number {
  let sum = 0;
  for (let i = 0; i < poly.length; i++) {
    const p = poly[i]!;
    const q = poly[(i + 1) % poly.length]!;
    sum += p.x * q.y - q.x * p.y;
  }
  return Math.abs(sum) / 2;
}

function stairPlanCentroid(stair: StairFootprint): PlanXY | null {
  if (stair.polygon.length >= 3) {
    let x = 0;
    let y = 0;
    for (const p of stair.polygon) {
      x += p.x;
      y += p.y;
    }
    return { x: x / stair.polygon.length, y: y / stair.polygon.length };
  }
  const walk = stair.walk_path;
  if (!walk?.length) return null;
  let x = 0;
  let y = 0;
  for (const p of walk) {
    x += p.x;
    y += p.y;
  }
  return { x: x / walk.length, y: y / walk.length };
}

function walkPlanBox(walk: readonly WalkSample[]): {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
} {
  let x0 = Infinity;
  let y0 = Infinity;
  let x1 = -Infinity;
  let y1 = -Infinity;
  for (const p of walk) {
    if (p.x < x0) x0 = p.x;
    if (p.y < y0) y0 = p.y;
    if (p.x > x1) x1 = p.x;
    if (p.y > y1) y1 = p.y;
  }
  return { x0, y0, x1, y1 };
}

function planBoxesNear(
  a: { x0: number; y0: number; x1: number; y1: number },
  b: { x0: number; y0: number; x1: number; y1: number },
  pad: number,
): boolean {
  return a.x0 - pad <= b.x1 && b.x0 <= a.x1 + pad && a.y0 - pad <= b.y1 && b.y0 <= a.y1 + pad;
}

/** Same centreline copied onto a kerb and its landing counts once. */
function walkIdentity(walk: readonly WalkSample[]): string {
  const a = walk[0]!;
  const b = walk[walk.length - 1]!;
  const r = (n: number) => Math.round(n * 5) / 5;
  return `${r(a.x)},${r(a.y)},${r(a.z)},${r(b.x)},${r(b.y)},${r(b.z)}`;
}

function climbOrder(walk: readonly WalkSample[]): WalkSample[] {
  const copy = walk.map((p) => ({ ...p }));
  if (copy[0]!.z > copy[copy.length - 1]!.z + 0.05) copy.reverse();
  return copy;
}

/**
 * Landing slab under the gap between two flight tips.
 * The smallest stair polygon that contains the midpoint — a kerb is too thin
 * to qualify, and a larger wrapper loses to the slab itself.
 */
function landingSlabPolygon(
  footprints: FootprintsDocument,
  from: PlanXY,
  to: PlanXY,
  near: PlanXY,
): readonly PlanXY[] | null {
  const mid = { x: (from.x + to.x) / 2, y: (from.y + to.y) / 2 };
  let best: { area: number; poly: readonly PlanXY[] } | null = null;
  for (const stair of footprints.stairs ?? []) {
    const poly = stair.polygon;
    if (stair.incomplete || poly.length < 3) continue;
    if (!pointInPolygon(mid.x, mid.y, poly)) continue;
    const area = polygonArea(poly);
    if (area < LANDING_MIN_SLAB_M2) continue;
    const centre = stairPlanCentroid(stair);
    if (!centre || Math.hypot(centre.x - near.x, centre.y - near.y) > 12) continue;
    if (!best || area < best.area) best = { area, poly };
  }
  return best?.poly ?? null;
}

/**
 * Straight run across a landing when the flights do not turn in plan.
 * A landing slab uses its long axis. The tips stay put so the tube meets
 * the flights. A real turn uses {@link fittedLandingCurve} instead.
 */
function landingThread(
  from: WalkSample,
  to: WalkSample,
  polygon: readonly PlanXY[] | null,
): WalkSample[] {
  const plan = stairSplicePlanSamples(from, to, polygon, 8);
  const out: WalkSample[] = [];
  const last = plan.length - 1;
  for (let i = 0; i < plan.length; i++) {
    const t = last === 0 ? 0 : i / last;
    const p = plan[i]!;
    out.push({
      x: i === 0 ? from.x : i === last ? to.x : p.x,
      y: i === 0 ? from.y : i === last ? to.y : p.y,
      z: from.z + (to.z - from.z) * t,
    });
  }
  return out;
}

function appendLandingThread(
  chain: WalkSample[],
  from: WalkSample,
  to: WalkSample,
  polygon: readonly PlanXY[] | null,
  footprints: FootprintsDocument,
  depart: WalkSample | null,
): void {
  if (Math.hypot(to.x - from.x, to.y - from.y) < 0.25) return;
  let a = from;
  let b = to;
  if (Math.abs(from.z - to.z) < 0.4) {
    const z = (from.z + to.z) / 2;
    a = { ...from, z };
    b = { ...to, z };
    const prev = chain[chain.length - 1];
    if (prev && Math.hypot(prev.x - from.x, prev.y - from.y) < 0.08) {
      chain[chain.length - 1] = { ...prev, z };
    }
  }
  const side = landingTurnSide(chain, a, b, depart);
  const thread =
    side === 0 ? landingThread(a, b, polygon) : fittedLandingCurve(a, b, side, footprints);
  for (const p of thread) appendSample(chain, p);
}

/**
 * Rounds of one shaft that together climb a storey taller than a single flight.
 * A walk that already covers the hop is left alone — that line already follows
 * its own landing corners. Identical lines on a kerb and its landing collapse.
 */
function shaftRounds(
  footprints: FootprintsDocument,
  primary: StairFootprint,
  elevFrom: number,
  elevTo: number,
): StairFootprint[] {
  const walk = primary.walk_path;
  const span = walk?.length ? walkPathZSpan(walk) : null;
  const hopLo = Math.min(elevFrom, elevTo);
  const hopHi = Math.max(elevFrom, elevTo);
  const hopH = hopHi - hopLo;
  if (!walk || !span || hopH < 0.5) return [primary];
  if (span.z1 - span.z0 >= hopH * HOP_COVERED_FRACTION) return [primary];
  const origin = stairPlanCentroid(primary);
  const primaryBox = walkPlanBox(walk);
  if (!origin) return [primary];

  const bestByKey = new Map<string, StairFootprint>();
  for (const stair of footprints.stairs ?? []) {
    const piece = stair.walk_path;
    if (!piece || piece.length < 2) continue;
    const pieceSpan = walkPathZSpan(piece);
    if (!pieceSpan) continue;
    if (pieceSpan.z1 - pieceSpan.z0 >= hopH * HOP_COVERED_FRACTION) continue;
    if (elevationOverlap(pieceSpan.z0, pieceSpan.z1, hopLo, hopHi) < 0.8) continue;
    const centre = stairPlanCentroid(stair);
    if (!centre || Math.hypot(centre.x - origin.x, centre.y - origin.y) > LANDING_SHAFT_M) {
      continue;
    }
    if (!planBoxesNear(primaryBox, walkPlanBox(piece), 2.5)) continue;
    const key = walkIdentity(piece);
    const prev = bestByKey.get(key);
    if (!prev || polygonArea(stair.polygon) > polygonArea(prev.polygon)) {
      bestByKey.set(key, stair);
    }
  }
  const rounds = [...bestByKey.values()];
  if (rounds.length < 2) return [primary];
  rounds.sort((a, b) => walkPathZSpan(a.walk_path!)!.z0 - walkPathZSpan(b.walk_path!)!.z0);
  return rounds;
}

/** Low-to-high rounds of one hop, with a landing thread in each plan gap. */
function stitchFlightWalks(
  rounds: readonly StairFootprint[],
  footprints: FootprintsDocument,
  near: PlanXY,
): WalkSample[] {
  const out: WalkSample[] = [];
  for (const round of rounds) {
    const seq = climbOrder(round.walk_path!);
    if (out.length) {
      const from = out[out.length - 1]!;
      const to = seq[0]!;
      if (Math.abs(from.z - to.z) < 0.4) {
        const z = (from.z + to.z) / 2;
        for (let i = 0; i < seq.length; i++) {
          if (seq[i]!.z < z) seq[i] = { ...seq[i]!, z };
          else break;
        }
      }
      appendLandingThread(
        out,
        out[out.length - 1]!,
        seq[0]!,
        landingSlabPolygon(footprints, from, seq[0]!, near),
        footprints,
        seq.length > 1 ? seq[1]! : null,
      );
    }
    for (const p of seq) appendSample(out, p);
  }
  return out;
}

function planLength(walk: readonly WalkSample[]): number {
  let n = 0;
  for (let i = 1; i < walk.length; i++) {
    n += Math.hypot(walk[i]!.x - walk[i - 1]!.x, walk[i]!.y - walk[i - 1]!.y);
  }
  return n;
}

/**
 * A full walking line in this shaft already follows the landing.
 * Stitching the short kerbs instead draws a chord across the turn, through
 * the railing. Use the longest line that actually covers the hop.
 */
function longerCoveringWalk(
  footprints: FootprintsDocument,
  primary: StairFootprint,
  elevFrom: number,
  elevTo: number,
): StairFootprint | null {
  const hopLo = Math.min(elevFrom, elevTo);
  const hopHi = Math.max(elevFrom, elevTo);
  const hopH = hopHi - hopLo;
  const primaryWalk = primary.walk_path;
  if (hopH < 0.5 || !primaryWalk || primaryWalk.length < 2) return null;
  const origin = stairPlanCentroid(primary);
  if (!origin) return null;
  const primaryBox = walkPlanBox(primaryWalk);
  let best: StairFootprint | null = null;
  let bestLen = -1;
  for (const stair of footprints.stairs ?? []) {
    const piece = stair.walk_path;
    if (!piece || piece.length < 2) continue;
    const span = walkPathZSpan(piece);
    if (!span || span.z1 - span.z0 < hopH * HOP_COVERED_FRACTION) continue;
    if (elevationOverlap(span.z0, span.z1, hopLo, hopHi) < 0.8) continue;
    const centre = stairPlanCentroid(stair);
    if (!centre || Math.hypot(centre.x - origin.x, centre.y - origin.y) > LANDING_SHAFT_M) {
      continue;
    }
    if (!planBoxesNear(primaryBox, walkPlanBox(piece), 2.5)) continue;
    const len = planLength(piece);
    if (len > bestLen) {
      best = stair;
      bestLen = len;
    }
  }
  if (!best) return null;
  const primarySpan = walkPathZSpan(primaryWalk);
  const primaryCovers =
    primarySpan != null && primarySpan.z1 - primarySpan.z0 >= hopH * HOP_COVERED_FRACTION;
  if (primaryCovers && planLength(primaryWalk) >= bestLen - 0.05) return null;
  return best;
}

function walkSamplesCoveringHop(args: {
  footprints: FootprintsDocument;
  stair: StairFootprint;
  from: PlanXY;
  to: PlanXY;
  elevFrom: number;
  elevTo: number;
}): WalkSample[] {
  const covered = longerCoveringWalk(
    args.footprints,
    args.stair,
    args.elevFrom,
    args.elevTo,
  );
  const stair = covered ?? args.stair;
  const rounds = covered
    ? [stair]
    : shaftRounds(args.footprints, args.stair, args.elevFrom, args.elevTo);
  const near =
    stairPlanCentroid(args.stair) ?? {
      x: (args.from.x + args.to.x) / 2,
      y: (args.from.y + args.to.y) / 2,
    };
  const walkPath =
    rounds.length >= 2
      ? stitchFlightWalks(rounds, args.footprints, near)
      : stair.walk_path!;
  return walkPathSamplesForHop({
    from: args.from,
    to: args.to,
    elevFrom: args.elevFrom,
    elevTo: args.elevTo,
    walkPath,
    stairPolygon: stair.polygon.length >= 3 ? stair.polygon : null,
    walkPathMethod: stair.walk_path_method,
  });
}

/**
 * Build route tubes for a multi-storey navmesh path.
 *
 * Floor runs (blue) and stair/lift climbs (red) are separate segments that
 * meet at the walk-path tips — so you can see exactly where the shaft starts
 * and ends between storeys. An intermediate landing is a flat curve between
 * the flight tips, bent only enough to clear walls and railings. The blue
 * floor tube meets the shaft only at the first and last landing.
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
  /** Kept so callers can still pass the route graph. Landing threads do not use it. */
  graph?: ConnectivityGraph | null;
}): RouteTubeSegment[] {
  const { segments, footprints, metres, liftOpts, verticalLinkIds } = args;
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
    const walk =
      stair?.walk_path && stair.walk_path.length >= 2
        ? walkSamplesCoveringHop({
            footprints,
            stair,
            from,
            to,
            elevFrom,
            elevTo,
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
      const rings = railingRingsNear(footprints, shaft);
      const entryTip = shaft[0]!;
      const exitTip = shaft[shaft.length - 1]!;

      const entry: WalkSample[] = [];
      appendFloorRunToStair(
        entry,
        segments[hop.segFrom]!.points,
        hop.elevFrom,
        entryTip,
        "entry",
        rings,
        doorPointsForStorey(footprints, segments[hop.segFrom]!.storeyId),
      );
      pushTubeSegment(
        out,
        entry,
        "floor",
        liftOpts,
        doorPointsForStorey(footprints, segments[hop.segFrom]!.storeyId),
      );
      pushTubeSegment(out, shaft, "stair", liftOpts);

      const exit: WalkSample[] = [];
      appendFloorRunToStair(
        exit,
        segments[hop.segTo]!.points,
        hop.elevTo,
        exitTip,
        "exit",
        rings,
        doorPointsForStorey(footprints, segments[hop.segTo]!.storeyId),
      );
      pushTubeSegment(
        out,
        exit,
        "floor",
        liftOpts,
        doorPointsForStorey(footprints, segments[hop.segTo]!.storeyId),
      );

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
        prev.kind === "stair" &&
        next.kind === "stair" &&
        prevTip &&
        nextTip
      ) {
        const near = {
          x: (prevTip.x + nextTip.x) / 2,
          y: (prevTip.y + nextTip.y) / 2,
        };
        appendLandingThread(
          shaft,
          prevTip,
          nextTip,
          landingSlabPolygon(footprints, prevTip, nextTip, near),
          footprints,
          next.walk && next.walk.length > 1 ? next.walk[1]! : null,
        );
      }
      for (const p of next.walk!) appendSample(shaft, p);
    }
    if (shaft.length < 2) {
      i = j;
      continue;
    }
    const rings = railingRingsNear(footprints, shaft);
    const entryTip = shaft[0]!;
    const exitTip = shaft[shaft.length - 1]!;

    const entry: WalkSample[] = [];
    appendFloorRunToStair(
      entry,
      segments[hop.segFrom]!.points,
      hop.elevFrom,
      entryTip,
      "entry",
      rings,
      doorPointsForStorey(footprints, segments[hop.segFrom]!.storeyId),
    );
    pushTubeSegment(
      out,
      entry,
      "floor",
      liftOpts,
      doorPointsForStorey(footprints, segments[hop.segFrom]!.storeyId),
    );
    pushTubeSegment(out, shaft, "stair", liftOpts);

    const exit: WalkSample[] = [];
    appendFloorRunToStair(
      exit,
      segments[lastHop.segTo]!.points,
      lastHop.elevTo,
      exitTip,
      "exit",
      rings,
      doorPointsForStorey(footprints, segments[lastHop.segTo]!.storeyId),
    );
    pushTubeSegment(
      out,
      exit,
      "floor",
      liftOpts,
      doorPointsForStorey(footprints, segments[lastHop.segTo]!.storeyId),
    );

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
  /** Unused by the landing thread. Accepted so existing callers keep compiling. */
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
          ? sampleSmoothPolyline(seg.points)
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
  const lifted = liftPlanPolylineToThree(sampleSmoothPolyline(points), elevation, liftOpts);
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
