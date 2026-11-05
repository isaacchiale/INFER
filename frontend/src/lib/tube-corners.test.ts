import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { roundSharpCorners3 } from "./tube-corners.ts";

function turnDeg(
  a: { x: number; y: number; z: number },
  b: { x: number; y: number; z: number },
  c: { x: number; y: number; z: number },
): number {
  const ax = b.x - a.x;
  const ay = b.y - a.y;
  const az = b.z - a.z;
  const bx = c.x - b.x;
  const by = c.y - b.y;
  const bz = c.z - b.z;
  const la = Math.hypot(ax, ay, az);
  const lb = Math.hypot(bx, by, bz);
  const cos = Math.min(1, Math.max(-1, (ax * bx + ay * by + az * bz) / (la * lb)));
  return (Math.acos(cos) * 180) / Math.PI;
}

function maxTurn(points: { x: number; y: number; z: number }[]): number {
  let max = 0;
  for (let i = 1; i < points.length - 1; i++) {
    max = Math.max(max, turnDeg(points[i - 1]!, points[i]!, points[i + 1]!));
  }
  return max;
}

describe("roundSharpCorners3", () => {
  it("turns a right angle into a short arc that leaves the corner", () => {
    const corner = { x: 10, y: 1, z: 0 };
    const rounded = roundSharpCorners3([
      { x: 0, y: 1, z: 0 },
      corner,
      { x: 10, y: 1, z: 10 },
    ]);
    assert.ok(rounded.length > 4, `expected arc samples, got ${rounded.length}`);
    assert.ok(maxTurn(rounded) < 22, `arc still kinks at ${maxTurn(rounded).toFixed(1)}°`);
    const nearest = Math.min(
      ...rounded.map((p) => Math.hypot(p.x - corner.x, p.y - corner.y, p.z - corner.z)),
    );
    assert.ok(nearest > 0.08 && nearest < 0.25, `cut distance ${nearest.toFixed(3)} m`);
    for (const p of rounded) {
      assert.ok(p.x < 10.02, `arc crossed past the corner in x (${p.x})`);
      assert.ok(p.z > -0.02, `arc crossed past the corner in z (${p.z})`);
      assert.ok(Math.abs(p.y - 1) < 0.02, `arc left the floor plane (${p.y})`);
    }
  });

  it("rounds a densely sampled corner by gathering the straight run", () => {
    const points = [];
    for (let x = 0; x <= 10; x += 0.2) points.push({ x, y: 1, z: 0 });
    for (let z = 0.2; z <= 10; z += 0.2) points.push({ x: 10, y: 1, z });
    const rounded = roundSharpCorners3(points);
    assert.ok(maxTurn(rounded) < 22, `dense corner still kinks at ${maxTurn(rounded).toFixed(1)}°`);
    const corner = { x: 10, y: 1, z: 0 };
    const nearest = Math.min(
      ...rounded.map((p) => Math.hypot(p.x - corner.x, p.y - corner.y, p.z - corner.z)),
    );
    assert.ok(nearest > 0.08, `dense corner was not cut (${nearest.toFixed(3)} m)`);
  });

  it("rounds a corridor whose resampled cells wobble a few degrees", () => {
    const points = [];
    for (let i = 0; i <= 30; i++) {
      const x = i * 0.2;
      points.push({ x, y: 1, z: Math.sin(i) * 0.02 });
    }
    const corner = points[points.length - 1]!;
    for (let i = 1; i <= 30; i++) {
      points.push({ x: corner.x + Math.sin(i) * 0.02, y: 1, z: i * 0.2 });
    }
    const rounded = roundSharpCorners3(points);
    const nearest = Math.min(
      ...rounded.map((p) => Math.hypot(p.x - corner.x, p.y - corner.y, p.z - corner.z)),
    );
    assert.ok(nearest > 0.08, `wobbly corridor kept the kink (${nearest.toFixed(3)} m)`);
    assert.ok(maxTurn(rounded) < 28, `wobbly corridor still kinks at ${maxTurn(rounded).toFixed(1)}°`);
  });

  it("rounds a short doorway corner instead of leaving the elbow", () => {
    const rounded = roundSharpCorners3([
      { x: 0, y: 1, z: 0 },
      { x: 0.35, y: 1, z: 0 },
      { x: 0.35, y: 1, z: 0.35 },
    ]);
    assert.ok(maxTurn(rounded) < 40, `short corner still kinks at ${maxTurn(rounded).toFixed(1)}°`);
  });

  it("leaves a shallow bend alone", () => {
    const points = [
      { x: 0, y: 1, z: 0 },
      { x: 5, y: 1, z: 0 },
      { x: 10, y: 1, z: 0.4 },
    ];
    const rounded = roundSharpCorners3(points);
    assert.equal(rounded.length, points.length);
    assert.deepEqual(rounded[1], points[1]);
  });
});
