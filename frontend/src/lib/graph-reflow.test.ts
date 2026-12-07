import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  LAYOUT_GUTTER_X,
  LAYOUT_NODE_W,
  floorOriginY,
  floorReflowCenters,
  layoutMemberEntries,
  memberSprings,
  placedMemberTopLefts,
  rightHandGrid,
} from "./graph-layout.ts";

describe("removed rooms", () => {
  it("stacks them in a grid to the right of the circle", () => {
    const slots = rightHandGrid(
      [
        { x: 100, y: 40, w: 72, h: 72 },
        { x: 200, y: 80, w: 72, h: 72 },
      ],
      [
        { id: "space:B", label: "B", w: 72, h: 72 },
        { id: "space:A", label: "A", w: 72, h: 72 },
      ],
    );
    assert.equal(slots[0]?.id, "space:A");
    assert.equal(slots[1]?.id, "space:B");
    assert.ok((slots[0]?.x ?? 0) >= 200 + 72);
    assert.ok((slots[1]?.y ?? 0) > (slots[0]?.y ?? 0));
    assert.equal(slots[0]?.x, slots[1]?.x);
  });

  it("keeps a recomputed room on the same band", () => {
    assert.equal(floorOriginY([48, 120], 4), 0);
    const placed = placedMemberTopLefts([["space:A", { x: 10, y: 10 }]], 0, 4);
    assert.equal(placed[0]?.x, LAYOUT_GUTTER_X);
    assert.equal(placed[0]?.y, 48);
  });

  it("moves the stair column to the right of the rooms that remain", () => {
    const moves = floorReflowCenters({
      nodes: [
        {
          id: "space:A",
          kind: "space",
          x: LAYOUT_GUTTER_X,
          y: 48,
          w: LAYOUT_NODE_W,
          h: LAYOUT_NODE_W,
          storeyId: "S",
        },
        { id: "stair:1", kind: "stair", x: 900, y: 48, w: 88, h: 48, storeyId: "S" },
      ],
      storeyId: "S",
      parkedIds: new Set(["space:Z"]),
      local: [["space:A", { x: 0, y: 0 }]],
      hops: [],
    });
    const room = moves.find((move) => move.id === "space:A");
    const stair = moves.find((move) => move.id === "stair:1");
    assert.ok(room);
    assert.ok(stair);
    assert.ok(stair.x > room.x);
    assert.equal(
      moves.some((move) => move.id === "space:Z"),
      false,
    );
  });

  it("drops a parked room and a disabled link out of the springs", () => {
    const springs = memberSprings(
      [
        { id: "e1", source: "space:A", target: "space:B", vertical: false },
        { id: "e2", source: "space:B", target: "space:C", vertical: false },
        { id: "e3", source: "space:A", target: "stair:1", vertical: true },
      ],
      new Set(["space:A", "space:B"]),
      new Set(["e1"]),
    );
    assert.deepEqual(springs, []);
  });

  it("gives every remaining room a position, and the same set twice matches", () => {
    const edges = [
      { source: "space:A", target: "space:B" },
      { source: "space:B", target: "space:C" },
    ];
    const once = layoutMemberEntries("m", ["space:A", "space:B", "space:C"], edges);
    const twice = layoutMemberEntries("m", ["space:C", "space:A", "space:B"], edges);
    assert.equal(once.length, 3);
    assert.deepEqual(once, twice);
  });
});
