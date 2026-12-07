import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { legacyNestedParentIds, type NestedProbeSpace } from "./legacy-nested.ts";

function box(
  id: string,
  x0: number,
  y0: number,
  x1: number,
  y1: number,
): NestedProbeSpace {
  return {
    global_id: id,
    storey_global_id: "S1",
    polygon: [
      { x: x0, y: y0 },
      { x: x1, y: y0 },
      { x: x1, y: y1 },
      { x: x0, y: y1 },
    ],
  };
}

describe("legacyNestedParentIds", () => {
  it("flags a parent whose only contained child covers less than half", () => {
    const parent = box("parent", 0, 0, 10, 10);
    const child = box("child", 1, 1, 3, 3);
    const ids = legacyNestedParentIds([parent, child]);
    assert.deepEqual([...ids], ["parent"]);
  });

  it("skips a parent whose contained children cover at least half", () => {
    const parent = box("parent", 0, 0, 10, 10);
    const child = box("child", 1, 1, 9, 9);
    const ids = legacyNestedParentIds([parent, child]);
    assert.equal(ids.size, 0);
  });

  it("skips a room that only sits beside the parent", () => {
    const parent = box("parent", 0, 0, 10, 10);
    const neighbour = box("neighbour", 11, 0, 13, 2);
    const ids = legacyNestedParentIds([parent, neighbour]);
    assert.equal(ids.size, 0);
  });
});
