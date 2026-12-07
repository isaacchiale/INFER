import { memo, useId, useMemo, type ReactNode } from "react";
import { buildDoorGlyph } from "@/lib/door-symbol";
import { buildDistanceHeatGrid, DISTANCE_CIRCLE_RADIUS_M } from "@/lib/distance-heat-grid";
import { renderEvacuationHeatTextureDataUrl, type HeatSample } from "@/lib/evacuation-heat-texture";
import { cornerPolyline, portalCircleRadius, smoothPolylinePathD, type Point2 } from "@/lib/floorplan-camera";
import type {
  DoorPortal,
  FurnitureFootprint,
  SpaceFootprint,
  StairFootprint,
  WallFootprint,
} from "@/types/footprints";
import type { EvacuationLoadResult, NavmeshPortal, NavmeshRegion, StoreyNavmesh } from "@/lib/navmesh";

/**
 * Navmesh portal kind colours — Okabe–Ito roles via `styles.css` tokens.
 * Blue is reserved for routes; IFC doors are orange; space heal is green.
 */
export const PORTAL_COLORS = {
  door: "var(--portal-door)", // muted amber — IFC door
  doorHeal: "var(--portal-door-heal)", // pink — door heal
  spacePortal: "var(--portal-space)", // green — space heal
  exit: "var(--hazard)", // red — same "danger" token the rest of the app uses
  blocked: "var(--portal-blocked)", // gray
} as const;

/**
 * Sequential heat scale for the evacuation-load overlay — the familiar
 * traffic-light progression (green -> yellow/orange -> red -> a genuinely
 * dark red), not a single hue varying only in lightness/chroma. A one-hue
 * scale was tried first specifically to dodge the classic red/green
 * colorblind-confusable pair (see PORTAL_COLORS' comment for that pair
 * elsewhere in this file) and to avoid green misleadingly reading as
 * "safe" on a scale with no safe state — but in practice, shades of one
 * color were too hard to tell apart at a glance, which defeats the point
 * of a heatmap. Reverted to multi-hue; the CVD risk is mitigated by every
 * stop also changing lightness (not hue alone) and by the exact
 * distance/load number always being one hover or one look at the "Worst
 * bottlenecks" panel away, never color-only. --warning and --hazard are
 * reused directly (not duplicated) as the middle/high anchors, so this
 * scale's meaning always matches those tokens' meaning elsewhere in the
 * app.
 */
const EVACUATION_HEAT_STOPS: [number, string][] = [
  [0, "var(--evac-heat-low)"],
  [0.33, "var(--warning)"],
  [0.66, "var(--hazard)"],
  [1, "var(--evac-heat-max)"],
];

export function evacuationHeatColor(t: number): string {
  const clamped = Math.max(0, Math.min(1, t));
  let lo = EVACUATION_HEAT_STOPS[0]!;
  let hi = EVACUATION_HEAT_STOPS[EVACUATION_HEAT_STOPS.length - 1]!;
  for (let i = 0; i < EVACUATION_HEAT_STOPS.length - 1; i++) {
    const a = EVACUATION_HEAT_STOPS[i]!;
    const b = EVACUATION_HEAT_STOPS[i + 1]!;
    if (clamped >= a[0] && clamped <= b[0]) {
      lo = a;
      hi = b;
      break;
    }
  }
  const span = hi[0] - lo[0] || 1;
  const localT = (clamped - lo[0]) / span;
  const hiPct = Math.round(localT * 100);
  // Native browser-side OKLCH blend between the two active token stops —
  // no manual RGB math, and it stays in sync if either token is retuned.
  return `color-mix(in oklch, ${hi[1]} ${hiPct}%, ${lo[1]})`;
}

/** Fixed regardless of theme, like doors' amber — furniture obstacles need
 * to read distinctly from both wall poché shades (light and dark). */
const FURNITURE_FILL = "var(--furniture-fill)"; // cream
const FURNITURE_STROKE = "var(--furniture-stroke)"; // tan edge

/** Typical tread depth (metres) — world-space, same units as the footprint geometry. */
const STAIR_TREAD_SPACING_M = 0.28;

export type FloorplanPalette = {
  wall: string;
  wallStroke: string;
  label: string;
  canvasBg: string;
};

export type PlanLayer =
  | "spaces"
  | "walls"
  | "doors"
  | "stairs"
  | "furniture"
  | "route"
  | "labels";

function polygonPathD(polygon: Point2[]): string {
  return polygon.map((p, i) => `${i === 0 ? "M" : "L"}${p.x} ${p.y}`).join(" ") + " Z";
}

/** Exterior + holes as one SVG path (evenodd voids). */
function spacePathD(exterior: Point2[], holes?: Point2[][]): string {
  let d = polygonPathD(exterior);
  for (const hole of holes ?? []) {
    if (hole.length >= 3) d += " " + polygonPathD(hole);
  }
  return d;
}

/** Space clip / outline — IFC holes only. Walls are erased inside the clip, not evenodd-holed. */
function regionSpacePathD(region: NavmeshRegion): string {
  return spacePathD(region.polygon, region.holes);
}

/** Desk + sibling solids (screens) + holes, evenodd so the chair well stays empty. */
function furniturePathD(item: FurnitureFootprint): string {
  let d = spacePathD(item.polygon, item.holes);
  for (const part of item.parts ?? []) {
    if (part.length >= 3) d += " " + polygonPathD(part);
  }
  return d;
}

function polygonBounds(polygon: Point2[]): { minX: number; minY: number; maxX: number; maxY: number } {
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

/** Pull a wall-sitting exit sample into its room so the Gaussian isn't
 *  almost entirely clipped away (clipPath is the room polygon; IFC exit
 *  points sit on the exterior edge). */
function insetTowardRegion(
  point: Point2,
  spaceId: string | null | undefined,
  regions: NavmeshRegion[],
  inset: number,
): Point2 {
  if (!spaceId || inset <= 0) return point;
  const region = regions.find((r) => r.spaceId === spaceId);
  if (!region) return point;
  const c = polygonCentroid(region.polygon);
  const dx = c.x - point.x;
  const dy = c.y - point.y;
  const len = Math.hypot(dx, dy);
  if (len < 1e-6) return point;
  const t = Math.min(inset, len * 0.4);
  return { x: point.x + (dx / len) * t, y: point.y + (dy / len) * t };
}

function polygonCentroid(polygon: Point2[]): Point2 {
  let x = 0;
  let y = 0;
  for (const p of polygon) {
    x += p.x;
    y += p.y;
  }
  const n = Math.max(polygon.length, 1);
  return { x: x / n, y: y / n };
}

/** Shoelace area — a rough size estimate for the evacuation heatmap's blob
 * radius (see evacuationHeatTexture below), not a measurement anyone reads
 * directly, so holes/precision don't matter here the way they would for
 * the real footprint pipeline. */
function polygonAreaForBlobSizing(polygon: Point2[]): number {
  if (polygon.length < 3) return 0;
  let sum = 0;
  for (let i = 0; i < polygon.length; i++) {
    const a = polygon[i]!;
    const b = polygon[(i + 1) % polygon.length]!;
    sum += a.x * b.y - b.x * a.y;
  }
  return Math.abs(sum) / 2;
}

/** Scale a polygon about its own centroid — used to pad a door's thin hull
 * so it fully erases the wall stroke it's meant to punch a gap through. */
function scalePolygon(polygon: Point2[], factor: number): Point2[] {
  const c = polygonCentroid(polygon);
  return polygon.map((p) => ({
    x: c.x + (p.x - c.x) * factor,
    y: c.y + (p.y - c.y) * factor,
  }));
}

/**
 * Evenly-spaced tread lines across a stair's plan footprint, perpendicular
 * to its longer (run) axis — the standard plan symbol, approximated from
 * the footprint's own geometry since there's no per-tread data to draw from.
 *
 * Uses the polygon's principal axes (not an axis-aligned bbox) so a rotated
 * stair gets treads across its true run. Callers should still clip to the
 * polygon: the OBB can slightly overshoot a non-rectangular footprint.
 */
function stairTreadLinesD(polygon: Point2[], treadSpacing: number): string {
  if (polygon.length < 3) return "";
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
  // Largest-eigenvalue eigenvector of the 2×2 covariance — major (run) axis.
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
  // Minor (across-tread) axis.
  const vx = -uy;
  const vy = ux;

  let uMin = Infinity;
  let uMax = -Infinity;
  let vMin = Infinity;
  let vMax = -Infinity;
  for (const p of polygon) {
    const dx = p.x - cx;
    const dy = p.y - cy;
    const u = dx * ux + dy * uy;
    const v = dx * vx + dy * vy;
    uMin = Math.min(uMin, u);
    uMax = Math.max(uMax, u);
    vMin = Math.min(vMin, v);
    vMax = Math.max(vMax, v);
  }
  const run = uMax - uMin;
  const across = vMax - vMin;
  if (run < 1e-6 || across < 1e-6) return "";

  const segments: string[] = [];
  // Treads run perpendicular to the longer axis (along the flight).
  if (run >= across) {
    const count = Math.max(2, Math.round(run / treadSpacing));
    for (let i = 1; i < count; i++) {
      const u = uMin + (run * i) / count;
      const x0 = cx + ux * u + vx * vMin;
      const y0 = cy + uy * u + vy * vMin;
      const x1 = cx + ux * u + vx * vMax;
      const y1 = cy + uy * u + vy * vMax;
      segments.push(`M${x0} ${y0} L${x1} ${y1}`);
    }
  } else {
    const count = Math.max(2, Math.round(across / treadSpacing));
    for (let i = 1; i < count; i++) {
      const v = vMin + (across * i) / count;
      const x0 = cx + ux * uMin + vx * v;
      const y0 = cy + uy * uMin + vy * v;
      const x1 = cx + ux * uMax + vx * v;
      const y1 = cy + uy * uMax + vy * v;
      segments.push(`M${x0} ${y0} L${x1} ${y1}`);
    }
  }
  return segments.join(" ");
}

/**
 * Google-Maps-style location pin (tip at 0,0; body in −Y for screen-up after
 * counter-flip). Classic teardrop + white disc.
 */
function mapPinPath(scale: number): string {
  const s = scale;
  // Tip → bulb: cubic teardrop matching Material / Maps proportions.
  return [
    `M 0 0`,
    `C ${-0.28 * s} ${-0.42 * s} ${-0.52 * s} ${-0.95 * s} ${-0.52 * s} ${-1.35 * s}`,
    `C ${-0.52 * s} ${-1.72 * s} ${-0.29 * s} ${-2.0 * s} 0 ${-2.0 * s}`,
    `C ${0.29 * s} ${-2.0 * s} ${0.52 * s} ${-1.72 * s} ${0.52 * s} ${-1.35 * s}`,
    `C ${0.52 * s} ${-0.95 * s} ${0.28 * s} ${-0.42 * s} 0 0`,
    `Z`,
  ].join(" ");
}

export function MapPin({
  x,
  y,
  scale,
  strokeW,
  label,
  color = "var(--route-normal)",
}: {
  x: number;
  y: number;
  scale: number;
  strokeW: number;
  label: string;
  color?: string;
}) {
  const discY = -scale * 1.35;
  const discR = scale * 0.28;
  // Outer translate stays in world XY; inner scale is rewritten by applyCameraDom
  // to 1/zoom (and Y-flip) so the pin stays constant on screen while zooming.
  return (
    <g transform={`translate(${x} ${y})`} className="infer-screen-fixed">
      <g className="infer-screen-fixed-scale" data-yflip="1" transform="scale(1,-1)">
        <ellipse
          cx={0}
          cy={scale * 0.06}
          rx={scale * 0.22}
          ry={scale * 0.08}
          fill="rgba(15,23,42,0.28)"
        />
        <path
          d={mapPinPath(scale)}
          fill={color}
          stroke="#ffffff"
          strokeWidth={strokeW}
          strokeLinejoin="round"
        >
          <title>{label}</title>
        </path>
        <circle cx={0} cy={discY} r={discR} fill="#ffffff" />
        <circle cx={0} cy={discY} r={discR * 0.45} fill={color} />
      </g>
    </g>
  );
}

function StairOverlays({
  stairs,
  selectedStairIds,
  focusedElementId,
  roomStroke,
  selectedStroke,
}: {
  stairs: StairFootprint[];
  selectedStairIds: ReadonlySet<string>;
  focusedElementId: string | null;
  roomStroke: number;
  selectedStroke: number;
}) {
  const stairClipPrefix = `stair-tread-clip-${useId().replace(/[^a-zA-Z0-9-]/g, "")}`;
  return (
    <>
      {stairs.map((s) => {
        const clipId = `${stairClipPrefix}-${s.global_id}`;
        const selected = selectedStairIds.has(s.global_id);
        const focused = focusedElementId === `stair:${s.global_id}`;
        const sw = selected ? selectedStroke * (focused ? 2.2 : 1) : roomStroke * 1.4;
        return (
          <g key={`stair:${s.global_id}`}>
            <defs>
              <clipPath id={clipId}>
                <path d={polygonPathD(s.polygon)} />
              </clipPath>
            </defs>
            <path
              d={polygonPathD(s.polygon)}
              fill={
                selected
                  ? `color-mix(in oklch, var(--selection) ${focused ? 70 : 22}%, transparent)`
                  : "none"
              }
              stroke={selected ? "var(--selection)" : "var(--stair-glyph)"}
              strokeWidth={sw}
              className={focused ? "selection-glow" : undefined}
            >
              <title>{s.name ? `Stair: ${s.name}` : "Stair"}</title>
            </path>
            <path
              d={stairTreadLinesD(s.polygon, STAIR_TREAD_SPACING_M)}
              fill="none"
              stroke={selected ? "var(--selection)" : "var(--stair-glyph)"}
              strokeWidth={roomStroke * 0.8}
              clipPath={`url(#${clipId})`}
              className="pointer-events-none"
            />
          </g>
        );
      })}
    </>
  );
}

const StairOverlaysMemo = memo(StairOverlays);

/**
 * Dashed mark for rooms and stairs that were removed. Only those shapes are
 * created, so a one-room removal does not rebuild walls, furniture, or the
 * other rooms.
 */
const ExcludedMarks = memo(function ExcludedMarks({
  spaces,
  stairs,
  excludedNodeIds,
  roomStroke,
  showSpaces,
  showStairs,
}: {
  spaces: SpaceFootprint[];
  stairs: StairFootprint[];
  excludedNodeIds: ReadonlySet<string>;
  roomStroke: number;
  showSpaces: boolean;
  showStairs: boolean;
}) {
  if (excludedNodeIds.size === 0) return null;
  const marks: ReactNode[] = [];
  if (showSpaces) {
    for (const s of spaces) {
      if (!excludedNodeIds.has(`space:${s.global_id}`)) continue;
      marks.push(
        <path
          key={`ex:${s.global_id}`}
          d={spacePathD(s.polygon, s.holes)}
          fill="rgba(148,163,184,0.12)"
          fillRule="evenodd"
          stroke="#64748b"
          strokeWidth={roomStroke}
          strokeDasharray={`${roomStroke * 3} ${roomStroke * 2}`}
          opacity={0.6}
          className="pointer-events-none"
        >
          <title>{(s.name || s.global_id) + " (excluded — right-click to restore)"}</title>
        </path>,
      );
    }
  }
  if (showStairs) {
    for (const s of stairs) {
      if (!excludedNodeIds.has(`stair:${s.global_id}`)) continue;
      const sw = roomStroke * 1.4;
      marks.push(
        <path
          key={`ex-stair:${s.global_id}`}
          d={polygonPathD(s.polygon)}
          fill="none"
          stroke="var(--stair-glyph)"
          strokeWidth={sw}
          strokeDasharray={`${sw * 3} ${sw * 2}`}
          opacity={0.6}
          className="pointer-events-none"
        >
          <title>
            {(s.name ? `Stair: ${s.name}` : "Stair") + " (removed — restore from Control)"}
          </title>
        </path>,
      );
    }
  }
  return marks.length ? <>{marks}</> : null;
});

const PlanFurniture = memo(function PlanFurniture({
  furniture,
  roomStroke,
  passive,
}: {
  furniture: FurnitureFootprint[];
  roomStroke: number;
  passive?: boolean;
}) {
  return (
    <>
      {furniture.map((item) => (
        <path
          key={`furniture:${item.global_id}`}
          d={furniturePathD(item)}
          fill={FURNITURE_FILL}
          fillOpacity={0.55}
          fillRule="evenodd"
          stroke={FURNITURE_STROKE}
          strokeWidth={roomStroke}
          className={passive ? "pointer-events-none" : undefined}
        >
          <title>{item.name ? `Furniture: ${item.name}` : "Furniture"}</title>
        </path>
      ))}
    </>
  );
});

/**
 * Walls, rooms, stairs, furniture, and doors. Exclusion is not a prop: a
 * removal must not rebuild this drawing. {@link ExcludedMarks} paints the dash.
 */
const IfcSceneLayers = memo(function IfcSceneLayers({
  layers,
  walls,
  furniture,
  spaces,
  doors,
  palette,
  roomStroke,
  markerBase,
  doorR,
  doorGlyphStroke,
}: {
  layers: Record<PlanLayer, boolean>;
  walls: WallFootprint[];
  furniture: FurnitureFootprint[];
  spaces: SpaceFootprint[];
  doors: DoorPortal[];
  palette: FloorplanPalette;
  roomStroke: number;
  markerBase: number;
  doorR: number;
  doorGlyphStroke: number;
}) {
  return (
    <>
      {layers.walls
        ? walls.map((w) => (
            <path
              key={`wall:${w.global_id}`}
              d={polygonPathD(w.polygon)}
              fill={palette.wall}
              stroke={palette.wallStroke}
              strokeWidth={roomStroke}
            >
              <title>{w.name ? `Wall: ${w.name}` : "Wall"}</title>
            </path>
          ))
        : null}
      {layers.walls && layers.doors
        ? doors.map((d) => {
            // Punches a visual gap in the wall poché at each door
            // opening — walls are a convex hull with no real
            // subtraction, so this just paints the canvas colour back
            // over the wall line where the doorway actually is.
            if (!d.polygon || d.polygon.length < 3) return null;
            return (
              <path
                key={`wallgap:${d.global_id}`}
                d={polygonPathD(scalePolygon(d.polygon, 1.6))}
                fill={palette.canvasBg}
                stroke="none"
              />
            );
          })
        : null}
      {layers.spaces
        ? spaces.map((s) => {
            const c = polygonCentroid(s.polygon);
            return (
              <g key={s.global_id}>
                <path
                  d={spacePathD(s.polygon, s.holes)}
                  fill="rgba(148,163,184,0.35)"
                  fillRule="evenodd"
                  stroke="#64748b"
                  strokeWidth={roomStroke}
                >
                  <title>{s.name || s.global_id}</title>
                </path>
                {layers.labels && s.name ? (
                  <g transform={`translate(${c.x} ${c.y})`}>
                    <text
                      transform="scale(1,-1)"
                      textAnchor="middle"
                      dominantBaseline="middle"
                      fontSize={markerBase * 0.013}
                      fill={palette.label}
                      opacity={0.85}
                      className="pointer-events-none select-none"
                    >
                      {s.name}
                    </text>
                  </g>
                ) : null}
              </g>
            );
          })
        : null}
      {layers.furniture ? <PlanFurniture furniture={furniture} roomStroke={roomStroke} /> : null}
      {layers.doors
        ? doors.map((d) => {
            const glyph =
              d.segment.length === 2 && d.normal
                ? buildDoorGlyph([d.segment[0]!, d.segment[1]!], d.normal, d.operation_type)
                : null;
            if (glyph) {
              return (
                <g key={d.global_id}>
                  {glyph.arcs.map((arc, i) => (
                    <path
                      key={`arc:${i}`}
                      d={arc}
                      fill="none"
                      stroke="var(--door-glyph)"
                      strokeWidth={doorGlyphStroke}
                      strokeDasharray={`${markerBase * 0.0025} ${markerBase * 0.002}`}
                    />
                  ))}
                  {glyph.leaves.map((leaf, i) => (
                    <path
                      key={`leaf:${i}`}
                      d={leaf}
                      fill="none"
                      stroke="var(--door-glyph)"
                      strokeWidth={doorGlyphStroke}
                      strokeLinecap="round"
                    />
                  ))}
                  <title>{(d.name || d.global_id) + ` (${glyph.kind.replace("_", " ")})`}</title>
                </g>
              );
            }
            const poly = d.polygon && d.polygon.length >= 3 ? d.polygon : null;
            if (poly) {
              const dPath =
                poly.map((p, i) => `${i === 0 ? "M" : "L"}${p.x} ${p.y}`).join(" ") + " Z";
              return (
                <path
                  key={d.global_id}
                  d={dPath}
                  fill="var(--door-glyph)"
                  fillOpacity={0.85}
                  stroke="none"
                >
                  <title>{d.name || d.global_id}</title>
                </path>
              );
            }
            if (!d.point) return null;
            return (
              <circle
                key={d.global_id}
                cx={d.point.x}
                cy={d.point.y}
                r={doorR}
                fill="var(--door-glyph)"
                stroke="none"
              >
                <title>{d.name || d.global_id}</title>
              </circle>
            );
          })
        : null}
    </>
  );
});

export type FloorplanSvgLayersProps = {
  planDisplayMode: "ifc" | "navmesh";
  layers: Record<PlanLayer, boolean>;
  walls: WallFootprint[];
  furniture: FurnitureFootprint[];
  spaces: SpaceFootprint[];
  /** Node ids ("space:<gid>", "door:<gid>", ...) currently excluded from the model. */
  excludedNodeIds: ReadonlySet<string>;
  stairs: StairFootprint[];
  doors: DoorPortal[];
  storeyNavmesh: StoreyNavmesh | null;
  pathPoints: Point2[];
  navmeshStart: Point2 | null;
  navmeshEnd: Point2 | null;
  isExitRoute: boolean;
  blockedPortalIds: ReadonlySet<string>;
  blockedSpaceIds: ReadonlySet<string>;
  /** Which heat to paint. `traffic` is door/stair load. `distance` is room distance to the nearest exit. Null leaves the normal navmesh look. Never both. */
  evacuationHeat?: "traffic" | "distance" | null;
  /** Door/stair traffic numbers and room distances. Heat is chosen by `evacuationHeat`. */
  evacuationLoad?: EvacuationLoadResult | null;
  /**
   * Metres that paint as red. 0 m is always green. This is the longest walk
   * in the building; when it is missing, the floor falls back to its own longest walk.
   */
  distanceScaleMetres?: number;
  doorsByGlobalId: Map<string, DoorPortal>;
  palette: FloorplanPalette;
  selectedSpaces: SpaceFootprint[];
  /** Stair footprint global_ids currently selected. */
  selectedStairIds: ReadonlySet<string>;
  /** Portal ids currently in graph/floorplan selection (blue outline). */
  selectedPortalIds: ReadonlySet<string>;
  /** Raw selection id (`space:…` / `portal:…`) the Control tray is focused on. */
  focusedElementId: string | null;
  roomStroke: number;
  markerBase: number;
  doorR: number;
  doorStroke: number;
  doorGlyphStroke: number;
  portalR: number;
  pinScale: number;
  routeHalo: number;
  routeStroke: number;
  selectedStroke: number;
};

/**
 * Everything on the plan except the camera dot and miss-pick flash, which
 * FloorplanViewer renders directly in its own JSX instead of through here.
 * `viewerCameraPose` (and therefore the camera dot) updates up to 20 Hz
 * during Fly navigation and would re-render this component too if it were
 * a prop — since none of the props above change on those ticks, wrapping
 * this in memo() means a camera-pose-only re-render of FloorplanViewer
 * skips re-running every wall/space/door/stair/navmesh-region/portal/
 * selection `.map()` here entirely.
 */
function FloorplanSvgLayersImpl({
  planDisplayMode,
  layers,
  walls,
  furniture,
  spaces,
  excludedNodeIds,
  stairs,
  doors,
  storeyNavmesh,
  pathPoints,
  navmeshStart,
  navmeshEnd,
  isExitRoute,
  blockedPortalIds,
  blockedSpaceIds,
  evacuationHeat = null,
  evacuationLoad,
  distanceScaleMetres = 0,
  doorsByGlobalId,
  palette,
  selectedSpaces,
  selectedStairIds,
  selectedPortalIds,
  focusedElementId,
  roomStroke,
  markerBase,
  doorR,
  doorStroke,
  doorGlyphStroke,
  portalR,
  pinScale,
  routeHalo,
  routeStroke,
  selectedStroke,
}: FloorplanSvgLayersProps) {
  // Scoped so two mounted instances (however unlikely today) never collide
  // on the same mask id — url(#id) resolves to the first DOM match.
  // useId()'s colons are valid in a url(#...) fragment reference, but
  // stripped anyway to sidestep any doubt rather than rely on that.
  const heatClipId = `evac-heat-clip-${useId().replace(/[^a-zA-Z0-9-]/g, "")}`;
  const routeD = smoothPolylinePathD(cornerPolyline(pathPoints));
  const portalLoad = evacuationLoad?.portalLoad ?? null;
  const stairNodes = evacuationLoad?.stairNodes ?? [];
  const regionDistanceToExit = evacuationLoad?.regionDistanceToExit ?? null;
  const unreachableSpaceIds = evacuationLoad?.unreachableSpaceIds ?? null;
  const portalLinkedSpaces = useMemo(() => {
    if (!focusedElementId?.startsWith("portal:") || !storeyNavmesh) {
      return { spaces: [] as SpaceFootprint[], color: PORTAL_COLORS.door };
    }
    const portalId = focusedElementId.slice("portal:".length);
    const portal = storeyNavmesh.portals.find((p) => p.id === portalId);
    if (!portal) return { spaces: [] as SpaceFootprint[], color: PORTAL_COLORS.door };
    const wanted = new Set<string>();
    for (const id of [portal.spaceA, portal.spaceB]) {
      if (!id) continue;
      wanted.add(id.startsWith("space:") ? id.slice("space:".length) : id);
    }
    const color =
      portal.kind === "exit"
        ? PORTAL_COLORS.exit
        : portal.kind === "space"
          ? PORTAL_COLORS.spacePortal
          : portal.inferred
            ? PORTAL_COLORS.doorHeal
            : PORTAL_COLORS.door;
    if (wanted.size === 0) return { spaces: [] as SpaceFootprint[], color };
    return { spaces: spaces.filter((s) => wanted.has(s.global_id)), color };
  }, [focusedElementId, storeyNavmesh, spaces]);
  const unreachableSet = unreachableSpaceIds ? new Set(unreachableSpaceIds) : null;

  // Traffic is a blurred field around doors and stairs. Distance measures
  // a 1 m walk inside each room, then paints that as overlapping circles
  // clipped to the room (see distance-heat-grid.ts). An axis-aligned grid
  // painted directly looks like squares once the plan is rotated.
  const evacuationHeatTexture = useMemo(() => {
    if (!storeyNavmesh || !evacuationLoad || evacuationHeat !== "traffic") return null;

    const roomSpans = storeyNavmesh.regions
      .map((r) => Math.sqrt(polygonAreaForBlobSizing(r.polygon)))
      .filter((s) => s > 0)
      .sort((a, b) => a - b);
    const medianRoomSpan = roomSpans.length ? roomSpans[Math.floor(roomSpans.length / 2)]! : 4;
    const blobRadius = Math.max(1.5, Math.min(medianRoomSpan * 0.4, 8));

    const samples: HeatSample[] = [];
    const clipHalos: { x: number; y: number; r: number }[] = [];
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    const addSample = (x: number, y: number, value: number) => {
      samples.push({ x, y, value });
      if (x < minX) minX = x;
      if (x > maxX) maxX = x;
      if (y < minY) minY = y;
      if (y > maxY) maxY = y;
    };

    const loadMap = evacuationLoad.portalLoad;
    let maxLoad = 0;
    for (const v of loadMap.values()) if (v > maxLoad) maxLoad = v;
    if (maxLoad > 0) {
      for (const p of storeyNavmesh.portals) {
        const load = loadMap.get(p.id) ?? 0;
        if (load <= 0) continue;
        clipHalos.push({ x: p.point.x, y: p.point.y, r: blobRadius });
        const sample = p.spaceB
          ? p.point
          : insetTowardRegion(p.point, p.spaceA, storeyNavmesh.regions, blobRadius * 0.75);
        addSample(sample.x, sample.y, load / maxLoad);
      }
      for (const s of evacuationLoad.stairNodes) {
        const load = loadMap.get(s.id) ?? 0;
        if (load <= 0) continue;
        clipHalos.push({ x: s.point.x, y: s.point.y, r: blobRadius });
        addSample(s.point.x, s.point.y, load / maxLoad);
      }
    }
    if (samples.length === 0 || !Number.isFinite(minX)) return null;

    const pad = blobRadius * 3;
    const bounds = { minX: minX - pad, minY: minY - pad, maxX: maxX + pad, maxY: maxY + pad };
    const dataUrl = renderEvacuationHeatTextureDataUrl(samples, bounds, { blobRadius });
    return dataUrl ? { dataUrl, bounds, clipHalos } : null;
  }, [storeyNavmesh, evacuationLoad, evacuationHeat, palette]);

  const distanceHeatTexture = useMemo(() => {
    if (evacuationHeat !== "distance" || !storeyNavmesh || !evacuationLoad) return null;
    const regionOpenings = evacuationLoad.regionOpenings;
    if (!regionOpenings) return null;
    const openings: { x: number; y: number; metresToExit: number; spaceIds: string[] }[] = [];
    for (const [spaceId, list] of regionOpenings) {
      for (const o of list) openings.push({ ...o, spaceIds: [spaceId] });
    }
    const grid = buildDistanceHeatGrid(storeyNavmesh.regions, openings, {
      unreachableSpaceIds: new Set(evacuationLoad.unreachableSpaceIds),
      blockedSpaceIds,
    });
    if (!grid || grid.circles.length === 0) return null;
    const circles = grid.circles;
    let floorMax = 0;
    for (const c of circles) if (c.metres > floorMax) floorMax = c.metres;
    // 0 m is green. Red is the longest walk in the building, passed in from
    // the viewer. Without that, fall back to this floor's own longest walk.
    const scale = distanceScaleMetres > 0 ? distanceScaleMetres : floorMax;
    const samples: HeatSample[] = circles.map((c) => ({
      x: c.x,
      y: c.y,
      value: scale > 0 ? Math.min(1, c.metres / scale) : 0,
    }));
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (const s of samples) {
      if (s.x < minX) minX = s.x;
      if (s.y < minY) minY = s.y;
      if (s.x > maxX) maxX = s.x;
      if (s.y > maxY) maxY = s.y;
    }
    const blobRadius = DISTANCE_CIRCLE_RADIUS_M;
    const pad = blobRadius * 3;
    const bounds = { minX: minX - pad, minY: minY - pad, maxX: maxX + pad, maxY: maxY + pad };
    const dataUrl = renderEvacuationHeatTextureDataUrl(samples, bounds, { blobRadius, maxTexturePx: 420 });
    if (!dataUrl) return null;
    return { dataUrl, bounds, sampleMetres: grid.sampleMetres };
  }, [evacuationHeat, storeyNavmesh, evacuationLoad, blockedSpaceIds, palette, distanceScaleMetres]);

  return (
    <>
      {planDisplayMode === "ifc" ? (
        <>
          <IfcSceneLayers
            layers={layers}
            walls={walls}
            furniture={furniture}
            spaces={spaces}
            doors={doors}
            palette={palette}
            roomStroke={roomStroke}
            markerBase={markerBase}
            doorR={doorR}
            doorGlyphStroke={doorGlyphStroke}
          />
          {layers.stairs ? (
            <StairOverlaysMemo
              stairs={stairs}
              selectedStairIds={selectedStairIds}
              focusedElementId={focusedElementId}
              roomStroke={roomStroke}
              selectedStroke={selectedStroke}
            />
          ) : null}
        </>
      ) : (
        <>
          {evacuationHeatTexture || distanceHeatTexture ? (
            <>
              <defs>
                {/* A mask, not a clipPath: Chrome merges clipPath children
                    into one path, and at IFC plan coordinates (~900 000 m)
                    touching room outlines drop out of that merge, leaving
                    whole rooms black. A mask paints each outline on its own. */}
                <mask
                  id={heatClipId}
                  maskUnits="userSpaceOnUse"
                  x={(evacuationHeatTexture ?? distanceHeatTexture)!.bounds.minX}
                  y={(evacuationHeatTexture ?? distanceHeatTexture)!.bounds.minY}
                  width={
                    (evacuationHeatTexture ?? distanceHeatTexture)!.bounds.maxX -
                    (evacuationHeatTexture ?? distanceHeatTexture)!.bounds.minX
                  }
                  height={
                    (evacuationHeatTexture ?? distanceHeatTexture)!.bounds.maxY -
                    (evacuationHeatTexture ?? distanceHeatTexture)!.bounds.minY
                  }
                >
                  {storeyNavmesh?.regions.map((r: NavmeshRegion) => (
                    <g key={r.spaceId}>
                      {/* White space, then black wall erase — walls outside the
                          room stay transparent (evenodd holes would fill them). */}
                      <path d={regionSpacePathD(r)} fillRule="evenodd" fill="white" />
                      {(r.wallCutouts ?? []).map((wall, i) => (
                        <path key={i} d={polygonPathD(wall)} fill="black" />
                      ))}
                    </g>
                  ))}
                  {evacuationHeatTexture?.clipHalos.map((h, i) => (
                    <circle key={`halo:${i}`} cx={h.x} cy={h.y} r={h.r} fill="white" />
                  ))}
                </mask>
              </defs>
              <image
                href={(evacuationHeatTexture ?? distanceHeatTexture)!.dataUrl}
                x={(evacuationHeatTexture ?? distanceHeatTexture)!.bounds.minX}
                y={(evacuationHeatTexture ?? distanceHeatTexture)!.bounds.minY}
                width={
                  (evacuationHeatTexture ?? distanceHeatTexture)!.bounds.maxX -
                  (evacuationHeatTexture ?? distanceHeatTexture)!.bounds.minX
                }
                height={
                  (evacuationHeatTexture ?? distanceHeatTexture)!.bounds.maxY -
                  (evacuationHeatTexture ?? distanceHeatTexture)!.bounds.minY
                }
                mask={`url(#${heatClipId})`}
                preserveAspectRatio="none"
                className="pointer-events-none"
              />
            </>
          ) : null}
          {storeyNavmesh?.regions.map((r: NavmeshRegion) => {
            const c = polygonCentroid(r.polygon);
            const blocked = blockedSpaceIds.has(r.spaceId);
            // The heatmap itself is the <image> texture above (a real
            // continuous field — see evacuation-heat-texture.ts); a flat
            // per-polygon fill here reads as coloring shapes in, not a
            // heatmap, which is exactly the look this replaced. This path
            // is outline + label + hit-target, with a faint wash only when
            // there's no heat texture (normal navmesh view). Unreachable
            // rooms keep a dashed hazard stroke on top of the distance field.
            const isUnreachable = unreachableSet?.has(r.spaceId) ?? false;
            const distance = distanceHeatTexture?.sampleMetres.get(r.spaceId) ?? regionDistanceToExit?.get(r.spaceId);
            const title = blocked
              ? `${r.name || r.spaceId} — blocked · double-click to unblock`
              : isUnreachable
                ? `${r.name || r.spaceId} — no path to an exit`
                : distance != null
                  ? `${r.name || r.spaceId} — ${distance.toFixed(1)} m to nearest exit`
                  : `${r.name || r.spaceId} — click to select · double-click to block`;
            const b = polygonBounds(r.polygon);
            const safeId = r.spaceId.replace(/[^A-Za-z0-9_-]/g, "_");
            const slashId = `${heatClipId}-slash-${safeId}`;
            const clipId = `${heatClipId}-clip-${safeId}`;
            const fill =
              blocked
                ? PORTAL_COLORS.blocked
                : isUnreachable && distanceHeatTexture
                  ? evacuationHeatColor(1)
                  : evacuationHeatTexture || distanceHeatTexture
                    ? "transparent"
                    : "rgba(148,163,184,0.35)";
            return (
              <g key={r.spaceId}>
                {/* Clip wash to the space, then paint canvas over wall solids
                    inside the clip — only space∩wall disappears; wall outside
                    the room is never drawn. */}
                <defs>
                  <clipPath id={clipId} clipPathUnits="userSpaceOnUse">
                    <path d={regionSpacePathD(r)} fillRule="evenodd" />
                  </clipPath>
                </defs>
                <g clipPath={`url(#${clipId})`}>
                  <path
                    d={polygonPathD(r.polygon)}
                    fill={fill}
                    fillOpacity={blocked ? 0.1 : isUnreachable && distanceHeatTexture ? 0.82 : undefined}
                    stroke="none"
                  >
                    <title>{title}</title>
                  </path>
                  {(r.wallCutouts ?? []).map((wall, i) => (
                    <path
                      key={i}
                      d={polygonPathD(wall)}
                      fill={palette.canvasBg}
                      stroke="none"
                      className="pointer-events-none"
                    />
                  ))}
                </g>
                <path
                  d={polygonPathD(r.polygon)}
                  fill="none"
                  stroke={blocked ? "#0f172a" : isUnreachable ? "var(--hazard)" : "#64748b"}
                  strokeWidth={roomStroke}
                  strokeDasharray={isUnreachable && !blocked ? `${roomStroke * 3} ${roomStroke * 2}` : undefined}
                  className="pointer-events-none"
                />
                {blocked ? (
                  <>
                    <clipPath id={slashId}>
                      <path d={regionSpacePathD(r)} fillRule="evenodd" />
                    </clipPath>
                    <line
                      x1={b.minX}
                      y1={b.minY}
                      x2={b.maxX}
                      y2={b.maxY}
                      stroke="#0f172a"
                      strokeWidth={roomStroke * 1.8}
                      strokeLinecap="round"
                      clipPath={`url(#${slashId})`}
                      className="pointer-events-none"
                    />
                  </>
                ) : null}
                {layers.labels && r.name ? (
                  <g transform={`translate(${c.x} ${c.y})`}>
                    <text
                      transform="scale(1,-1)"
                      textAnchor="middle"
                      dominantBaseline="middle"
                      fontSize={markerBase * 0.013}
                      fill={palette.label}
                      opacity={0.85}
                      className="pointer-events-none select-none"
                    >
                      {r.name}
                    </text>
                  </g>
                ) : null}
              </g>
            );
          })}
          {/* Furniture obstacles sit on top of regions so route pins aren't
              dropped onto desks that the grid treats as non-walkable. */}
          {layers.furniture ? (
            <PlanFurniture furniture={furniture} roomStroke={roomStroke} passive />
          ) : null}
          {layers.stairs ? (
            <StairOverlaysMemo
              stairs={stairs}
              selectedStairIds={selectedStairIds}
              focusedElementId={focusedElementId}
              roomStroke={roomStroke}
              selectedStroke={selectedStroke}
            />
          ) : null}
          {storeyNavmesh?.portals.map((p: NavmeshPortal) => {
            const blocked = blockedPortalIds.has(p.id);
            const selected = selectedPortalIds.has(p.id);
            const focused = focusedElementId === `portal:${p.id}`;
            const load = portalLoad?.get(p.id) ?? 0;
            const markerR = portalCircleRadius(p, doorsByGlobalId, portalR);
            const kindLabel =
              p.kind === "exit"
                ? "Exit"
                : p.kind === "space"
                  ? "Space portal"
                  : p.inferred
                    ? "Door heal"
                    : "IFC door";
            return (
              <g key={p.id}>
                {/* Traffic is now shown by the heatmap texture itself (see
                    evacuationHeatTexture) — this marker always keeps its
                    plain kind color, evacuation mode or not, so it
                    reads as "what kind of portal" rather than competing
                    with the field underneath as a second heat encoding.
                    Door and exit diameter is the leaf width. Space heals
                    stay at the shared size. */}
                <circle
                  cx={p.point.x}
                  cy={p.point.y}
                  r={markerR}
                  fill={
                    blocked
                      ? PORTAL_COLORS.blocked
                      : p.kind === "exit"
                        ? PORTAL_COLORS.exit
                        : p.kind === "space"
                          ? PORTAL_COLORS.spacePortal
                          : p.inferred
                            ? PORTAL_COLORS.doorHeal
                            : PORTAL_COLORS.door
                  }
                  stroke="#0f172a"
                  strokeWidth={doorStroke * 0.4}
                >
                  <title>
                    {portalLoad
                      ? `${load} evacuation route${load === 1 ? "" : "s"} cross this portal`
                      : blocked
                        ? `${kindLabel} — blocked · double-click to unblock`
                        : `${kindLabel} — click to select · double-click to block`}
                    : {p.spaceA}
                    {p.spaceB ? ` ↔ ${p.spaceB}` : ""}
                  </title>
                </circle>
                {blocked ? (
                  <line
                    x1={p.point.x - markerR * 0.7}
                    y1={p.point.y - markerR * 0.7}
                    x2={p.point.x + markerR * 0.7}
                    y2={p.point.y + markerR * 0.7}
                    stroke="#0f172a"
                    strokeWidth={doorStroke * 0.6}
                    strokeLinecap="round"
                    className="pointer-events-none"
                  />
                ) : null}
                {selected && !focused ? (
                  <circle
                    cx={p.point.x}
                    cy={p.point.y}
                    r={markerR + selectedStroke * 0.6}
                    fill="none"
                    stroke="var(--selection)"
                    strokeWidth={selectedStroke}
                    className="pointer-events-none"
                  />
                ) : null}
                {focused ? (
                  <circle
                    cx={p.point.x}
                    cy={p.point.y}
                    r={markerR + selectedStroke * 0.85}
                    fill="none"
                    stroke="var(--selection)"
                    strokeWidth={selectedStroke * 3.4}
                    className="pointer-events-none selection-glow-ring"
                  />
                ) : null}
              </g>
            );
          })}
          {stairNodes.map((s) => {
            // Square, not a circle — stairs aren't a StoreyNavmesh.portal at
            // all (see computeEvacuationLoad's doc comment on why they're
            // treated as exits here), so this needs to read as visually
            // distinct from a real door/exit portal, not just another dot.
            // Traffic through it is shown by the heatmap texture itself (see
            // evacuationHeatTexture) — plain size/color always, same as
            // portals above.
            const load = portalLoad?.get(s.id) ?? 0;
            const size = portalR * 1.6;
            return (
              <g key={s.id}>
                <rect
                  x={s.point.x - size / 2}
                  y={s.point.y - size / 2}
                  width={size}
                  height={size}
                  fill="var(--stair-glyph)"
                  stroke="#0f172a"
                  strokeWidth={doorStroke * 0.4}
                >
                  <title>
                    {`${load} evacuation route${load === 1 ? "" : "s"} reach this stair/lift landing`}
                  </title>
                </rect>
              </g>
            );
          })}
        </>
      )}

      <ExcludedMarks
        spaces={spaces}
        stairs={stairs}
        excludedNodeIds={excludedNodeIds}
        roomStroke={roomStroke}
        showSpaces={layers.spaces && planDisplayMode === "ifc"}
        showStairs={layers.stairs}
      />

      {layers.route && routeD ? (
        <path
          d={routeD}
          fill="none"
          stroke={`color-mix(in oklch, var(${isExitRoute ? "--route-emergency" : "--route-normal"}) 55%, var(--background))`}
          strokeWidth={routeHalo}
          strokeLinecap="round"
          strokeLinejoin="round"
          opacity={0.85}
        />
      ) : null}
      {layers.route && routeD ? (
        // Marching dashes instead of a solid line — the route overlay is a
        // real computed path with a real direction (start → end / toward
        // the exit), so it can show that honestly instead of the heat
        // markers guessing at flow direction they don't actually have.
        <path
          d={routeD}
          fill="none"
          stroke={isExitRoute ? "var(--route-emergency)" : "var(--route-normal)"}
          strokeWidth={routeStroke}
          strokeLinecap="round"
          strokeLinejoin="round"
          strokeDasharray={`${routeStroke * 2.2} ${routeStroke * 2.2}`}
          className="route-flow"
          style={{ "--route-flow-distance": `${-routeStroke * 4.4}` } as React.CSSProperties}
        />
      ) : null}

      {navmeshStart ? (
        <MapPin
          x={navmeshStart.x}
          y={navmeshStart.y}
          scale={pinScale}
          strokeW={doorStroke * 0.45}
          label="Start"
        />
      ) : null}
      {navmeshEnd ? (
        <MapPin
          x={navmeshEnd.x}
          y={navmeshEnd.y}
          scale={pinScale}
          strokeW={doorStroke * 0.45}
          label={isExitRoute ? "Exit" : "End"}
          color={isExitRoute ? "var(--route-emergency)" : "var(--route-normal)"}
        />
      ) : null}

      {portalLinkedSpaces.spaces.map((space) => {
        const excluded = excludedNodeIds.has(`space:${space.global_id}`);
        const sw = selectedStroke;
        const color = portalLinkedSpaces.color;
        return (
          <path
            key={`portal-space:${space.global_id}`}
            d={spacePathD(space.polygon, space.holes)}
            fill={excluded ? "none" : `color-mix(in oklch, ${color} 48%, transparent)`}
            fillRule="evenodd"
            stroke={color}
            strokeWidth={sw}
            strokeDasharray={excluded ? `${sw * 3} ${sw * 2}` : undefined}
            className="pointer-events-none"
          >
            <title>Joined by the focused portal: {space.name || space.global_id}</title>
          </path>
        );
      })}

      {selectedSpaces.map((space) => {
        const focused = focusedElementId === `space:${space.global_id}`;
        const excluded = excludedNodeIds.has(`space:${space.global_id}`);
        const sw = selectedStroke * (focused ? 2.2 : 1);
        return (
        <path
          key={`sel:${space.global_id}`}
          d={spacePathD(space.polygon, space.holes)}
          fill={
            excluded
              ? "none"
              : `color-mix(in oklch, var(--selection) ${focused ? 70 : 22}%, transparent)`
          }
          fillRule="evenodd"
          stroke="var(--selection)"
          strokeWidth={sw}
          strokeDasharray={excluded ? `${sw * 3} ${sw * 2}` : undefined}
          className={
            focused ? (excluded ? "selection-glow-stroke" : "selection-glow") : undefined
          }
        >
          <title>Selected: {space.name || space.global_id}</title>
        </path>
        );
      })}
    </>
  );
}

export const FloorplanSvgLayers = memo(FloorplanSvgLayersImpl);
