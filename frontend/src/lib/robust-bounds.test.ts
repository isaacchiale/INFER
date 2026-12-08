import assert from "node:assert/strict";
import { describe, it } from "node:test";
import * as THREE from "three";
import { robustObjectBounds, robustUnion, type WorldAabb } from "./robust-bounds.ts";

function box(minX: number, minY: number, minZ: number, maxX: number, maxY: number, maxZ: number): WorldAabb {
  return { minX, minY, minZ, maxX, maxY, maxZ };
}

function cornerMesh(x: number, y: number, z: number): THREE.Mesh {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute(
    "position",
    new THREE.Float32BufferAttribute([x, y, z, x + 2, y + 3, z, x, y, z + 2], 3),
  );
  geometry.computeBoundingBox();
  return new THREE.Mesh(geometry);
}

describe("robustUnion", () => {
  it("drops a placement that sits millions of metres off the building", () => {
    const union = robustUnion([
      box(0, 0, 0, 8, 3, 6),
      box(10, 0, 0, 18, 3, 6),
      box(20, 3, 0, 28, 6, 6),
      box(1e7, -1e7, 0, 1e7 + 4, -1e7 + 3, 4),
    ]);
    assert.ok(union);
    assert.ok(union.maxX < 100);
    assert.ok(union.minY > -1);
  });

  it("keeps a second block a short walk away", () => {
    const union = robustUnion([
      box(0, 0, 0, 20, 12, 20),
      box(80, 0, 0, 100, 12, 20),
    ]);
    assert.ok(union);
    assert.equal(union.minX, 0);
    assert.equal(union.maxX, 100);
  });
});

describe("robustObjectBounds", () => {
  it("ignores an instanced wall whose matrix is still in millimetres", () => {
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute(
      "position",
      new THREE.Float32BufferAttribute([0, 0, 0, 2, 3, 0, 0, 0, 2], 3),
    );
    geometry.computeBoundingBox();
    const instances = new THREE.InstancedMesh(geometry, new THREE.MeshBasicMaterial(), 3);
    const matrix = new THREE.Matrix4();
    instances.setMatrixAt(0, matrix.identity());
    instances.setMatrixAt(1, matrix.makeTranslation(12, 0, 0));
    instances.setMatrixAt(2, matrix.makeTranslation(1e7, -1e7, 0));
    const group = new THREE.Group();
    group.add(instances);
    const bounds = robustObjectBounds(group);
    assert.ok(bounds);
    assert.ok(bounds.maxX < 100);
    assert.ok(bounds.minY > -1);
  });

  it("ignores millimetre corners welded into one mesh", () => {
    const geometry = new THREE.BufferGeometry();
    const positions = [0, 0, 0, 4, 3, 0, 8, 0, 4, 1e7, -1e7, 0];
    geometry.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
    geometry.computeBoundingBox();
    const group = new THREE.Group();
    group.add(new THREE.Mesh(geometry));
    const bounds = robustObjectBounds(group);
    assert.ok(bounds);
    assert.ok(bounds.maxX < 100);
    assert.ok(bounds.minY > -1);
  });

  it("reads ordinary meshes", () => {
    const group = new THREE.Group();
    group.add(cornerMesh(0, 0, 0), cornerMesh(6, 0, 0));
    const bounds = robustObjectBounds(group);
    assert.ok(bounds);
    assert.equal(bounds.minX, 0);
    assert.equal(bounds.maxX, 8);
    assert.equal(bounds.maxY, 3);
  });
});
