import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { pointInSpace } from "./geometric-path.ts";
import {
  buildDistanceHeatGrid,
  maxBuildingWalkMetres,
  type DistanceHeatGrid,
} from "./distance-heat-grid.ts";

function metresAt(grid: DistanceHeatGrid, x: number, y: number): number {
  const ix = Math.floor((x - grid.bounds.minX) / grid.cellM);
  const iy = Math.floor((y - grid.bounds.minY) / grid.cellM);
  if (ix < 0 || iy < 0 || ix >= grid.cellWidth || iy >= grid.cellHeight) return NaN;
  return grid.cellMetres[iy * grid.cellWidth + ix]!;
}

describe("buildDistanceHeatGrid", () => {
  it("is nearer the door than the far side of the same room", () => {
    const grid = buildDistanceHeatGrid(
      [{ spaceId: "room", polygon: rect(0, 0, 10, 4) }],
      [{ x: 0, y: 2, metresToExit: 0, spaceIds: ["room"] }],
    );
    assert.ok(grid);
    const near = metresAt(grid, 0.5, 2);
    const far = metresAt(grid, 9.5, 2);
    // Blur lifts the doorway cell a little; the far side must still read much farther.
    assert.ok(near < 3.5, `near door ${near}`);
    assert.ok(far > near + 4, `far ${far} vs near ${near}`);
  });

  it("walks around an L instead of cutting across the missing corner", () => {
    // Bottom arm y=0..2, left arm x=0..2. Opening at the right end of the bottom arm.
    const grid = buildDistanceHeatGrid(
      [
        {
          spaceId: "L",
          polygon: [
            { x: 0, y: 0 },
            { x: 6, y: 0 },
            { x: 6, y: 2 },
            { x: 2, y: 2 },
            { x: 2, y: 6 },
            { x: 0, y: 6 },
          ],
        },
      ],
      [{ x: 5.5, y: 1, metresToExit: 0, spaceIds: ["L"] }],
    );
    assert.ok(grid);
    const byDoor = metresAt(grid, 5.5, 1);
    const around = metresAt(grid, 0.5, 5.5);
    const straight = Math.hypot(5.5 - 0.5, 1 - 5.5);
    assert.ok(byDoor < 3, `by door ${byDoor}`);
    assert.ok(around > straight + 1, `grid ${around} should beat straight-line ${straight}`);
  });

  it("does not blur one room's distance into the room next door", () => {
    const grid = buildDistanceHeatGrid(
      [
        { spaceId: "A", polygon: rect(0, 0, 10, 4) },
        { spaceId: "B", polygon: rect(10, 0, 20, 4) },
      ],
      [
        { x: 0, y: 2, metresToExit: 0, spaceIds: ["A"] },
        { x: 10, y: 2, metresToExit: 40, spaceIds: ["B"] },
      ],
    );
    assert.ok(grid);
    const edgeA = metresAt(grid, 9.5, 2);
    const edgeB = metresAt(grid, 10.5, 2);
    assert.ok(edgeA < 15, `room A edge picked up B: ${edgeA}`);
    assert.ok(edgeB > 35, `room B edge picked up A: ${edgeB}`);
  });

  it("leaves a courtyard hole empty and still colours the room around it", () => {
    const grid = buildDistanceHeatGrid(
      [
        {
          spaceId: "court",
          polygon: rect(0, 0, 10, 10),
          holes: [rect(4, 4, 6, 6)],
        },
      ],
      [{ x: 0, y: 5, metresToExit: 0, spaceIds: ["court"] }],
    );
    assert.ok(grid);
    assert.ok(!Number.isFinite(metresAt(grid, 5, 5)), "hole should be empty");
    assert.ok(Number.isFinite(metresAt(grid, 1, 1)));
    assert.ok(grid.circles.some((c) => c.x < 3 && c.y < 3));
    assert.ok(!grid.circles.some((c) => c.x > 4 && c.x < 6 && c.y > 4 && c.y < 6));
  });

  it("paints a room with no opening at the top of the scale", () => {
    const grid = buildDistanceHeatGrid(
      [
        { spaceId: "open", polygon: rect(0, 0, 4, 4) },
        { spaceId: "shut", polygon: rect(6, 0, 10, 4) },
      ],
      [{ x: 0, y: 2, metresToExit: 0, spaceIds: ["open"] }],
      { unreachableSpaceIds: new Set(["shut"]) },
    );
    assert.ok(grid);
    assert.ok(grid.circles.some((c) => c.x < 4));
    assert.ok(!grid.circles.some((c) => c.x > 6));
    assert.ok(!grid.sampleMetres.has("shut"));
    assert.ok(grid.sampleMetres.has("open"));
  });

  it("lets a room inside a parent space keep its own distance", () => {
    // Parent covers both; the child's only opening is far from any exit.
    const grid = buildDistanceHeatGrid(
      [
        { spaceId: "parent", polygon: rect(0, 0, 20, 10) },
        { spaceId: "child", polygon: rect(12, 2, 18, 8) },
      ],
      [
        { x: 0, y: 5, metresToExit: 0, spaceIds: ["parent"] },
        { x: 12, y: 5, metresToExit: 50, spaceIds: ["child"] },
      ],
    );
    assert.ok(grid);
    const inChild = grid.circles.filter((c) => c.x > 12 && c.x < 18 && c.y > 2 && c.y < 8);
    assert.ok(inChild.length > 0);
    for (const c of inChild) assert.ok(c.metres >= 50, `parent circle leaked into child: ${c.metres}`);
  });

  it("drops circles inside a rotated room, not only on axis-aligned cell centres", () => {
    const angle = 0.7;
    const poly = rect(0, 0, 12, 2.2).map((p) => rot(p, angle));
    const door = rot({ x: 0.3, y: 1.1 }, angle);
    const grid = buildDistanceHeatGrid([{ spaceId: "rot", polygon: poly }], [
      { x: door.x, y: door.y, metresToExit: 0, spaceIds: ["rot"] },
    ]);
    assert.ok(grid);
    assert.ok(grid.circles.length >= 6, `only ${grid.circles.length} circles`);
    for (const c of grid.circles) {
      assert.ok(pointInSpace(c.x, c.y, poly), `circle outside the room at ${c.x},${c.y}`);
    }
  });
});

describe("maxBuildingWalkMetres", () => {
  it("uses the farthest walk in the building, not the farthest on one floor", () => {
    const near = {
      regions: [{ spaceId: "near", polygon: rect(0, 0, 4, 4) }],
      openings: [{ x: 0, y: 2, metresToExit: 0, spaceIds: ["near"] }],
    };
    const far = {
      regions: [{ spaceId: "far", polygon: rect(0, 0, 4, 4) }],
      openings: [{ x: 0, y: 2, metresToExit: 40, spaceIds: ["far"] }],
    };
    const nearOnly = maxBuildingWalkMetres([near]);
    const building = maxBuildingWalkMetres([near, far]);
    assert.ok(nearOnly < 8, `near floor ${nearOnly}`);
    assert.ok(building > nearOnly + 30, `building ${building} vs floor ${nearOnly}`);
  });
});

function rot(p: { x: number; y: number }, angle: number) {
  const c = Math.cos(angle);
  const s = Math.sin(angle);
  return { x: p.x * c - p.y * s, y: p.x * s + p.y * c };
}

function rect(x0: number, y0: number, x1: number, y1: number) {
  return [
    { x: x0, y: y0 },
    { x: x1, y: y0 },
    { x: x1, y: y1 },
    { x: x0, y: y1 },
  ];
}
