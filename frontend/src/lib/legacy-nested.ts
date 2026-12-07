import type { Point2D } from "@/types/footprints";
import { pointInSpace } from "@/lib/geometric-path";

/** Same gates as the backend nested-parent test. */
const CHILD_VERTEX_IN_PARENT = 0.85;
const CHILD_AREA_RATIO_MAX = 0.98;
const PARENT_COVERAGE_MIN = 0.5;
const VERTEX_INSET_M = 0.05;
const AREA_EPS = 1e-4;

export type NestedProbeSpace = {
  global_id: string;
  storey_global_id: string | null;
  polygon: Point2D[];
  holes?: Point2D[][];
  incomplete?: boolean;
};

function polygonArea(polygon: Point2D[]): number {
  if (polygon.length < 3) return 0;
  let acc = 0;
  const n = polygon.length;
  for (let i = 0; i < n; i++) {
    const j = (i + 1) % n;
    const a = polygon[i]!;
    const b = polygon[j]!;
    acc += a.x * b.y - b.x * a.y;
  }
  return Math.abs(acc) * 0.5;
}

function bbox(polygon: Point2D[]): [number, number, number, number] | null {
  if (!polygon.length) return null;
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const p of polygon) {
    if (p.x < minX) minX = p.x;
    if (p.y < minY) minY = p.y;
    if (p.x > maxX) maxX = p.x;
    if (p.y > maxY) maxY = p.y;
  }
  return [minX, minY, maxX, maxY];
}

/** Corners pulled toward the vertex average so a shared wall is not on the outline. */
function insetTowardCentroid(polygon: Point2D[]): Point2D[] {
  const n = polygon.length;
  if (n < 3) return polygon;
  let cx = 0;
  let cy = 0;
  for (const p of polygon) {
    cx += p.x;
    cy += p.y;
  }
  cx /= n;
  cy /= n;
  const out: Point2D[] = [];
  for (const p of polygon) {
    const dx = cx - p.x;
    const dy = cy - p.y;
    const d = Math.hypot(dx, dy);
    if (d < 1e-9) {
      out.push(p);
      continue;
    }
    const t = Math.min(VERTEX_INSET_M, d * 0.5) / d;
    out.push({ x: p.x + dx * t, y: p.y + dy * t });
  }
  return out;
}

function contained(child: NestedProbeSpace, parent: NestedProbeSpace): boolean {
  if (child.polygon.length < 3 || parent.polygon.length < 3) return false;
  const cb = bbox(child.polygon);
  const pb = bbox(parent.polygon);
  if (cb && pb) {
    if (
      cb[0] < pb[0] - 1e-6 ||
      cb[1] < pb[1] - 1e-6 ||
      cb[2] > pb[2] + 1e-6 ||
      cb[3] > pb[3] + 1e-6
    ) {
      return false;
    }
  }
  const probes = insetTowardCentroid(child.polygon);
  let inside = 0;
  for (const p of probes) {
    if (pointInSpace(p.x, p.y, parent.polygon, parent.holes)) inside += 1;
  }
  if (inside / probes.length < CHILD_VERTEX_IN_PARENT) return false;
  let cx = 0;
  let cy = 0;
  for (const p of child.polygon) {
    cx += p.x;
    cy += p.y;
  }
  cx /= child.polygon.length;
  cy /= child.polygon.length;
  return pointInSpace(cx, cy, parent.polygon, parent.holes);
}

/**
 * Spaces the old nested rule would flag: at least one contained child, but
 * those children cover less than half the parent. Current nested parents
 * (coverage at least half) are omitted so the graph can draw them red.
 */
export function legacyNestedParentIds(spaces: NestedProbeSpace[]): Set<string> {
  const byStorey = new Map<string | null, NestedProbeSpace[]>();
  for (const space of spaces) {
    if (space.incomplete || !space.polygon || space.polygon.length < 3) continue;
    const key = space.storey_global_id;
    const group = byStorey.get(key);
    if (group) group.push(space);
    else byStorey.set(key, [space]);
  }

  const parents = new Set<string>();
  for (const group of byStorey.values()) {
    const areas = new Map<string, number>();
    for (const space of group) areas.set(space.global_id, polygonArea(space.polygon));
    for (const parent of group) {
      const pa = areas.get(parent.global_id) ?? 0;
      if (pa <= AREA_EPS) continue;
      let covered = 0;
      let any = false;
      for (const child of group) {
        if (child.global_id === parent.global_id) continue;
        const ca = areas.get(child.global_id) ?? 0;
        if (ca <= AREA_EPS || ca >= pa * CHILD_AREA_RATIO_MAX) continue;
        if (!contained(child, parent)) continue;
        any = true;
        covered += ca;
        if (covered / pa >= PARENT_COVERAGE_MIN) {
          any = false;
          break;
        }
      }
      if (any) parents.add(parent.global_id);
    }
  }
  return parents;
}
