import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  buildActiveStoreyRouteTubePoints,
  buildNavmeshRouteTubePolylines,
  buildPlanRouteTubePolylines,
  buildRouteTubePolylines,
  buildVerticalTubeSplice,
  clipWalkPathToElevations,
  pinWalkTipsToStoreys,
  retargetFloorRunToStairEnd,
  ROUTE_TUBE_HEIGHT_OFFSET_M,
  stairForVerticalHop,
  stairRunFrame,
  stairSplicePlanSamples,
  walkPathSamplesForHop,
} from "./route-tube.ts";
import { roundSharpCorners3 } from "./tube-corners.ts";
import * as THREE from "three";
import type { FootprintsDocument } from "../types/footprints.ts";
import type { ConnectivityGraph, RouteResult } from "../types/graph.ts";

const footprints: FootprintsDocument = {
  schema_version: "1.0",
  model_id: "t",
  coordinate_system: "ifc_world_xy_metres",
  storeys: [{ global_id: "S1", name: "L1", elevation: 3 }],
  spaces: [
    {
      global_id: "A",
      name: "A",
      storey_global_id: "S1",
      polygon: [
        { x: 0, y: 0 },
        { x: 10, y: 0 },
        { x: 10, y: 10 },
        { x: 0, y: 10 },
      ],
      incomplete: false,
      method: "ifc_placement_bbox",
    },
    {
      global_id: "B",
      name: "B",
      storey_global_id: "S1",
      polygon: [
        { x: 10, y: 0 },
        { x: 20, y: 0 },
        { x: 20, y: 10 },
        { x: 10, y: 10 },
      ],
      incomplete: false,
      method: "ifc_placement_bbox",
    },
  ],
  doors: [
    {
      global_id: "D1",
      name: "D1",
      storey_global_id: "S1",
      point: { x: 10, y: 5 },
      segment: [],
      incomplete: false,
      method: "ifc_object_placement",
    },
  ],
};

const route: RouteResult = {
  found: true,
  origin_node_id: "space:A",
  destination_node_id: "space:B",
  node_ids: ["space:A", "door:D1", "space:B"],
  edge_ids: [],
  hops: 2,
  blocked_node_ids: [],
  blocked_edge_ids: [],
  message: "ok",
};

const localBounds = {
  minX: -5,
  maxX: 25,
  minY: 0,
  maxY: 5,
  minZ: -15,
  maxZ: 5,
};

/** U-turn, tips 3.2 m apart at y=2, bulge toward +Y. */
function halfTurnLanding(opts: {
  spaceMaxY: number;
  wall: Array<{ x: number; y: number }> | null;
}): FootprintsDocument {
  return {
    schema_version: "1.0",
    model_id: "t",
    coordinate_system: "ifc_world_xy_metres",
    storeys: [
      { global_id: "S1", name: "L1", elevation: 0 },
      { global_id: "S2", name: "L2", elevation: 3 },
      { global_id: "S3", name: "L3", elevation: 6 },
    ],
    spaces: [
      {
        global_id: "PAD",
        name: "PAD",
        storey_global_id: "S2",
        polygon: [
          { x: -1, y: -1 },
          { x: 5, y: -1 },
          { x: 5, y: opts.spaceMaxY },
          { x: -1, y: opts.spaceMaxY },
        ],
        incomplete: false,
        method: "ifc_placement_bbox",
      },
    ],
    doors: [],
    walls: opts.wall
      ? [
          {
            global_id: "W",
            name: "W",
            storey_global_id: "S2",
            polygon: opts.wall,
            incomplete: false,
            method: "ifc_placement_bbox",
          },
        ]
      : [],
    stairs: [
      {
        global_id: "ST_LO",
        name: "Lower",
        storey_global_id: "S1",
        polygon: [
          { x: -0.4, y: 0 },
          { x: 0.4, y: 0 },
          { x: 0.4, y: 2 },
          { x: -0.4, y: 2 },
        ],
        incomplete: false,
        method: "ifc_placement_bbox",
        walk_path: [
          { x: 0, y: 0, z: 0 },
          { x: 0, y: 2, z: 3 },
        ],
        walk_path_method: "mesh_tread_slices",
      },
      {
        global_id: "ST_HI",
        name: "Upper",
        storey_global_id: "S2",
        polygon: [
          { x: 2.8, y: 0 },
          { x: 3.6, y: 0 },
          { x: 3.6, y: 2 },
          { x: 2.8, y: 2 },
        ],
        incomplete: false,
        method: "ifc_placement_bbox",
        walk_path: [
          { x: 3.2, y: 2, z: 3 },
          { x: 3.2, y: 0, z: 6 },
        ],
        walk_path_method: "mesh_tread_slices",
      },
    ],
  };
}

function landingPlanSpan(doc: FootprintsDocument): number {
  const graph: ConnectivityGraph = {
    schema_version: "1.0",
    model_id: "t",
    variant: "geometry",
    nodes: [
      { id: "space:PAD", kind: "space", global_id: "PAD", name: "PAD", storey_global_id: "S2" },
    ],
    edges: [],
  };
  const tubes = buildNavmeshRouteTubePolylines({
    segments: [
      { storeyId: "S1", points: [{ x: 0, y: 0 }] },
      { storeyId: "S2", points: [{ x: 1.6, y: 2 }] },
      { storeyId: "S3", points: [{ x: 3.2, y: 0 }] },
    ],
    graphNodeIds: ["stair:ST_LO", "stair:ST_HI"],
    footprints: doc,
    graph,
    modelBounds: { ...localBounds, maxY: 12 },
  });
  const stair = tubes!.find((s) => s.role === "stair");
  assert.ok(stair);
  const planY = stair!.points.map((p) => -p.z);
  return Math.max(...planY) - Math.min(...planY);
}

describe("route-tube", () => {
  it("returns null without route or model bounds", () => {
    assert.equal(
      buildActiveStoreyRouteTubePoints({
        route: null,
        footprints,
        activeStoreyId: "S1",
        modelBounds: localBounds,
      }),
      null,
    );
    assert.equal(
      buildActiveStoreyRouteTubePoints({
        route,
        footprints,
        activeStoreyId: "S1",
      }),
      null,
    );
  });

  it("keeps the tube on the building when a wall outline is still in millimetres", () => {
    const strayWall = {
      global_id: "W_MM",
      storey_global_id: "S1",
      polygon: [
        { x: 10_000_000, y: 10_000_000 },
        { x: 10_000_400, y: 10_000_000 },
        { x: 10_000_400, y: 10_000_200 },
        { x: 10_000_000, y: 10_000_200 },
      ],
      incomplete: false,
      method: "ifc_placement_bbox",
    };
    const withStray = { ...footprints, walls: [strayWall] } as FootprintsDocument;
    const clean = buildPlanRouteTubePolylines({
      points: [{ x: 2, y: 5 }, { x: 18, y: 5 }],
      storeyId: "S1",
      footprints,
      modelBounds: localBounds,
    });
    const stray = buildPlanRouteTubePolylines({
      points: [{ x: 2, y: 5 }, { x: 18, y: 5 }],
      storeyId: "S1",
      footprints: withStray,
      modelBounds: localBounds,
    });
    assert.ok(clean && stray);
    const a = clean![0]!.points[0]!;
    const b = stray![0]!.points[0]!;
    assert.ok(Math.hypot(a.x - b.x, a.z - b.z) < 1e-6, `tube moved ${b.x},${b.z}`);
  });

  it("lifts with centre-delta for local and survey-scale footprints", () => {
    const local = buildActiveStoreyRouteTubePoints({
      route,
      footprints,
      activeStoreyId: "S1",
      modelBounds: localBounds,
    });
    assert.ok(local && local.length >= 2);
    assert.ok(Math.abs(local![0]!.y - ROUTE_TUBE_HEIGHT_OFFSET_M) < 1e-6);

    const ox = 219900;
    const oy = 907170;
    const geo: FootprintsDocument = {
      ...footprints,
      storeys: [{ global_id: "S1", name: "L1", elevation: 55.67 }],
      spaces: footprints.spaces.map((s) => ({
        ...s,
        polygon: s.polygon.map((p) => ({ x: p.x + ox, y: p.y + oy })),
      })),
      doors: footprints.doors.map((d) => ({
        ...d,
        point: d.point ? { x: d.point.x + ox, y: d.point.y + oy } : null,
      })),
    };
    const trapelo = buildActiveStoreyRouteTubePoints({
      route,
      footprints: geo,
      activeStoreyId: "S1",
      modelBounds: localBounds,
    });
    assert.ok(trapelo && trapelo.length >= 2);
    // Near model origin after centre-delta — not absolute survey XY.
    assert.ok(Math.abs(trapelo![0]!.x) < 100);
    assert.ok(Math.abs(trapelo![0]!.z) < 100);
  });

  it("prefers coordination matrix over centre-delta for survey IFCs", () => {
    const ox = 219900;
    const oy = 907170;
    const geo: FootprintsDocument = {
      ...footprints,
      storeys: [{ global_id: "S1", name: "L1", elevation: 55.67 }],
      spaces: footprints.spaces.map((s) => ({
        ...s,
        polygon: s.polygon.map((p) => ({ x: p.x + ox, y: p.y + oy })),
      })),
      doors: footprints.doors.map((d) => ({
        ...d,
        point: d.point ? { x: d.point.x + ox, y: d.point.y + oy } : null,
      })),
    };
    // Inverse of a pure origin shift (Fragments COORDINATE_TO_ORIGIN style).
    const coordInverse = [
      1, 0, 0, 0,
      0, 1, 0, 0,
      0, 0, 1, 0,
      ox, oy, 55.67, 1,
    ];
    const withMatrix = buildActiveStoreyRouteTubePoints({
      route,
      footprints: geo,
      activeStoreyId: "S1",
      modelBounds: localBounds,
      coordInverse,
    });
    assert.ok(withMatrix && withMatrix.length >= 2);
    // Must land near the model — not absolute survey XY.
    assert.ok(Math.abs(withMatrix![0]!.x) < 100);
    assert.ok(Math.abs(withMatrix![0]!.z) < 100);
  });

  it("falls back when matrix Z-up pack leaves survey coords far from mesh", () => {
    const ox = 219900;
    const oy = 907170;
    const geo: FootprintsDocument = {
      ...footprints,
      storeys: [{ global_id: "S1", name: "L1", elevation: 3 }],
      spaces: footprints.spaces.map((s) => ({
        ...s,
        polygon: s.polygon.map((p) => ({ x: p.x + ox, y: p.y + oy })),
      })),
      doors: footprints.doors.map((d) => ({
        ...d,
        point: d.point ? { x: d.point.x + ox, y: d.point.y + oy } : null,
      })),
    };
    // Identity "inverse" — Z-up pack keeps absolute survey metres (Trapelo vanish).
    const identity = [
      1, 0, 0, 0,
      0, 1, 0, 0,
      0, 0, 1, 0,
      0, 0, 0, 1,
    ];
    const pts = buildActiveStoreyRouteTubePoints({
      route,
      footprints: geo,
      activeStoreyId: "S1",
      modelBounds: localBounds,
      coordInverse: identity,
    });
    assert.ok(pts && pts.length >= 2);
    // Centre-delta (or Y-up pack) must win — near model, not ~2e5 m away.
    assert.ok(Math.abs(pts![0]!.x) < 100);
    assert.ok(Math.abs(pts![0]!.z) < 100);
  });

  it("uses the same placement for every route in a model", () => {
    const ox = 219900;
    const oy = 907170;
    const geo: FootprintsDocument = {
      ...footprints,
      storeys: [{ global_id: "S1", name: "L1", elevation: 55.67 }],
      spaces: footprints.spaces.map((s) => ({
        ...s,
        polygon: s.polygon.map((p) => ({ x: p.x + ox, y: p.y + oy })),
      })),
      doors: footprints.doors.map((d) => ({
        ...d,
        point: d.point ? { x: d.point.x + ox, y: d.point.y + oy } : null,
      })),
    };
    const coordInverse = [
      1, 0, 0, 0,
      0, 1, 0, 0,
      0, 0, 1, 0,
      ox, oy, 55.67, 1,
    ];
    const forward = buildActiveStoreyRouteTubePoints({
      route,
      footprints: geo,
      activeStoreyId: "S1",
      modelBounds: localBounds,
      coordInverse,
    });
    const reversed = buildActiveStoreyRouteTubePoints({
      route: {
        ...route,
        origin_node_id: "space:B",
        destination_node_id: "space:A",
        node_ids: [...route.node_ids].reverse(),
      },
      footprints: geo,
      activeStoreyId: "S1",
      modelBounds: localBounds,
      coordInverse,
    });
    assert.ok(forward && reversed);
    // Same mapping ⇒ reversing the route only reverses the points.
    const a = forward![0]!;
    const b = reversed![reversed!.length - 1]!;
    assert.ok(Math.abs(a.x - b.x) < 1e-6);
    assert.ok(Math.abs(a.y - b.y) < 1e-6);
    assert.ok(Math.abs(a.z - b.z) < 1e-6);
  });

  it("picks a storey when activeStoreyId is all", () => {
    const pts = buildActiveStoreyRouteTubePoints({
      route,
      footprints,
      activeStoreyId: "all",
      modelBounds: localBounds,
    });
    assert.ok(pts && pts.length >= 2);
  });

  it("builds a tube polyline for every storey on the route", () => {
    const multi: FootprintsDocument = {
      ...footprints,
      storeys: [
        { global_id: "S1", name: "L1", elevation: 0 },
        { global_id: "S2", name: "L2", elevation: 3.5 },
      ],
      spaces: [
        ...footprints.spaces,
        {
          global_id: "C",
          name: "C",
          storey_global_id: "S2",
          polygon: [
            { x: 0, y: 0 },
            { x: 10, y: 0 },
            { x: 10, y: 10 },
            { x: 0, y: 10 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
        },
        {
          global_id: "D",
          name: "D",
          storey_global_id: "S2",
          polygon: [
            { x: 10, y: 0 },
            { x: 20, y: 0 },
            { x: 20, y: 10 },
            { x: 10, y: 10 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
        },
      ],
      doors: [
        ...footprints.doors,
        {
          global_id: "D2",
          name: "D2",
          storey_global_id: "S2",
          point: { x: 10, y: 5 },
          segment: [],
          incomplete: false,
          method: "ifc_object_placement",
        },
      ],
      stairs: [
        {
          global_id: "ST1",
          name: "Stair",
          storey_global_id: "S1",
          polygon: [
            { x: 4, y: 4 },
            { x: 6, y: 4 },
            { x: 6, y: 6 },
            { x: 4, y: 6 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
        },
      ],
    };
    // Same-building route that only has geometry on S1 — still one polyline.
    const one = buildRouteTubePolylines({
      route,
      footprints: multi,
      modelBounds: localBounds,
    });
    assert.ok(one);
    assert.equal(one!.length, 1);

    const routeL2: RouteResult = {
      ...route,
      origin_node_id: "space:C",
      destination_node_id: "space:D",
      node_ids: ["space:C", "door:D2", "space:D"],
    };
    // Two independent single-storey routes → when combined via one route that
    // visits both floors through a stair, we get two storey slices.
    const crossFloor: RouteResult = {
      found: true,
      origin_node_id: "space:A",
      destination_node_id: "space:D",
      node_ids: [
        "space:A",
        "door:D1",
        "space:B",
        "stair:ST1",
        "space:C",
        "door:D2",
        "space:D",
      ],
      edge_ids: [],
      hops: 6,
      blocked_node_ids: [],
      blocked_edge_ids: [],
      message: "ok",
    };
    const both = buildRouteTubePolylines({
      route: crossFloor,
      footprints: multi,
      modelBounds: {
        ...localBounds,
        maxY: 8,
      },
    });
    assert.ok(both);
    // Floor (blue) + stair (red) + floor (blue) — colour-split at walk tips.
    assert.ok(both!.length >= 3, `expected floor/stair/floor, got ${both!.length}`);
    assert.ok(both!.some((s) => s.role === "stair"));
    assert.ok(both!.some((s) => s.role === "floor"));
    const line = both!.flatMap((s) => s.points);
    assert.ok(line.length >= 4);
    assert.ok(
      Math.abs(line[0]!.y - line[line.length - 1]!.y) > 2,
      `expected cross-floor height change, y=${line[0]!.y},${line[line.length - 1]!.y}`,
    );
    void routeL2;
  });

  it("projects stair splice samples along the plan run axis", () => {
    // Long in X — run should be horizontal.
    const poly = [
      { x: 0, y: 0 },
      { x: 10, y: 0 },
      { x: 10, y: 2 },
      { x: 0, y: 2 },
    ];
    const frame = stairRunFrame(poly);
    assert.ok(frame);
    assert.ok(Math.abs(frame!.ux) > Math.abs(frame!.uy), "run should be along X");

    const samples = stairSplicePlanSamples(
      { x: 1, y: 5 },
      { x: 9, y: 5 },
      poly,
      5,
    );
    assert.equal(samples.length, 5);
    // Centreline y ≈ 1, and x should advance along the run.
    assert.ok(samples[0]!.x < samples[samples.length - 1]!.x);
    for (const p of samples) {
      assert.ok(Math.abs(p.y - 1) < 0.05, `expected centreline y≈1, got ${p.y}`);
    }
  });

  it("keeps a vertical plan shaft when stair tips coincide (no invented diagonal)", () => {
    const poly = [
      { x: 0, y: 0 },
      { x: 10, y: 0 },
      { x: 10, y: 2 },
      { x: 0, y: 2 },
    ];
    const tip = { x: 5, y: 1 };
    const samples = stairSplicePlanSamples(tip, tip, poly, 5);
    assert.equal(samples.length, 5);
    for (const p of samples) {
      assert.ok(Math.abs(p.x - tip.x) < 1e-9 && Math.abs(p.y - tip.y) < 1e-9);
    }
  });

  it("lifts a stair splice with rising elevation along the run", () => {
    const poly = [
      { x: 0, y: 0 },
      { x: 8, y: 0 },
      { x: 8, y: 2 },
      { x: 0, y: 2 },
    ];
    const splice = buildVerticalTubeSplice({
      from: { x: 1, y: 1 },
      to: { x: 7, y: 1 },
      elevFrom: 0,
      elevTo: 3,
      kind: "stair",
      stairPolygon: poly,
      liftOpts: { heightOffsetM: ROUTE_TUBE_HEIGHT_OFFSET_M },
      samples: 5,
    });
    assert.equal(splice.length, 5);
    assert.ok(splice[0]!.y < splice[splice.length - 1]!.y);
    // Plan X advances (Three x tracks IFC x without centre-delta).
    assert.ok(splice[0]!.x < splice[splice.length - 1]!.x);
  });

  it("clips a multi-storey walk_path to the hop band (no Z zigzag)", () => {
    // Nordic-style: one IfcStair spans L1 → parking → L2. A hop that only
    // covers the upper band must not keep lower treads — tip pinning would
    // reverse Z and zigzag through the well.
    const walk = [
      { x: 0, y: 0, z: 55.65 },
      { x: 1, y: 0, z: 56.5 },
      { x: 2, y: 0, z: 57.5 },
      { x: 3, y: 0, z: 58.5 },
      { x: 4, y: 0, z: 59.0 },
      { x: 5, y: 0, z: 59.22 },
    ];
    const hop = walkPathSamplesForHop({
      from: { x: 4, y: 0 },
      to: { x: 5, y: 0 },
      elevFrom: 58.9,
      elevTo: 59.7,
      walkPath: walk,
    });
    assert.ok(hop.length >= 2);
    // Monotonic Z along the hop (ascending here) — no reverse plunge.
    for (let i = 1; i < hop.length; i++) {
      assert.ok(
        hop[i]!.z + 1e-6 >= hop[i - 1]!.z,
        `Z reversed at ${i}: ${hop[i - 1]!.z} → ${hop[i]!.z}`,
      );
    }
    assert.ok(hop[0]!.z >= 58.5, `start too low: ${hop[0]!.z}`);
    assert.equal(hop[hop.length - 1]!.z, 59.7);
  });

  it("pins walk-path tips to the hop storey elevations", () => {
    const pinned = pinWalkTipsToStoreys(
      [
        { x: 1, y: 5, z: 0.3 },
        { x: 2, y: 5, z: 2.8 },
      ],
      0,
      3.5,
    );
    // Low end stays on the walk line (first step), not the slab at z=0.
    assert.equal(pinned[0]!.z, 0.3);
    assert.equal(pinned[0]!.x, 1);
    assert.equal(pinned[pinned.length - 1]!.z, 3.5);
    assert.ok(
      pinned[pinned.length - 1]!.x > 2,
      `expected upper tip to extend up-climb, got x=${pinned[pinned.length - 1]!.x}`,
    );

    // Large shortfall (mid-flight) extrapolates along the climb, not straight up.
    const midFlight = pinWalkTipsToStoreys(
      [
        { x: 0, y: 0, z: 0 },
        { x: 2, y: 0, z: 1.5 },
      ],
      0,
      3.0,
    );
    const tip = midFlight[midFlight.length - 1]!;
    assert.equal(tip.z, 3.0);
    assert.ok(tip.x > 2.5, `expected climb extrapolate in X, got ${tip.x}`);

    const hop = walkPathSamplesForHop({
      from: { x: 1, y: 5 },
      to: { x: 3, y: 5 },
      elevFrom: 3.5,
      elevTo: 0,
      walkPath: [
        { x: 1, y: 5, z: 0.2 },
        { x: 2, y: 5, z: 1.7 },
        { x: 3, y: 5, z: 3.3 },
      ],
    });
    // Going down → reversed. Upper tip meets the storey; lower tip stays
    // on the first nosing (z=0.2), not the slab at 0.
    assert.equal(hop[0]!.z, 3.5);
    assert.equal(hop[hop.length - 1]!.z, 0.2);
  });

  it("runs flat to the last tread once the upper storey height is reached", () => {
    const walk = [
      { x: 0, y: 0, z: 0.2 },
      { x: 1.0, y: 0, z: 1.2 },
      { x: 2.0, y: 0, z: 2.2 },
      { x: 2.7, y: 0, z: 2.85 },
      { x: 3.15, y: 0, z: 3.2 },
      { x: 3.55, y: 0, z: 3.28 },
    ];
    const hop = walkPathSamplesForHop({
      from: { x: 0, y: 0 },
      to: { x: 3.55, y: 0 },
      elevFrom: 0,
      elevTo: 3,
      walkPath: walk,
    });
    const top = hop[hop.length - 1]!;
    assert.equal(top.z, 3);
    assert.ok(Math.abs(top.x - 3.55) < 0.05, `top x=${top.x}`);
    const atHeight = hop.filter((p) => Math.abs(p.z - 3) < 0.02);
    assert.ok(atHeight.length >= 2, "expected a flat run at the upper storey");
    assert.ok(
      atHeight[0]!.x < 3.1,
      `flat run should start at the height crossing, x=${atHeight[0]!.x}`,
    );
    for (const p of hop) {
      assert.ok(p.z <= 3.001, `still above the storey, z=${p.z}`);
    }

    const down = walkPathSamplesForHop({
      from: { x: 3.55, y: 0 },
      to: { x: 0, y: 0 },
      elevFrom: 3,
      elevTo: 0,
      walkPath: walk,
    });
    assert.equal(down[0]!.z, 3);
    assert.ok(Math.abs(down[0]!.x - 3.55) < 0.05, `down start x=${down[0]!.x}`);
    assert.equal(down[down.length - 1]!.z, 0.2);
  });

  it("stops the flat top at the last tread, before a landing", () => {
    const walk = [
      { x: 0, y: 0, z: 0.2 },
      { x: 1, y: 0, z: 1.2 },
      { x: 2, y: 0, z: 2.2 },
      { x: 2.8, y: 0, z: 3.15 },
      { x: 4.2, y: 0, z: 3.16 },
    ];
    const hop = walkPathSamplesForHop({
      from: { x: 0, y: 0 },
      to: { x: 4.2, y: 0 },
      elevFrom: 0,
      elevTo: 3,
      walkPath: walk,
    });
    const top = hop[hop.length - 1]!;
    assert.equal(top.z, 3);
    assert.ok(top.x > 2.5, `short of the last tread, x=${top.x}`);
    assert.ok(top.x < 3.2, `ran onto the landing, x=${top.x}`);
  });

  it("leads a buried tread line one step past the outline", () => {
    // LOWZONE slice: the first sample sits on the second step, inside the
    // stair outline. The chain used by Allplan plants a point one tread
    // before the first nosing; this line never got that chain.
    const walk = [
      { x: 0.3, y: 0, z: 0.17 },
      { x: 0.55, y: 0, z: 0.345 },
      { x: 0.8, y: 0, z: 0.52 },
      { x: 1.05, y: 0, z: 0.695 },
      { x: 3.7, y: 0, z: 2.75 },
    ];
    const poly = [
      { x: 0, y: -1 },
      { x: 4, y: -1 },
      { x: 4, y: 1 },
      { x: 0, y: 1 },
    ];
    const hop = walkPathSamplesForHop({
      from: { x: 0.3, y: 0 },
      to: { x: 3.7, y: 0 },
      elevFrom: 0,
      elevTo: 2.8,
      walkPath: walk,
      stairPolygon: poly,
      walkPathMethod: "mesh_tread_slices",
    });
    const low = hop[0]!;
    assert.ok(low.x < -0.35, `should sit on the landing, before the first step, x=${low.x}`);
    assert.ok(low.x > -1.1, `should stay within two treads of the stair, x=${low.x}`);
    assert.ok(low.z < 0.08, `landing should be at the floor, z=${low.z}`);
    const top = hop[hop.length - 1]!;
    assert.ok(top.x > 4, `should clear the last step, x=${top.x}`);
  });

  it("leads a first-tread line that sits outside the stair outline", () => {
    // 144A-5th slice: the first sample is one riser up, and it lies outside
    // the kerb / landing piece, so an inside-only check left the tube on
    // that tread.
    const walk = [
      { x: 0.3, y: 0, z: 0.155 },
      { x: 0.06, y: 0, z: 0.175 },
      { x: -0.18, y: 0, z: 0.34 },
      { x: -0.43, y: 0, z: 0.515 },
      { x: -2.5, y: 0, z: 2.6 },
    ];
    const poly = [
      { x: -2, y: -0.4 },
      { x: -1.2, y: -0.4 },
      { x: -1.2, y: 0.4 },
      { x: -2, y: 0.4 },
    ];
    const hop = walkPathSamplesForHop({
      from: { x: 0.3, y: 0 },
      to: { x: -2.5, y: 0 },
      elevFrom: 0,
      elevTo: 2.8,
      walkPath: walk,
      stairPolygon: poly,
      walkPathMethod: "mesh_tread_slices",
    });
    const low = hop[0]!;
    assert.ok(low.x > 0.65, `should sit on the landing, before the first step, x=${low.x}`);
    assert.ok(low.x < 1.2, `ran too far onto the landing, x=${low.x}`);
    assert.ok(low.z < 0.05, `landing should be at the floor, z=${low.z}`);
  });

  it("leaves a line that already starts on the landing", () => {
    const walk = [
      { x: 0.3, y: 0, z: 0.01 },
      { x: 0.55, y: 0, z: 0.18 },
      { x: 0.8, y: 0, z: 0.36 },
      { x: 2.4, y: 0, z: 1.6 },
    ];
    const hop = walkPathSamplesForHop({
      from: { x: 0.3, y: 0 },
      to: { x: 2.4, y: 0 },
      elevFrom: 0,
      elevTo: 2.8,
      walkPath: walk,
      stairPolygon: [
        { x: 1, y: -1 },
        { x: 3, y: -1 },
        { x: 3, y: 1 },
        { x: 1, y: 1 },
      ],
      walkPathMethod: "mesh_treads",
    });
    assert.ok(Math.abs(hop[0]!.x - 0.3) < 0.05, `moved a landing start, x=${hop[0]!.x}`);
    assert.ok(hop[0]!.z < 0.05, `lifted off the landing, z=${hop[0]!.z}`);
  });

  it("does not invent a ramp from the first tread down to the floor", () => {
    const walk = [
      { x: 1.2, y: 0, z: 1.4 },
      { x: 1.6, y: 0, z: 1.8 },
      { x: 2.0, y: 0, z: 2.2 },
      { x: 2.4, y: 0, z: 2.6 },
      { x: 2.8, y: 0, z: 3.0 },
    ];
    const hop = walkPathSamplesForHop({
      from: { x: 0, y: 0 },
      to: { x: 3, y: 0 },
      elevFrom: 0,
      elevTo: 3.2,
      walkPath: walk,
    });
    assert.ok(hop[0]!.z > 0.5, `flight was extended to the floor, z=${hop[0]!.z}`);
    assert.ok(Math.abs(hop[0]!.x - 1.2) < 0.8);
  });

  it("unrolls a vertical walking-line stub onto the first tread", () => {
    // Duplex: the authored line is shorter than the flight, so Z is a
    // vertical column at each end and the slope starts several treads up.
    const walk = [
      { x: 0, y: 0, z: 0 },
      { x: 0, y: 0, z: 0.15 },
      { x: 0, y: 0, z: 0.3 },
      { x: 0.04, y: 0, z: 0.46 },
      { x: 0.25, y: 0, z: 0.61 },
      { x: 0.5, y: 0, z: 0.76 },
      { x: 2.2, y: 0, z: 2.4 },
      { x: 2.4, y: 0, z: 2.55 },
      { x: 2.4, y: 0, z: 2.7 },
      { x: 2.4, y: 0, z: 2.85 },
    ];
    const poly = [
      { x: -1.2, y: -1 },
      { x: 3.6, y: -1 },
      { x: 3.6, y: 1 },
      { x: -1.2, y: 1 },
    ];
    const hop = walkPathSamplesForHop({
      from: { x: 0, y: 0 },
      to: { x: 2.4, y: 0 },
      elevFrom: 0,
      elevTo: 2.85,
      walkPath: walk,
      stairPolygon: poly,
    });
    assert.ok(Math.abs(hop[0]!.z) < 0.02, `low z=${hop[0]!.z}`);
    assert.ok(hop[0]!.x < -0.2, `slope should reach the first tread, x=${hop[0]!.x}`);
    assert.ok(hop[0]!.x > -1.2, `left the stair, x=${hop[0]!.x}`);
    const top = hop[hop.length - 1]!;
    assert.ok(top.x > 2.55, `top should follow the last tread, x=${top.x}`);
    assert.ok(top.x < 3.6, `left the stair at the top, x=${top.x}`);
  });

  it("extends the top past the last tread by the same amount as the bottom", () => {
    // Low end is a vertical column, so the tip lands in front of the first
    // tread. The high end already sits on the last tread at the storey.
    const walk = [
      { x: 0, y: 0, z: 0 },
      { x: 0, y: 0, z: 0.2 },
      { x: 0, y: 0, z: 0.4 },
      { x: 0.3, y: 0, z: 0.7 },
      { x: 0.6, y: 0, z: 1.0 },
      { x: 1.2, y: 0, z: 1.6 },
      { x: 1.8, y: 0, z: 2.2 },
      { x: 2.4, y: 0, z: 2.8 },
      { x: 2.8, y: 0, z: 3.0 },
    ];
    const hop = walkPathSamplesForHop({
      from: { x: 0, y: 0 },
      to: { x: 2.8, y: 0 },
      elevFrom: 0,
      elevTo: 3,
      walkPath: walk,
      stairPolygon: [
        { x: -2, y: -1 },
        { x: 6, y: -1 },
        { x: 6, y: 1 },
        { x: -2, y: 1 },
      ],
    });
    const low = hop[0]!;
    const top = hop[hop.length - 1]!;
    const bottomOverhang = 0.3 - low.x;
    const topOverhang = top.x - 2.8;
    assert.ok(bottomOverhang > 0.2, `bottom should clear the first tread, overhang=${bottomOverhang}`);
    assert.ok(Math.abs(top.z - 3) < 0.02, `top should stay flat, z=${top.z}`);
    assert.ok(
      Math.abs(topOverhang - bottomOverhang) < 0.05,
      `overhangs differ, bottom=${bottomOverhang} top=${topOverhang}`,
    );

    const down = walkPathSamplesForHop({
      from: { x: 2.8, y: 0 },
      to: { x: 0, y: 0 },
      elevFrom: 3,
      elevTo: 0,
      walkPath: walk,
      stairPolygon: [
        { x: -2, y: -1 },
        { x: 6, y: -1 },
        { x: 6, y: 1 },
        { x: -2, y: 1 },
      ],
    });
    const downTop = down[0]!;
    const downLow = down[down.length - 1]!;
    assert.ok(Math.abs(downTop.z - 3) < 0.02, `descending top z=${downTop.z}`);
    assert.ok(
      Math.abs(downTop.x - 2.8 - (0.3 - downLow.x)) < 0.05,
      `descending overhangs differ, top x=${downTop.x} low x=${downLow.x}`,
    );
  });

  it("overshoots only the arrival at the next storey, not a landing between flights", () => {
    const walk = [];
    for (let i = 0; i <= 17; i++) {
      const y = -0.4 + i * 0.2;
      walk.push({ x: 1, y, z: ((y + 0.4) * 1.5) / 3.4 });
    }
    for (let i = 1; i <= 6; i++) {
      walk.push({ x: 1 + i * 0.3, y: 3, z: 1.5 });
    }
    for (let i = 1; i <= 15; i++) {
      walk.push({ x: 2.8, y: 3 - i * 0.2, z: 1.5 + (i / 15) * 1.5 });
    }
    const hop = walkPathSamplesForHop({
      from: { x: 1, y: -0.4 },
      to: { x: 2.8, y: 0 },
      elevFrom: 0,
      elevTo: 3,
      walkPath: walk,
      stairPolygon: [
        { x: 0, y: 0 },
        { x: 4, y: 0 },
        { x: 4, y: 4 },
        { x: 0, y: 4 },
      ],
    });
    const mid = hop.filter((p) => p.x < 2.2 && p.y > 3.05);
    assert.equal(mid.length, 0, "a landing between levels was extended past its tread");
    const top = hop[hop.length - 1]!;
    assert.ok(Math.abs(top.z - 3) < 0.05, `arrival should stay at the storey, z=${top.z}`);
    assert.ok(top.y < -0.2, `arrival should clear the last tread, y=${top.y}`);
  });

  it("clears the far side of the stair by as much as the bottom clears the near side", () => {
    const walk = [];
    for (let i = 0; i <= 20; i++) {
      walk.push({ x: -0.4 + i * 0.2, y: 1, z: i * 0.15 });
    }
    const hop = walkPathSamplesForHop({
      from: { x: -0.4, y: 1 },
      to: { x: 3.6, y: 1 },
      elevFrom: 0,
      elevTo: 3,
      walkPath: walk,
      stairPolygon: [
        { x: 0, y: 0 },
        { x: 4, y: 0 },
        { x: 4, y: 2 },
        { x: 0, y: 2 },
      ],
    });
    const top = hop[hop.length - 1]!;
    assert.ok(Math.abs(top.z - 3) < 0.05, `arrival z=${top.z}`);
    assert.ok(Math.abs(top.x - 4.4) < 0.08, `top should clear the far side, x=${top.x}`);
  });

  it("overshoots an upper storey even when that slice starts inside the stair", () => {
    const walk = [];
    for (let i = 0; i <= 30; i++) {
      walk.push({ x: -0.4 + i * 0.14, y: 1, z: i * 0.2 });
    }
    const hop = walkPathSamplesForHop({
      from: { x: 1.7, y: 1 },
      to: { x: 3.8, y: 1 },
      elevFrom: 3,
      elevTo: 6,
      walkPath: walk,
      stairPolygon: [
        { x: 0, y: 0 },
        { x: 4, y: 0 },
        { x: 4, y: 2 },
        { x: 0, y: 2 },
      ],
    });
    const top = hop[hop.length - 1]!;
    assert.ok(Math.abs(top.z - 6) < 0.05, `arrival z=${top.z}`);
    assert.ok(top.x > 4.2, `upper floor should clear the far side, x=${top.x}`);
    const mid = hop.filter((p) => p.z < 5.5 && p.x > 4.05);
    assert.equal(mid.length, 0, "a point below the arrival was pushed past the stair");
  });

  it("lands the Duplex walking line on the first tread", () => {
    // Stored IfcWalkingLine for Duplex stair :151086. Z already spans the
    // flight, but the plan line is short, so the ends are vertical columns.
    const walk = [
      { x: 7.852, y: -11.225, z: 0 },
      { x: 7.847, y: -11.225, z: 0.153 },
      { x: 7.846, y: -11.225, z: 0.305 },
      { x: 7.851, y: -11.192, z: 0.458 },
      { x: 7.85, y: -11.005, z: 0.61 },
      { x: 7.849, y: -10.817, z: 0.763 },
      { x: 7.848, y: -10.63, z: 0.915 },
      { x: 7.851, y: -8.895, z: 2.44 },
      { x: 7.851, y: -8.708, z: 2.593 },
      { x: 7.848, y: -8.636, z: 2.745 },
      { x: 7.844, y: -8.636, z: 2.898 },
      { x: 7.841, y: -8.635, z: 3.05 },
    ];
    const poly = [
      { x: 7.32, y: -11.83 },
      { x: 8.38, y: -11.83 },
      { x: 8.38, y: -8.02 },
      { x: 7.32, y: -8.02 },
    ];
    const hop = walkPathSamplesForHop({
      from: { x: 7.85, y: -11.2 },
      to: { x: 7.84, y: -8.6 },
      elevFrom: 0,
      elevTo: 3.1,
      walkPath: walk,
      stairPolygon: poly,
    });
    const low = hop[0]!;
    assert.ok(Math.abs(low.z) < 0.05, `low z=${low.z}`);
    assert.ok(low.y < -11.55, `still short of the first tread, y=${low.y}`);
    assert.ok(low.y > -11.83, `past the stair, y=${low.y}`);
    const top = hop[hop.length - 1]!;
    assert.ok(top.y > -8.35, `top still on the column, y=${top.y}`);
    assert.ok(top.y < -8.02, `past the top of the stair, y=${top.y}`);
  });

  it("keeps an authored walking line straight", () => {
    const walk = [
      { x: 7.85, y: -11.22, z: 0 },
      { x: 7.85, y: -10.6, z: 0.6 },
      { x: 7.79, y: -10.1, z: 1.37 },
      { x: 7.85, y: -9.4, z: 2.0 },
      { x: 7.85, y: -8.64, z: 3.05 },
    ];
    const hop = walkPathSamplesForHop({
      from: { x: 7.85, y: -11 },
      to: { x: 7.85, y: -8.6 },
      elevFrom: 0,
      elevTo: 3.05,
      walkPath: walk,
      walkPathMethod: "ifc_walking_line",
    });
    const xs = hop.map((p) => p.x);
    const span = Math.max(...xs) - Math.min(...xs);
    assert.ok(span < 0.02, `authored line still hitched, span=${span}`);
  });

  it("keeps a turn in an authored walking line", () => {
    const walk = [
      { x: 0, y: 0, z: 0 },
      { x: 0, y: 1, z: 1 },
      { x: 0, y: 2, z: 2 },
      { x: 1, y: 2, z: 2 },
      { x: 2, y: 2, z: 3 },
    ];
    const hop = walkPathSamplesForHop({
      from: { x: 0, y: 0 },
      to: { x: 2, y: 2 },
      elevFrom: 0,
      elevTo: 3,
      walkPath: walk,
      walkPathMethod: "ifc_walking_line",
    });
    const corner = hop.find((p) => Math.abs(p.z - 2) < 0.05);
    assert.ok(corner, "landing sample missing");
    assert.ok(Math.abs(corner!.x) < 0.15, `turn was flattened, x=${corner!.x}`);
    assert.ok(Math.abs(corner!.y - 2) < 0.15, `turn was flattened, y=${corner!.y}`);
  });

  it("stops a stub unroll on the stair outline", () => {
    const walk = [
      { x: 0, y: 0, z: 0 },
      { x: 0, y: 0, z: 0.2 },
      { x: 0, y: 0, z: 0.4 },
      { x: 0.3, y: 0, z: 0.6 },
      { x: 0.6, y: 0, z: 0.8 },
      { x: 0.9, y: 0, z: 1.0 },
    ];
    const poly = [
      { x: -0.15, y: -1 },
      { x: 2, y: -1 },
      { x: 2, y: 1 },
      { x: -0.15, y: 1 },
    ];
    const hop = walkPathSamplesForHop({
      from: { x: 0, y: 0 },
      to: { x: 0.9, y: 0 },
      elevFrom: 0,
      elevTo: 1,
      walkPath: walk,
      stairPolygon: poly,
    });
    assert.ok(hop[0]!.x <= -0.15 + 0.02, `expected the stair edge, x=${hop[0]!.x}`);
    assert.ok(hop[0]!.x > -0.4, `ran past the stair, x=${hop[0]!.x}`);
    assert.ok(hop[0]!.z > 0.05, `should stop on the tread edge, not the floor, z=${hop[0]!.z}`);
  });

  it("keeps nosings below the storey slab as the flight bottom", () => {
    const walk = [
      { x: 0, y: 0, z: 0 },
      { x: 0.28, y: 0, z: 0.17 },
      { x: 0.56, y: 0, z: 0.34 },
      { x: 0.84, y: 0, z: 0.51 },
      { x: 1.12, y: 0, z: 0.8 },
      { x: 2.2, y: 0, z: 2.6 },
    ];
    const hop = walkPathSamplesForHop({
      from: { x: 0, y: 0 },
      to: { x: 2.2, y: 0 },
      elevFrom: 0.8,
      elevTo: 2.8,
      walkPath: walk,
    });
    assert.equal(hop[0]!.z, 0);
    assert.ok(hop[hop.length - 1]!.z >= 2.6);
  });

  it("retargets floor runs from the space centroid to the stair tip", () => {
    const entry = retargetFloorRunToStairEnd(
      [
        { x: 0, y: 0 },
        { x: 0, y: 4 },
        { x: 5, y: 5 }, // centroid landing
      ],
      { x: 1, y: 5 }, // stair tip
      "entry",
    );
    assert.deepEqual(entry[entry.length - 1], { x: 1, y: 5 });
    assert.deepEqual(entry[0], { x: 0, y: 0 });
    // Sideways centroid→tip bend is trimmed; keep a clean approach.
    assert.equal(entry.length, 2);
    assert.deepEqual(entry[1], { x: 1, y: 5 });

    const exit = retargetFloorRunToStairEnd(
      [
        { x: 5, y: 5 }, // centroid
        { x: 8, y: 5 },
        { x: 8, y: 0 },
      ],
      { x: 3, y: 5 },
      "exit",
    );
    assert.deepEqual(exit[0], { x: 3, y: 5 });
    assert.deepEqual(exit[exit.length - 1], { x: 8, y: 0 });
  });

  it("trims a side-approach dogleg so the floor meets the stair tip cleanly", () => {
    // Navmesh skims the side of the flight then lands on a centroid — a bare
    // tip-swap left a sharp S into the red shaft. Trim should drop the side
    // vertices and connect straight to the middle-bottom tip.
    const entry = retargetFloorRunToStairEnd(
      [
        { x: -4, y: 0 },
        { x: 3, y: 0 },
        { x: 3, y: 0.4 }, // side of stair
        { x: 2.5, y: 0.5 }, // centroid
      ],
      { x: 0.1, y: 0.5 }, // walk-path tip at middle bottom
      "entry",
    );
    assert.deepEqual(entry[entry.length - 1], { x: 0.1, y: 0.5 });
    assert.deepEqual(entry[0], { x: -4, y: 0 });
    assert.equal(entry.length, 2);
  });

  it("keeps the door when the stair shortcut would pass beside the leaf", () => {
    // Smiley KG: the flight tip is about 1.1 m from the door. Trimming every
    // vertex inside 4 m of that tip drops the door and the chord misses the leaf.
    const door = { x: 3.34, y: 2.36 };
    const doc: FootprintsDocument = {
      schema_version: "1.0",
      model_id: "t",
      coordinate_system: "ifc_world_xy_metres",
      storeys: [
        { global_id: "S1", name: "KG", elevation: 0 },
        { global_id: "S2", name: "EG", elevation: 3 },
      ],
      spaces: [
        {
          global_id: "A",
          name: "A",
          storey_global_id: "S1",
          polygon: [
            { x: 0, y: 0 },
            { x: 6, y: 0 },
            { x: 6, y: 6 },
            { x: 0, y: 6 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
        },
      ],
      doors: [
        {
          global_id: "D",
          name: "Tür-KG-1-2",
          storey_global_id: "S1",
          point: door,
          segment: [],
          normal: { x: 0, y: 1 },
          incomplete: false,
          method: "ifc_mesh_xy_centroid",
        },
      ],
      stairs: [
        {
          global_id: "ST",
          name: "Stair",
          storey_global_id: "S1",
          polygon: [
            { x: 2.0, y: 0.4 },
            { x: 3.0, y: 0.4 },
            { x: 3.0, y: 1.9 },
            { x: 2.0, y: 1.9 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
          walk_path: [
            { x: 2.47, y: 1.71, z: 0 },
            { x: 2.2, y: 0.7, z: 3 },
          ],
          walk_path_method: "mesh_tread_slices",
        },
      ],
    };
    const tubes = buildNavmeshRouteTubePolylines({
      segments: [
        {
          storeyId: "S1",
          points: [
            { x: 3.34, y: 5 },
            { x: 3.34, y: 2.41 },
            { x: 3.34, y: 2.21 },
            { x: 2.8, y: 1.9 },
          ],
        },
        {
          storeyId: "S2",
          points: [
            { x: 2.2, y: 0.7 },
            { x: 2.2, y: 4 },
          ],
        },
      ],
      graphNodeIds: ["stair:ST"],
      footprints: doc,
      modelBounds: { minX: 0, maxX: 6, minY: 0, maxY: 4, minZ: -6, maxZ: 0 },
    });
    const floor = tubes!.filter((s) => s.role === "floor")[0]!;
    const planOf = (p: { x: number; z: number }) => ({ x: p.x, y: -p.z });
    const distToDoor = (pts: Array<{ x: number; y: number; z: number }>) => {
      let best = Infinity;
      for (let i = 1; i < pts.length; i++) {
        const a = planOf(pts[i - 1]!);
        const b = planOf(pts[i]!);
        const dx = b.x - a.x;
        const dy = b.y - a.y;
        const l2 = dx * dx + dy * dy;
        const t =
          l2 < 1e-12
            ? 0
            : Math.max(0, Math.min(1, ((door.x - a.x) * dx + (door.y - a.y) * dy) / l2));
        best = Math.min(best, Math.hypot(door.x - (a.x + t * dx), door.y - (a.y + t * dy)));
      }
      return best;
    };
    assert.ok(distToDoor(floor.points) <= 0.08, `centreline offset=${distToDoor(floor.points)}`);
    const rounded = roundSharpCorners3(floor.points, floor.pins);
    assert.ok(
      distToDoor(rounded) <= 0.08,
      `fillet pulled the tube off the door centre, offset=${distToDoor(rounded)}`,
    );
    const curve = new THREE.CatmullRomCurve3(
      rounded.map((p) => new THREE.Vector3(p.x, p.y, p.z)),
      false,
      "centripetal",
    );
    let bow = Infinity;
    for (let i = 0; i <= 80; i++) {
      const p = curve.getPoint(i / 80);
      bow = Math.min(bow, Math.hypot(door.x - p.x, door.y - -p.z));
    }
    assert.ok(bow <= 0.08, `smoothed tube misses the door centre, offset=${bow}`);
  });

  it("adds a visual splice between navmesh cross-storey segments", () => {
    const multi: FootprintsDocument = {
      ...footprints,
      storeys: [
        { global_id: "S1", name: "L1", elevation: 0 },
        { global_id: "S2", name: "L2", elevation: 3.5 },
      ],
      stairs: [
        {
          global_id: "ST1",
          name: "Stair",
          storey_global_id: "S1",
          polygon: [
            { x: 0, y: 4 },
            { x: 8, y: 4 },
            { x: 8, y: 6 },
            { x: 0, y: 6 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
          walk_path: [
            { x: 1, y: 5, z: 0 },
            { x: 3, y: 5, z: 1 },
            { x: 5, y: 4, z: 2 },
            { x: 7, y: 5, z: 3.5 },
          ],
          walk_path_method: "mesh_tread_slices",
        },
      ],
    };
    const tubes = buildNavmeshRouteTubePolylines({
      segments: [
        {
          storeyId: "S2",
          points: [
            { x: 2, y: 8 },
            { x: 2, y: 5 },
          ],
        },
        {
          storeyId: "S1",
          points: [
            { x: 6, y: 5 },
            { x: 6, y: 1 },
          ],
        },
      ],
      graphNodeIds: ["space:A", "stair:ST1", "space:B"],
      footprints: multi,
      modelBounds: { ...localBounds, maxY: 8 },
    });
    assert.ok(tubes);
    assert.equal(tubes!.length, 3, "floor + stair + floor as separate coloured tubes");
    assert.deepEqual(
      tubes!.map((s) => s.role),
      ["floor", "stair", "floor"],
    );
    const splice = tubes!.flatMap((s) => s.points);
    assert.ok(splice.length >= 6, "floor runs and walk path appear together");
    // Continuous height between the two storeys.
    assert.ok(Math.abs(splice[0]!.y - splice[splice.length - 1]!.y) > 2);
    // Walk path bends in plan (Three x tracks IFC x) — not a single straight axis.
    const xs = splice.map((p) => p.x);
    assert.ok(Math.max(...xs) - Math.min(...xs) > 2);
    // Entry floor should aim at the stair tip (x≈1), not the old centroid landing (x=2).
    assert.ok(
      splice.some((p) => Math.abs(p.x - 1) < 0.2),
      "tube should pass the stair entry tip",
    );
  });

  it("uses a vertical shaft when walk_path is missing and plan tips coincide", () => {
    // Same landing XY on both floors (typical no-walk_path stair centroid) →
    // red shaft is a vertical pole; floors still meet its tips.
    const multi: FootprintsDocument = {
      ...footprints,
      storeys: [
        { global_id: "S1", name: "L1", elevation: 0 },
        { global_id: "S2", name: "L2", elevation: 3.5 },
      ],
      stairs: [
        {
          global_id: "ST1",
          name: "Stair",
          storey_global_id: "S1",
          polygon: [
            { x: 4, y: 4 },
            { x: 6, y: 4 },
            { x: 6, y: 6 },
            { x: 4, y: 6 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
        },
      ],
    };
    const tubes = buildNavmeshRouteTubePolylines({
      segments: [
        {
          storeyId: "S2",
          points: [
            { x: 0, y: 8 },
            { x: 5, y: 5 }, // shared stair tip
          ],
        },
        {
          storeyId: "S1",
          points: [
            { x: 5, y: 5 },
            { x: 0, y: 1 },
          ],
        },
      ],
      graphNodeIds: ["space:A", "stair:ST1", "space:B"],
      footprints: multi,
      modelBounds: { ...localBounds, maxY: 8 },
    });
    assert.ok(tubes);
    assert.deepEqual(
      tubes!.map((s) => s.role),
      ["floor", "stair", "floor"],
    );
    const entry = tubes![0]!.points;
    const shaft = tubes![1]!.points;
    const tip = entry[entry.length - 1]!;
    assert.ok(Math.abs(tip.x - shaft[0]!.x) < 0.05);
    assert.ok(Math.abs(tip.y - shaft[0]!.y) < 0.05);
    // Vertical: every shaft sample shares plan XY (Three x/z); only height differs.
    const sx = shaft[0]!.x;
    const sz = shaft[0]!.z;
    for (const p of shaft) {
      assert.ok(Math.abs(p.x - sx) < 0.05 && Math.abs(p.z - sz) < 0.05);
    }
    assert.ok(Math.abs(shaft[0]!.y - shaft[shaft.length - 1]!.y) > 2);
  });

  it("retargets floor runs onto lift shaft tips (no walk path)", () => {
    // Lift hop: floor paths wander to a room centroid; blue should still aim
    // at the shaft tips (hop endpoints), same idea as walk-path tips.
    const tubes = buildNavmeshRouteTubePolylines({
      segments: [
        {
          storeyId: "S2",
          points: [
            { x: 0, y: 0 },
            { x: 9, y: 9 }, // centroid junk — should be replaced at the tip
          ],
        },
        {
          storeyId: "S1",
          points: [
            { x: 9, y: 9 },
            { x: 0, y: 0 },
          ],
        },
      ],
      graphNodeIds: ["space:A", "lift:L1", "space:B"],
      footprints: {
        ...footprints,
        storeys: [
          { global_id: "S1", name: "L1", elevation: 0 },
          { global_id: "S2", name: "L2", elevation: 3.5 },
        ],
      },
      modelBounds: { ...localBounds, maxY: 8 },
    });
    assert.ok(tubes);
    assert.deepEqual(
      tubes!.map((s) => s.role),
      ["floor", "stair", "floor"],
    );
    const entry = tubes![0]!.points;
    const shaft = tubes![1]!.points;
    // Entry floor ends at the upper shaft tip (last nav point before hop = 9,9).
    assert.ok(Math.abs(entry[entry.length - 1]!.x - 9) < 0.2);
    assert.ok(Math.abs(entry[entry.length - 1]!.y - shaft[0]!.y) < 0.05);
    // Shaft is essentially vertical in plan.
    assert.ok(Math.abs(shaft[0]!.x - shaft[shaft.length - 1]!.x) < 0.2);
  });

  it("chains stacked flights into one continuous shaft tube", () => {
    // Stacked flights in one shaft: each IfcStair only spans one storey pair.
    // Middle landing is a single connector point (real multi-storey paths do this).
    const multi: FootprintsDocument = {
      ...footprints,
      storeys: [
        { global_id: "S1", name: "L1", elevation: 0 },
        { global_id: "S2", name: "L2", elevation: 3.5 },
        { global_id: "S3", name: "L3", elevation: 7 },
      ],
      stairs: [
        {
          global_id: "ST_UPPER",
          name: "Upper",
          storey_global_id: "S2",
          polygon: [
            { x: 0, y: 4 },
            { x: 4, y: 4 },
            { x: 4, y: 6 },
            { x: 0, y: 6 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
          walk_path: [
            { x: 1, y: 5, z: 3.5 },
            { x: 2, y: 5, z: 5 },
            { x: 3, y: 5, z: 7 },
          ],
          walk_path_method: "mesh_tread_slices",
        },
        {
          global_id: "ST_LOWER",
          name: "Lower",
          storey_global_id: "S1",
          polygon: [
            { x: 0, y: 4 },
            { x: 4, y: 4 },
            { x: 4, y: 6 },
            { x: 0, y: 6 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
          walk_path: [
            { x: 1, y: 5, z: 0 },
            { x: 2, y: 5, z: 1.75 },
            { x: 3, y: 5, z: 3.5 },
          ],
          walk_path_method: "mesh_tread_slices",
        },
      ],
    };
    const tubes = buildNavmeshRouteTubePolylines({
      segments: [
        {
          storeyId: "S3",
          points: [
            { x: 1, y: 8 },
            { x: 1, y: 5 },
          ],
        },
        // Landing only — previously dropped, which collapsed two hops into one.
        { storeyId: "S2", points: [{ x: 2, y: 5 }] },
        {
          storeyId: "S1",
          points: [
            { x: 3, y: 5 },
            { x: 3, y: 1 },
          ],
        },
      ],
      // graphNodeIds only lists one stair (deduped) — hop matching must use Z.
      graphNodeIds: ["space:A", "stair:ST_UPPER", "space:B"],
      footprints: multi,
      modelBounds: { ...localBounds, maxY: 12 },
    });
    assert.ok(tubes);
    // Floor + one red shaft (stacked flights) + floor.
    assert.equal(tubes!.length, 3, `expected floor/stair/floor, got ${tubes!.length}`);
    assert.equal(tubes!.filter((s) => s.role === "stair").length, 1);
    const shaft = tubes!.flatMap((s) => s.points);
    assert.ok(shaft.length >= 8, "floors and both flights appear together");
    // Continuous height from L3 band down to L1 band.
    assert.ok(Math.abs(shaft[0]!.y - shaft[shaft.length - 1]!.y) > 4);

    const upper = stairForVerticalHop(
      multi,
      { x: 1, y: 5 },
      { x: 2, y: 5 },
      7,
      3.5,
      "stair:ST_UPPER",
    );
    const lower = stairForVerticalHop(
      multi,
      { x: 2, y: 5 },
      { x: 3, y: 5 },
      3.5,
      0,
      null,
    );
    assert.equal(upper?.global_id, "ST_UPPER");
    assert.equal(lower?.global_id, "ST_LOWER");

    const clipped = clipWalkPathToElevations(
      multi.stairs![0]!.walk_path!,
      7,
      3.5,
    );
    assert.ok(clipped.every((p) => p.z >= 3.0 && p.z <= 7.5));
  });

  it("joins the landing between flights with a straight thread", () => {
    // Two rooms share a wall. The stair tips sit on opposite sides, and the
    // only opening is a door — a chord along y=0.5 would cut the wall.
    const landing: FootprintsDocument = {
      schema_version: "1.0",
      model_id: "t",
      coordinate_system: "ifc_world_xy_metres",
      storeys: [
        { global_id: "S1", name: "L1", elevation: 0 },
        { global_id: "S2", name: "L2", elevation: 3 },
        { global_id: "S3", name: "L3", elevation: 6 },
      ],
      spaces: [
        {
          global_id: "A",
          name: "A",
          storey_global_id: "S2",
          polygon: [
            { x: 0, y: 0 },
            { x: 4, y: 0 },
            { x: 4, y: 4 },
            { x: 0, y: 4 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
        },
        {
          global_id: "B",
          name: "B",
          storey_global_id: "S2",
          polygon: [
            { x: 4, y: 0 },
            { x: 8, y: 0 },
            { x: 8, y: 4 },
            { x: 4, y: 4 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
        },
      ],
      doors: [
        {
          global_id: "D",
          name: "D",
          storey_global_id: "S2",
          point: { x: 4, y: 2 },
          segment: [
            { x: 4, y: 1.5 },
            { x: 4, y: 2.5 },
          ],
          incomplete: false,
          method: "ifc_object_placement",
        },
      ],
      stairs: [
        {
          global_id: "ST_LO",
          name: "Lower",
          storey_global_id: "S1",
          polygon: [
            { x: 0.5, y: 0 },
            { x: 1.5, y: 0 },
            { x: 1.5, y: 1 },
            { x: 0.5, y: 1 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
          walk_path: [
            { x: 1, y: 0.5, z: 0 },
            { x: 1, y: 0.5, z: 3 },
          ],
          walk_path_method: "mesh_tread_slices",
        },
        {
          global_id: "ST_HI",
          name: "Upper",
          storey_global_id: "S2",
          polygon: [
            { x: 6.5, y: 0 },
            { x: 7.5, y: 0 },
            { x: 7.5, y: 1 },
            { x: 6.5, y: 1 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
          walk_path: [
            { x: 7, y: 0.5, z: 3 },
            { x: 7, y: 0.5, z: 6 },
          ],
          walk_path_method: "mesh_tread_slices",
        },
      ],
    };
    const graph: ConnectivityGraph = {
      schema_version: "1.0",
      model_id: "t",
      variant: "geometry",
      nodes: [
        { id: "space:A", kind: "space", global_id: "A", name: "A", storey_global_id: "S2" },
        { id: "space:B", kind: "space", global_id: "B", name: "B", storey_global_id: "S2" },
        { id: "door:D", kind: "door", global_id: "D", name: "D", storey_global_id: "S2" },
      ],
      edges: [
        {
          id: "sd:A:D",
          kind: "space_door",
          source: "space:A",
          target: "door:D",
          method: "ifc_rel_space_boundary",
          inferred: false,
        },
        {
          id: "sd:B:D",
          kind: "space_door",
          source: "space:B",
          target: "door:D",
          method: "ifc_rel_space_boundary",
          inferred: false,
        },
      ],
    };
    const tubes = buildNavmeshRouteTubePolylines({
      segments: [
        { storeyId: "S1", points: [{ x: 1, y: 0.5 }, { x: 1, y: 0.5 }] },
        { storeyId: "S2", points: [{ x: 4, y: 2 }] },
        { storeyId: "S3", points: [{ x: 7, y: 0.5 }, { x: 7, y: 0.5 }] },
      ],
      graphNodeIds: ["stair:ST_LO", "stair:ST_HI"],
      footprints: landing,
      graph,
      modelBounds: { ...localBounds, maxY: 12 },
    });
    assert.ok(tubes);
    const stair = tubes!.find((s) => s.role === "stair");
    assert.ok(stair);
    // Plan Y lifts to Three -Z. Both flights sit on y=0.5, so a thread between
    // them does not detour up to the door.
    const planY = stair!.points.map((p) => -p.z);
    const span = Math.max(...planY) - Math.min(...planY);
    assert.ok(span < 0.35, `landing thread left the line between the tips, span=${span}`);
    const planX = stair!.points.map((p) => p.x);
    assert.ok(Math.max(...planX) - Math.min(...planX) > 5, "both flights should stay in the shaft");
  });

  it("joins a half-turn with a curve flatter than a semicircle", () => {
    const u: FootprintsDocument = {
      schema_version: "1.0",
      model_id: "t",
      coordinate_system: "ifc_world_xy_metres",
      storeys: [
        { global_id: "S1", name: "L1", elevation: 0 },
        { global_id: "S2", name: "L2", elevation: 3 },
        { global_id: "S3", name: "L3", elevation: 6 },
      ],
      spaces: [],
      doors: [],
      stairs: [
        {
          global_id: "ST_LO",
          name: "Lower",
          storey_global_id: "S1",
          polygon: [
            { x: -0.4, y: 0 },
            { x: 0.4, y: 0 },
            { x: 0.4, y: 2 },
            { x: -0.4, y: 2 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
          walk_path: [
            { x: 0, y: 0, z: 0 },
            { x: 0, y: 2, z: 3 },
          ],
          walk_path_method: "mesh_tread_slices",
        },
        {
          global_id: "ST_HI",
          name: "Upper",
          storey_global_id: "S2",
          polygon: [
            { x: 1.2, y: 0 },
            { x: 2, y: 0 },
            { x: 2, y: 2 },
            { x: 1.2, y: 2 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
          walk_path: [
            { x: 1.6, y: 2, z: 3 },
            { x: 1.6, y: 0, z: 6 },
          ],
          walk_path_method: "mesh_tread_slices",
        },
      ],
    };
    const tubes = buildNavmeshRouteTubePolylines({
      segments: [
        { storeyId: "S1", points: [{ x: 0, y: 0 }] },
        { storeyId: "S2", points: [{ x: 0.8, y: 2 }] },
        { storeyId: "S3", points: [{ x: 1.6, y: 0 }] },
      ],
      graphNodeIds: ["stair:ST_LO", "stair:ST_HI"],
      footprints: u,
      modelBounds: { ...localBounds, maxY: 12 },
    });
    const stair = tubes!.find((s) => s.role === "stair");
    assert.ok(stair);
    // Plan Y lifts to Three -Z. Flights run y=0..2, tips 1.6 m apart.
    // A semicircle would peak 0.8 m past the tips (span 2.8). The default
    // bulge is about 0.34 m (span ~2.34).
    const planY = stair!.points.map((p) => -p.z);
    const span = Math.max(...planY) - Math.min(...planY);
    assert.ok(span > 2.15, `curve should bulge past the flight tips, span=${span}`);
    assert.ok(span < 2.65, `curve should stay under a semicircle, span=${span}`);
  });

  it("bends the landing thread off a railing instead of cutting through it", () => {
    const u: FootprintsDocument = {
      schema_version: "1.0",
      model_id: "t",
      coordinate_system: "ifc_world_xy_metres",
      storeys: [
        { global_id: "S1", name: "L1", elevation: 0 },
        { global_id: "S2", name: "L2", elevation: 3 },
        { global_id: "S3", name: "L3", elevation: 6 },
      ],
      spaces: [],
      doors: [],
      furniture: [
        {
          global_id: "R",
          name: "S1 RAILING",
          storey_global_id: "S2",
          polygon: [
            { x: 0.5, y: 1.88 },
            { x: 1.1, y: 1.88 },
            { x: 1.1, y: 2.16 },
            { x: 0.5, y: 2.16 },
          ],
          incomplete: false,
          method: "ifc_mesh_xy_hull",
        },
      ],
      stairs: [
        {
          global_id: "ST_LO",
          name: "Lower",
          storey_global_id: "S1",
          polygon: [
            { x: -0.4, y: 0 },
            { x: 0.4, y: 0 },
            { x: 0.4, y: 2 },
            { x: -0.4, y: 2 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
          walk_path: [
            { x: 0, y: 0, z: 0 },
            { x: 0, y: 2, z: 3 },
          ],
          walk_path_method: "mesh_tread_slices",
        },
        {
          global_id: "ST_HI",
          name: "Upper",
          storey_global_id: "S2",
          polygon: [
            { x: 1.2, y: 0 },
            { x: 2, y: 0 },
            { x: 2, y: 2 },
            { x: 1.2, y: 2 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
          walk_path: [
            { x: 1.6, y: 2, z: 3 },
            { x: 1.6, y: 0, z: 6 },
          ],
          walk_path_method: "mesh_tread_slices",
        },
      ],
    };
    const tubes = buildNavmeshRouteTubePolylines({
      segments: [
        { storeyId: "S1", points: [{ x: 0, y: 0 }] },
        { storeyId: "S2", points: [{ x: 0.8, y: 2 }] },
        { storeyId: "S3", points: [{ x: 1.6, y: 0 }] },
      ],
      graphNodeIds: ["stair:ST_LO", "stair:ST_HI"],
      footprints: u,
      modelBounds: { ...localBounds, maxY: 12 },
    });
    const stair = tubes!.find((s) => s.role === "stair");
    assert.ok(stair);
    // Plan Y lifts to Three -Z. Flights run y=0..2. The rail sits on the
    // chord and sticks out to y=2.16, so the default bulge still clips it.
    // A semicircle would reach y=2.8 (span 2.8).
    const planY = stair!.points.map((p) => -p.z);
    const span = Math.max(...planY) - Math.min(...planY);
    assert.ok(span > 2.45, `curve should clear the railing, span=${span}`);
    assert.ok(span < 2.78, `curve should stay under a semicircle, span=${span}`);
  });

  it("follows the full turning walk when a short kerb is the graph node", () => {
    const doc: FootprintsDocument = {
      schema_version: "1.0",
      model_id: "t",
      coordinate_system: "ifc_world_xy_metres",
      storeys: [
        { global_id: "S1", name: "L1", elevation: 0 },
        { global_id: "S2", name: "L2", elevation: 3 },
      ],
      spaces: [],
      doors: [],
      stairs: [
        {
          global_id: "SHORT",
          name: "Kerb",
          storey_global_id: "S1",
          polygon: [
            { x: -0.3, y: 0 },
            { x: 0.3, y: 0 },
            { x: 0.3, y: 2 },
            { x: -0.3, y: 2 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
          walk_path: [
            { x: 0, y: 0, z: 0.1 },
            { x: 0, y: 2, z: 1.2 },
          ],
          walk_path_method: "mesh_tread_slices",
        },
        {
          global_id: "FULL",
          name: "S1 LANDING",
          storey_global_id: "S1",
          polygon: [
            { x: -0.4, y: -0.2 },
            { x: 3.2, y: -0.2 },
            { x: 3.2, y: 2.2 },
            { x: -0.4, y: 2.2 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
          walk_path: [
            { x: 0, y: 0, z: 0.1 },
            { x: 0, y: 2, z: 1.3 },
            { x: 3, y: 2, z: 1.7 },
            { x: 3, y: 0, z: 2.95 },
          ],
          walk_path_method: "mesh_tread_slices",
        },
      ],
    };
    const tubes = buildNavmeshRouteTubePolylines({
      segments: [
        { storeyId: "S1", points: [{ x: 0, y: 0 }] },
        { storeyId: "S2", points: [{ x: 3, y: 0 }] },
      ],
      graphNodeIds: ["stair:SHORT"],
      footprints: doc,
      modelBounds: { ...localBounds, maxY: 12, maxX: 30 },
    });
    const stair = tubes!.find((s) => s.role === "stair");
    assert.ok(stair);
    const xs = stair!.points.map((p) => p.x);
    assert.ok(Math.max(...xs) - Math.min(...xs) > 2, "the shaft should follow the turning walk");
  });

  it("keeps the landing curve flatter than a semicircle", () => {
    const pad = halfTurnLanding({ spaceMaxY: 6, wall: null });
    pad.stairs!.push({
      global_id: "LAND",
      name: "Landing",
      storey_global_id: "S2",
      polygon: [
        { x: -0.6, y: 1.5 },
        { x: 3.8, y: 1.5 },
        { x: 3.8, y: 3.4 },
        { x: -0.6, y: 3.4 },
      ],
      incomplete: false,
      method: "ifc_placement_bbox",
    });
    const span = landingPlanSpan(pad);
    // Tips are 3.2 m apart at y=2. A semicircle would reach about y=3.6
    // (span 3.6). The default curve peaks near y=2.67.
    assert.ok(span > 2.4, `curve should bulge past the flight tips, span=${span}`);
    assert.ok(span < 2.9, `curve should stay under a semicircle, span=${span}`);
  });

  it("flattens the landing curve to stay off an outer wall", () => {
    const pad = halfTurnLanding({
      spaceMaxY: 6,
      wall: [
        { x: -0.2, y: 2.85 },
        { x: 3.6, y: 2.85 },
        { x: 3.6, y: 4.2 },
        { x: -0.2, y: 4.2 },
      ],
    });
    const span = landingPlanSpan(pad);
    // Default bulge reaches about y=2.67 and clips the wall at y=2.85.
    // A semicircle would reach about y=3.6. The curve flattens until it clears.
    assert.ok(span > 2.3, `curve should still bend, span=${span}`);
    assert.ok(span < 2.64, `curve should flatten off the wall, span=${span}`);
  });

  it("chains both rounds when one storey is taller than a flight", () => {
    const tall: FootprintsDocument = {
      schema_version: "1.0",
      model_id: "t",
      coordinate_system: "ifc_world_xy_metres",
      storeys: [
        { global_id: "S1", name: "L1", elevation: 0 },
        { global_id: "S2", name: "L2", elevation: 6 },
      ],
      spaces: [],
      doors: [],
      stairs: [
        {
          global_id: "FL_LO",
          name: "Lower",
          storey_global_id: "S1",
          polygon: [
            { x: -0.3, y: 0 },
            { x: 0.3, y: 0 },
            { x: 0.3, y: 2 },
            { x: -0.3, y: 2 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
          walk_path: [
            { x: 0, y: 0, z: 0.2 },
            { x: 0, y: 2, z: 2.8 },
          ],
          walk_path_method: "mesh_tread_slices",
        },
        {
          global_id: "FL_HI",
          name: "Upper",
          storey_global_id: "S1",
          polygon: [
            { x: 1.9, y: 0 },
            { x: 2.5, y: 0 },
            { x: 2.5, y: 2 },
            { x: 1.9, y: 2 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
          walk_path: [
            { x: 2.2, y: 2, z: 3.1 },
            { x: 2.2, y: 0, z: 5.8 },
          ],
          walk_path_method: "mesh_tread_slices",
        },
        {
          global_id: "LAND",
          name: "Landing",
          storey_global_id: "S1",
          polygon: [
            { x: -0.5, y: 1.5 },
            { x: 2.8, y: 1.5 },
            { x: 2.8, y: 3.3 },
            { x: -0.5, y: 3.3 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
          walk_path: [
            { x: 0, y: 0, z: 0.2 },
            { x: 0, y: 2, z: 2.8 },
          ],
          walk_path_method: "mesh_tread_slices",
        },
      ],
    };
    const tubes = buildNavmeshRouteTubePolylines({
      segments: [
        { storeyId: "S2", points: [{ x: 0, y: 0 }] },
        { storeyId: "S1", points: [{ x: 2.2, y: 0 }] },
      ],
      graphNodeIds: ["stair:FL_LO"],
      footprints: tall,
      modelBounds: { ...localBounds, maxY: 12 },
    });
    const stair = tubes!.find((s) => s.role === "stair");
    assert.ok(stair);
    const height = Math.max(...stair!.points.map((p) => p.y)) - Math.min(...stair!.points.map((p) => p.y));
    assert.ok(height > 4, `both rounds should climb the storey, height=${height}`);
    const xs = stair!.points.map((p) => p.x);
    assert.ok(Math.max(...xs) - Math.min(...xs) > 1.5, "the upper flight should stay in the shaft");
    assert.equal(tubes!.filter((s) => s.role === "floor").length, 2);
  });

  it("lifts Nordic-style survey elevations onto the mesh (not mm crush)", () => {
    // Sea Level at 0 has no spaces; building starts at Foundations ≈ 51 m.
    // After COORDINATE_TO_ORIGIN the mesh floor is near Y=0, so Level_01 (55.5)
    // must land near Y≈4.5+ε — not ~0.08 (false mm) or ~55 (sea-level datum).
    const nordic: FootprintsDocument = {
      ...footprints,
      storeys: [
        { global_id: "sea", name: "Sea Level", elevation: 0 },
        { global_id: "found", name: "Foundations", elevation: 51 },
        { global_id: "S1", name: "Level_01", elevation: 55.5 },
      ],
      spaces: [
        {
          global_id: "F0",
          name: "Foundation void",
          storey_global_id: "found",
          polygon: [
            { x: 0, y: 0 },
            { x: 2, y: 0 },
            { x: 2, y: 2 },
            { x: 0, y: 2 },
          ],
          incomplete: false,
          method: "ifc_placement_bbox",
        },
        ...footprints.spaces.map((s) => ({
          ...s,
          storey_global_id: "S1",
        })),
      ],
    };
    const meshBounds = {
      minX: -20,
      maxX: 20,
      minY: 0,
      maxY: 30,
      minZ: -20,
      maxZ: 20,
    };
    const pts = buildActiveStoreyRouteTubePoints({
      route,
      footprints: nordic,
      activeStoreyId: "S1",
      modelBounds: meshBounds,
    });
    assert.ok(pts && pts.length >= 2);
    const y = pts![0]!.y;
    assert.ok(
      y > 3 && y < 8,
      `expected Level_01 near mesh (~4.5+0.7), got y=${y}`,
    );
  });
});
