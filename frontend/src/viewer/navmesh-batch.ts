/**
 * Batched 3D navmesh. One fill and one outline per floor, and one instanced
 * sphere mesh per portal colour. The IFC view stays smooth with the whole
 * building on screen because Fragments submits a few large buffers; a mesh
 * per room does not.
 */

import * as THREE from "three";
import { LEGEND } from "@/lib/legend-colors";

export type NavmeshBatchRegion = {
  id: string;
  /** Ring in Three metres (Y-up). */
  vertices: Array<{ x: number; y: number; z: number }>;
  holes?: Array<Array<{ x: number; y: number; z: number }>>;
};

export type NavmeshBatchPortal = {
  id: string;
  kind: "door" | "space" | "exit";
  /** Door: false = IFC, true = geometry heal. */
  inferred?: boolean;
  point: { x: number; y: number; z: number };
};

const PORTAL_RADIUS_M = 0.25;
const EDGE_LIFT_M = 0.02;

function floorKey(vertices: ReadonlyArray<{ y: number }>): number {
  let y = 0;
  for (const v of vertices) y += v.y;
  return Math.round((y / vertices.length) * 1000);
}

function portalColor(portal: NavmeshBatchPortal): number {
  const hex =
    portal.kind === "exit"
      ? LEGEND.exit
      : portal.kind === "space"
        ? LEGEND.spaceHeal
        : portal.inferred
          ? LEGEND.doorHeal
          : LEGEND.ifcDoor;
  return parseInt(hex.replace("#", ""), 16);
}

/** Triangulated room fill. Same X/–Z shape mapping the per-room meshes used. */
function regionFillGeometry(region: NavmeshBatchRegion): THREE.BufferGeometry | null {
  if (region.vertices.length < 3) return null;
  const shape = new THREE.Shape();
  const first = region.vertices[0]!;
  shape.moveTo(first.x, -first.z);
  for (let i = 1; i < region.vertices.length; i++) {
    const v = region.vertices[i]!;
    shape.lineTo(v.x, -v.z);
  }
  shape.closePath();
  for (const hole of region.holes ?? []) {
    if (hole.length < 3) continue;
    const path = new THREE.Path();
    path.moveTo(hole[0]!.x, -hole[0]!.z);
    for (let i = 1; i < hole.length; i++) {
      path.lineTo(hole[i]!.x, -hole[i]!.z);
    }
    path.closePath();
    shape.holes.push(path);
  }
  const geom = new THREE.ShapeGeometry(shape);
  const index = geom.getIndex();
  if (!index || index.count < 3) {
    geom.dispose();
    return null;
  }
  let y = 0;
  for (const v of region.vertices) y += v.y;
  const avgY = y / region.vertices.length;
  const pos = geom.getAttribute("position");
  for (let i = 0; i < pos.count; i++) {
    const x = pos.getX(i);
    const zShape = pos.getY(i);
    pos.setXYZ(i, x, avgY, -zShape);
  }
  pos.needsUpdate = true;
  return geom;
}

function mergeFills(geoms: THREE.BufferGeometry[]): THREE.BufferGeometry | null {
  let vertCount = 0;
  let indexCount = 0;
  for (const geom of geoms) {
    vertCount += geom.getAttribute("position").count;
    indexCount += geom.getIndex()!.count;
  }
  if (vertCount === 0 || indexCount === 0) return null;
  const positions = new Float32Array(vertCount * 3);
  const indices = new Uint32Array(indexCount);
  let vertexOffset = 0;
  let indexOffset = 0;
  for (const geom of geoms) {
    const pos = geom.getAttribute("position");
    for (let i = 0; i < pos.count; i++) {
      const o = (vertexOffset + i) * 3;
      positions[o] = pos.getX(i);
      positions[o + 1] = pos.getY(i);
      positions[o + 2] = pos.getZ(i);
    }
    const index = geom.getIndex()!;
    for (let i = 0; i < index.count; i++) {
      indices[indexOffset++] = index.getX(i) + vertexOffset;
    }
    vertexOffset += pos.count;
    geom.dispose();
  }
  const merged = new THREE.BufferGeometry();
  merged.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  merged.setIndex(new THREE.BufferAttribute(indices, 1));
  merged.computeVertexNormals();
  merged.computeBoundingSphere();
  return merged;
}

function outlineGeometry(regions: readonly NavmeshBatchRegion[]): THREE.BufferGeometry | null {
  const positions: number[] = [];
  for (const region of regions) {
    const ring = region.vertices;
    if (ring.length < 2) continue;
    let y = 0;
    for (const v of ring) y += v.y;
    const edgeY = y / ring.length + EDGE_LIFT_M;
    for (let i = 0; i < ring.length; i++) {
      const a = ring[i]!;
      const b = ring[(i + 1) % ring.length]!;
      positions.push(a.x, edgeY, a.z, b.x, edgeY, b.z);
    }
  }
  if (positions.length < 6) return null;
  const geom = new THREE.BufferGeometry();
  geom.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
  geom.computeBoundingSphere();
  return geom;
}

/**
 * Scene objects for one navmesh snapshot. Fills share one material, outlines
 * share another, and each portal colour is a single instanced mesh.
 */
export function buildNavmeshObjects(
  regions: readonly NavmeshBatchRegion[],
  portals: readonly NavmeshBatchPortal[],
): THREE.Object3D[] {
  const out: THREE.Object3D[] = [];
  const floors = new Map<number, NavmeshBatchRegion[]>();
  for (const region of regions) {
    if (region.vertices.length < 3) continue;
    const key = floorKey(region.vertices);
    const list = floors.get(key);
    if (list) list.push(region);
    else floors.set(key, [region]);
  }

  const fillMat = new THREE.MeshBasicMaterial({
    color: 0x94a3b8,
    transparent: true,
    opacity: 0.35,
    side: THREE.DoubleSide,
    depthWrite: false,
  });
  const edgeMat = new THREE.LineBasicMaterial({
    color: 0x64748b,
    transparent: true,
    opacity: 0.95,
  });
  let usedFill = false;
  let usedEdge = false;

  for (const group of floors.values()) {
    const fills: THREE.BufferGeometry[] = [];
    for (const region of group) {
      const geom = regionFillGeometry(region);
      if (geom) fills.push(geom);
    }
    const merged = fills.length ? mergeFills(fills) : null;
    if (merged) {
      const mesh = new THREE.Mesh(merged, fillMat);
      mesh.name = "navmesh-floor";
      mesh.renderOrder = 2;
      out.push(mesh);
      usedFill = true;
    }
    const edges = outlineGeometry(group);
    if (edges) {
      const line = new THREE.LineSegments(edges, edgeMat);
      line.name = "navmesh-floor-edge";
      line.renderOrder = 3;
      out.push(line);
      usedEdge = true;
    }
  }
  if (!usedFill) fillMat.dispose();
  if (!usedEdge) edgeMat.dispose();

  const byColor = new Map<number, NavmeshBatchPortal[]>();
  for (const portal of portals) {
    const color = portalColor(portal);
    const list = byColor.get(color);
    if (list) list.push(portal);
    else byColor.set(color, [portal]);
  }
  if (byColor.size === 0) return out;

  const sphere = new THREE.SphereGeometry(PORTAL_RADIUS_M, 12, 10);
  const box = new THREE.Box3();
  const dummy = new THREE.Object3D();
  let placed = 0;
  for (const [color, list] of byColor) {
    const mesh = new THREE.InstancedMesh(
      sphere,
      new THREE.MeshBasicMaterial({ color }),
      list.length,
    );
    mesh.name = "navmesh-portals";
    mesh.renderOrder = 4;
    for (let i = 0; i < list.length; i++) {
      const p = list[i]!.point;
      dummy.position.set(p.x, p.y + 0.15, p.z);
      dummy.scale.set(1, 1, 1);
      dummy.rotation.set(0, 0, 0);
      dummy.updateMatrix();
      mesh.setMatrixAt(i, dummy.matrix);
      box.expandByPoint(dummy.position);
      placed += 1;
    }
    mesh.instanceMatrix.needsUpdate = true;
    out.push(mesh);
  }
  if (placed === 0) {
    sphere.dispose();
    return out;
  }
  // InstancedMesh frustum test uses the geometry sphere, not each instance.
  // Expand it to every portal so a floor off-camera can still drop the batch,
  // and a floor on-camera is not culled because the sphere sits at the origin.
  box.expandByScalar(PORTAL_RADIUS_M);
  sphere.boundingSphere = box.getBoundingSphere(new THREE.Sphere());
  return out;
}
