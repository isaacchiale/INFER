import assert from "node:assert/strict";
import { describe, it } from "node:test";
import * as THREE from "three";
import { buildNavmeshObjects, type NavmeshBatchRegion } from "./navmesh-batch.ts";

function square(x: number, z: number, y: number, size = 2): NavmeshBatchRegion {
  return {
    id: `${x}:${z}:${y}`,
    vertices: [
      { x, y, z },
      { x: x + size, y, z },
      { x: x + size, y, z: z + size },
      { x, y, z: z + size },
    ],
  };
}

describe("buildNavmeshObjects", () => {
  it("merges rooms on one floor into one fill and one outline", () => {
    const objects = buildNavmeshObjects(
      [square(0, 0, 3), square(10, 0, 3)],
      [],
    );
    const fills = objects.filter((obj) => obj.name === "navmesh-floor");
    const edges = objects.filter((obj) => obj.name === "navmesh-floor-edge");
    assert.equal(fills.length, 1);
    assert.equal(edges.length, 1);
    const fill = fills[0] as THREE.Mesh;
    const one = buildNavmeshObjects([square(0, 0, 3)], []);
    const oneFill = one.find((obj) => obj.name === "navmesh-floor") as THREE.Mesh;
    const mergedCount = fill.geometry.getAttribute("position").count;
    const singleCount = oneFill.geometry.getAttribute("position").count;
    assert.equal(mergedCount, singleCount * 2);
    const line = edges[0] as THREE.LineSegments;
    // Two squares, four edges each, two vertices per edge.
    assert.equal(line.geometry.getAttribute("position").count, 16);
    assert.equal(fill.frustumCulled, true);
    assert.equal(line.frustumCulled, true);
    for (const obj of [...objects, ...one]) {
      obj.traverse((child) => {
        const mesh = child as THREE.Mesh;
        mesh.geometry?.dispose();
        const mat = mesh.material;
        if (Array.isArray(mat)) mat.forEach((m) => m.dispose());
        else mat?.dispose();
      });
    }
  });

  it("keeps each storey as its own fill", () => {
    const objects = buildNavmeshObjects([square(0, 0, 0), square(0, 0, 3)], []);
    const fills = objects.filter((obj) => obj.name === "navmesh-floor");
    assert.equal(fills.length, 2);
    for (const obj of objects) {
      obj.traverse((child) => {
        const mesh = child as THREE.Mesh;
        mesh.geometry?.dispose();
        const mat = mesh.material;
        if (!mat) return;
        if (Array.isArray(mat)) mat.forEach((m) => m.dispose());
        else mat.dispose();
      });
    }
  });

  it("batches portals by colour and places them above the point", () => {
    const objects = buildNavmeshObjects(
      [],
      [
        { id: "a", kind: "space", point: { x: 1, y: 2, z: 3 } },
        { id: "b", kind: "space", point: { x: 4, y: 2, z: 5 } },
        { id: "c", kind: "door", inferred: true, point: { x: 0, y: 2, z: 0 } },
      ],
    );
    const markers = objects.filter((obj) => obj instanceof THREE.InstancedMesh) as THREE.InstancedMesh[];
    assert.equal(markers.length, 2);
    const counts = markers.map((mesh) => mesh.count).sort((a, b) => a - b);
    assert.deepEqual(counts, [1, 2]);
    const green = markers.find((mesh) => mesh.count === 2)!;
    const matrix = new THREE.Matrix4();
    const position = new THREE.Vector3();
    green.getMatrixAt(0, matrix);
    position.setFromMatrixPosition(matrix);
    assert.ok(Math.abs(position.y - 2.15) < 1e-6);
    assert.equal(green.geometry, markers.find((mesh) => mesh.count === 1)!.geometry);
    const geometries = new Set<THREE.BufferGeometry>();
    const materials = new Set<THREE.Material>();
    for (const mesh of markers) {
      geometries.add(mesh.geometry);
      const mat = mesh.material;
      if (Array.isArray(mat)) mat.forEach((m) => materials.add(m));
      else materials.add(mat);
    }
    for (const geometry of geometries) geometry.dispose();
    for (const material of materials) material.dispose();
  });
});
