/**
 * Distance overlay: a metre grid measures the walk, overlapping circles paint it.
 *
 * Each walkable cell is the grid distance (metres) through that room to the
 * cheapest door or stair, plus that opening's already-computed distance to a
 * building exit. An 8-connected Dijkstra stays inside the polygon, so an
 * L-shaped room walks around the corner instead of cutting across the void.
 *
 * The picture is not those cells. A rotated plan makes an axis-aligned grid
 * look like a staircase, and any cell whose centre falls outside the outline
 * stays empty. Instead we drop a circle on every point that is actually
 * inside the room (about one per metre) and let those circles blur together.
 * The floorplan clips the field to the room polygon.
 *
 * Unreachable rooms are left out of the circles; the plan paints them flat.
 * Blocked rooms are left out. Furniture is not consulted here â€” desks are
 * drawn on top of the colour later.
 *
 * Same simplification as the evacuation search itself: straight steps on this
 * grid, not around desks. Furniture-aware A* across a whole floor is what
 * made the evacuation pass fail to finish.
 */

import { MinHeap, pointInSpace } from "@/lib/geometric-path";

export const DISTANCE_CELL_M = 1;
/** Soften 1 m steps on the measurement grid. The paint blur is the circles. */
const BLUR_SIGMA_M = 1.4;
/** How far apart the painted circles sit. Fine enough to hit a rotated room. */
const CIRCLE_STEP_M = 1;
/** Radius passed to the Gaussian painter so neighbouring circles overlap. */
export const DISTANCE_CIRCLE_RADIUS_M = 2.4;

const N8: readonly (readonly [number, number, number])[] = [
  [1, 0, 1],
  [-1, 0, 1],
  [0, 1, 1],
  [0, -1, 1],
  [1, 1, Math.SQRT2],
  [1, -1, Math.SQRT2],
  [-1, 1, Math.SQRT2],
  [-1, -1, Math.SQRT2],
];

export type DistanceGridPoint = { x: number; y: number };

export type DistanceGridRegion = {
  spaceId: string;
  polygon: DistanceGridPoint[];
  holes?: DistanceGridPoint[][];
};

export type DistanceGridOpening = {
  x: number;
  y: number;
  /** Metres from this door/stair to the nearest building exit, along the portal graph. */
  metresToExit: number;
  spaceIds: string[];
};

export type DistanceCircle = { x: number; y: number; metres: number };

export type DistanceHeatGrid = {
  bounds: { minX: number; minY: number; maxX: number; maxY: number };
  /** Grid distance (metres, before the blur) at the cell nearest each room's vertex centroid. */
  sampleMetres: Map<string, number>;
  cellM: number;
  cellWidth: number;
  cellHeight: number;
  /** Post-blur metres on the 1 m grid. NaN = empty or unreachable. */
  cellMetres: Float32Array;
  /**
   * Points inside each reachable room, about one per metre. `metres` is the
   * grid distance (straight to the nearest opening when the room was too
   * thin for a cell centre to land inside). The painter turns these into
   * overlapping circles.
   */
  circles: DistanceCircle[];
};

function polygonBounds(polygon: DistanceGridPoint[]): {
  minX: number;
  minY: number;
  maxX: number;
  maxY: number;
} {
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
  return { minX, minY, maxX, maxY };
}

function shoelaceArea(polygon: DistanceGridPoint[]): number {
  let sum = 0;
  for (let i = 0; i < polygon.length; i++) {
    const a = polygon[i]!;
    const b = polygon[(i + 1) % polygon.length]!;
    sum += a.x * b.y - b.x * a.y;
  }
  return Math.abs(sum) / 2;
}

function centroid(polygon: DistanceGridPoint[]): DistanceGridPoint {
  let x = 0;
  let y = 0;
  for (const p of polygon) {
    x += p.x;
    y += p.y;
  }
  const n = Math.max(polygon.length, 1);
  return { x: x / n, y: y / n };
}

export function buildDistanceHeatGrid(
  regions: DistanceGridRegion[],
  openings: DistanceGridOpening[],
  opts: {
    unreachableSpaceIds?: ReadonlySet<string>;
    blockedSpaceIds?: ReadonlySet<string>;
  } = {},
): DistanceHeatGrid | null {
  // Smallest first: where a parent space still overlaps its rooms, the room
  // keeps its own cells instead of the parent swallowing them.
  const active = regions
    .filter((r) => r.polygon.length >= 3 && !opts.blockedSpaceIds?.has(r.spaceId))
    .map((r) => ({ r, area: shoelaceArea(r.polygon) }))
    .sort((a, b) => a.area - b.area)
    .map(({ r }) => r);
  if (active.length === 0) return null;

  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const r of active) {
    const b = polygonBounds(r.polygon);
    if (b.minX < minX) minX = b.minX;
    if (b.minY < minY) minY = b.minY;
    if (b.maxX > maxX) maxX = b.maxX;
    if (b.maxY > maxY) maxY = b.maxY;
  }
  if (!Number.isFinite(minX) || maxX - minX < 1e-3 || maxY - minY < 1e-3) return null;

  const cell = DISTANCE_CELL_M;
  const gridW = Math.max(1, Math.ceil((maxX - minX) / cell));
  const gridH = Math.max(1, Math.ceil((maxY - minY) / cell));
  const bounds = { minX, minY, maxX: minX + gridW * cell, maxY: minY + gridH * cell };

  const roomOf = new Int16Array(gridW * gridH);
  roomOf.fill(-1);
  const cellsByRoom: number[][] = active.map(() => []);

  const claim = (idx: number, room: number) => {
    if (roomOf[idx] !== -1) return;
    roomOf[idx] = room;
    cellsByRoom[room]!.push(idx);
  };

  const centerOf = (idx: number): DistanceGridPoint => {
    const ix = idx % gridW;
    const iy = (idx / gridW) | 0;
    return { x: minX + (ix + 0.5) * cell, y: minY + (iy + 0.5) * cell };
  };

  for (let r = 0; r < active.length; r++) {
    const region = active[r]!;
    const b = polygonBounds(region.polygon);
    const x0 = Math.max(0, Math.floor((b.minX - minX) / cell));
    const y0 = Math.max(0, Math.floor((b.minY - minY) / cell));
    const x1 = Math.min(gridW - 1, Math.floor((b.maxX - minX) / cell));
    const y1 = Math.min(gridH - 1, Math.floor((b.maxY - minY) / cell));
    for (let iy = y0; iy <= y1; iy++) {
      for (let ix = x0; ix <= x1; ix++) {
        const cx = minX + (ix + 0.5) * cell;
        const cy = minY + (iy + 0.5) * cell;
        // Centre only. A cell whose centre sits outside an L can still clip
        // both arms and would let the walk cut the corner.
        if (pointInSpace(cx, cy, region.polygon, region.holes)) claim(iy * gridW + ix, r);
      }
    }
    if (cellsByRoom[r]!.length > 0) continue;
    const step = cell / 4;
    for (let y = b.minY; y <= b.maxY; y += step) {
      for (let x = b.minX; x <= b.maxX; x += step) {
        if (!pointInSpace(x, y, region.polygon, region.holes)) continue;
        const ix = Math.min(gridW - 1, Math.max(0, Math.floor((x - minX) / cell)));
        const iy = Math.min(gridH - 1, Math.max(0, Math.floor((y - minY) / cell)));
        claim(iy * gridW + ix, r);
      }
    }
  }

  const openingsByRoom: DistanceGridOpening[][] = active.map(() => []);
  const roomIndex = new Map(active.map((region, i) => [region.spaceId, i]));
  for (const opening of openings) {
    if (!Number.isFinite(opening.metresToExit)) continue;
    for (const id of opening.spaceIds) {
      const idx = roomIndex.get(id);
      if (idx == null) continue;
      openingsByRoom[idx]!.push(opening);
    }
  }

  const cellMetres = new Float32Array(gridW * gridH);
  cellMetres.fill(NaN);
  const unreachableRoom = new Uint8Array(active.length);
  const unreachableIds = opts.unreachableSpaceIds;

  for (let r = 0; r < active.length; r++) {
    const cells = cellsByRoom[r]!;
    const roomOpenings = openingsByRoom[r]!;
    if (cells.length === 0) continue;
    if (unreachableIds?.has(active[r]!.spaceId) || roomOpenings.length === 0) {
      unreachableRoom[r] = 1;
      continue;
    }

    const heap = new MinHeap<{ idx: number; g: number }>((a, b) => a.g < b.g);
    for (const opening of roomOpenings) {
      let bestIdx = -1;
      let bestD = Infinity;
      for (const idx of cells) {
        const c = centerOf(idx);
        const d = Math.hypot(c.x - opening.x, c.y - opening.y);
        if (d < bestD) {
          bestD = d;
          bestIdx = idx;
        }
      }
      if (bestIdx < 0) continue;
      const cost = opening.metresToExit + bestD;
      if (cost < (cellMetres[bestIdx] ?? Infinity) || !Number.isFinite(cellMetres[bestIdx]!)) {
        cellMetres[bestIdx] = cost;
        heap.push({ idx: bestIdx, g: cost });
      }
    }

    while (heap.size) {
      const cur = heap.pop()!;
      if (cur.g > (cellMetres[cur.idx] ?? Infinity) + 1e-6) continue;
      const ix = cur.idx % gridW;
      const iy = (cur.idx / gridW) | 0;
      for (const [dx, dy, step] of N8) {
        const nx = ix + dx;
        const ny = iy + dy;
        if (nx < 0 || ny < 0 || nx >= gridW || ny >= gridH) continue;
        const nidx = ny * gridW + nx;
        if (roomOf[nidx] !== r) continue;
        const next = cur.g + step * cell;
        if (Number.isFinite(cellMetres[nidx]!) && next >= cellMetres[nidx]! - 1e-9) continue;
        cellMetres[nidx] = next;
        heap.push({ idx: nidx, g: next });
      }
    }

    let reachedMax = 0;
    let anyReached = false;
    for (const idx of cells) {
      const v = cellMetres[idx]!;
      if (!Number.isFinite(v)) continue;
      anyReached = true;
      if (v > reachedMax) reachedMax = v;
    }
    if (!anyReached) {
      unreachableRoom[r] = 1;
      continue;
    }
    for (const idx of cells) {
      if (!Number.isFinite(cellMetres[idx]!)) cellMetres[idx] = reachedMax;
    }
  }

  const sampleMetres = new Map<string, number>();
  for (let r = 0; r < active.length; r++) {
    if (unreachableRoom[r]) continue;
    const c = centroid(active[r]!.polygon);
    let best = Infinity;
    let metres = NaN;
    for (const idx of cellsByRoom[r]!) {
      const v = cellMetres[idx]!;
      if (!Number.isFinite(v)) continue;
      const p = centerOf(idx);
      const d = Math.hypot(p.x - c.x, p.y - c.y);
      if (d < best) {
        best = d;
        metres = v;
      }
    }
    if (Number.isFinite(metres)) sampleMetres.set(active[r]!.spaceId, metres);
  }

  const measured = cellMetres;
  const circles = collectCircles(
    active,
    unreachableRoom,
    openingsByRoom,
    measured,
    roomOf,
    gridW,
    gridH,
    minX,
    minY,
    cell,
  );

  const blurred = blurWithinRoom(measured, roomOf, gridW, gridH, unreachableRoom, BLUR_SIGMA_M / cell);

  return {
    bounds,
    sampleMetres,
    cellM: cell,
    cellWidth: gridW,
    cellHeight: gridH,
    cellMetres: blurred,
    circles,
  };
}

/** Points that lie inside the room, so a rotated outline still gets a full set of circles. */
function collectCircles(
  active: DistanceGridRegion[],
  unreachableRoom: Uint8Array,
  openingsByRoom: DistanceGridOpening[][],
  metres: Float32Array,
  roomOf: Int16Array,
  gridW: number,
  gridH: number,
  minX: number,
  minY: number,
  cell: number,
): DistanceCircle[] {
  const circles: DistanceCircle[] = [];
  const distanceAt = (x: number, y: number, room: number): number => {
    const ix = Math.min(gridW - 1, Math.max(0, Math.floor((x - minX) / cell)));
    const iy = Math.min(gridH - 1, Math.max(0, Math.floor((y - minY) / cell)));
    const idx = iy * gridW + ix;
    if (roomOf[idx] === room && Number.isFinite(metres[idx]!)) return metres[idx]!;
    let bestD = Infinity;
    let bestM = NaN;
    const reach = 3;
    for (let dy = -reach; dy <= reach; dy++) {
      const ny = iy + dy;
      if (ny < 0 || ny >= gridH) continue;
      for (let dx = -reach; dx <= reach; dx++) {
        const nx = ix + dx;
        if (nx < 0 || nx >= gridW) continue;
        const nidx = ny * gridW + nx;
        if (roomOf[nidx] !== room) continue;
        const v = metres[nidx]!;
        if (!Number.isFinite(v)) continue;
        const cx = minX + (nx + 0.5) * cell;
        const cy = minY + (ny + 0.5) * cell;
        const d = Math.hypot(cx - x, cy - y);
        if (d < bestD) {
          bestD = d;
          bestM = v;
        }
      }
    }
    if (Number.isFinite(bestM)) return bestM;
    let bestOpen = Infinity;
    for (const opening of openingsByRoom[room] ?? []) {
      const total = opening.metresToExit + Math.hypot(opening.x - x, opening.y - y);
      if (total < bestOpen) bestOpen = total;
    }
    return bestOpen;
  };

  const boundsOf = active.map((r) => polygonBounds(r.polygon));
  // `active` is smallest first, so an earlier room containing the point is
  // a room inside this one â€” that room paints there, not its parent.
  const insideSmaller = (x: number, y: number, room: number): boolean => {
    for (let k = 0; k < room; k++) {
      const b = boundsOf[k]!;
      if (x < b.minX || x > b.maxX || y < b.minY || y > b.maxY) continue;
      if (pointInSpace(x, y, active[k]!.polygon, active[k]!.holes)) return true;
    }
    return false;
  };

  const scatter = (room: number, step: number) => {
    const region = active[room]!;
    const b = boundsOf[room]!;
    let n = 0;
    for (let y = b.minY + step * 0.5; y < b.maxY; y += step) {
      for (let x = b.minX + step * 0.5; x < b.maxX; x += step) {
        if (!pointInSpace(x, y, region.polygon, region.holes)) continue;
        if (insideSmaller(x, y, room)) continue;
        const m = distanceAt(x, y, room);
        if (!Number.isFinite(m)) continue;
        circles.push({ x, y, metres: m });
        n++;
      }
    }
    return n;
  };

  for (let r = 0; r < active.length; r++) {
    if (unreachableRoom[r]) continue;
    if (scatter(r, CIRCLE_STEP_M) > 0) continue;
    scatter(r, CIRCLE_STEP_M * 0.4);
  }
  return circles;
}

/**
 * Longest painted walk in the building. Green stays 0 m on every floor;
 * red is this number, so a floor with no exit of its own stays green when
 * the trip downstairs is short compared with the farthest room anywhere.
 */
export function maxBuildingWalkMetres(
  storeys: readonly {
    regions: DistanceGridRegion[];
    openings: DistanceGridOpening[];
  }[],
  opts: {
    unreachableSpaceIds?: ReadonlySet<string>;
    blockedSpaceIds?: ReadonlySet<string>;
  } = {},
): number {
  let maxM = 0;
  for (const storey of storeys) {
    const grid = buildDistanceHeatGrid(storey.regions, storey.openings, opts);
    if (!grid) continue;
    for (const circle of grid.circles) {
      if (circle.metres > maxM) maxM = circle.metres;
    }
  }
  return maxM;
}

function blurWithinRoom(
  metres: Float32Array,
  roomOf: Int16Array,
  w: number,
  h: number,
  unreachableRoom: Uint8Array,
  sigmaCells: number,
): Float32Array {
  const out = new Float32Array(metres.length);
  out.fill(NaN);
  const radius = Math.max(1, Math.ceil(sigmaCells * 2.5));
  const twoSigmaSq = 2 * sigmaCells * sigmaCells;
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const idx = y * w + x;
      const room = roomOf[idx]!;
      if (room < 0 || unreachableRoom[room]) continue;
      if (!Number.isFinite(metres[idx]!)) continue;
      let acc = 0;
      let wsum = 0;
      for (let dy = -radius; dy <= radius; dy++) {
        const ny = y + dy;
        if (ny < 0 || ny >= h) continue;
        for (let dx = -radius; dx <= radius; dx++) {
          const nx = x + dx;
          if (nx < 0 || nx >= w) continue;
          const nidx = ny * w + nx;
          if (roomOf[nidx] !== room) continue;
          const v = metres[nidx]!;
          if (!Number.isFinite(v)) continue;
          const weight = Math.exp(-(dx * dx + dy * dy) / twoSigmaSq);
          acc += weight * v;
          wsum += weight;
        }
      }
      if (wsum > 0) out[idx] = acc / wsum;
    }
  }
  return out;
}
