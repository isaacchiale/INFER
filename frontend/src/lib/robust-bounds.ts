import * as THREE from "three";

/**
 * A placement left in file millimetres lands hundreds of thousands of building
 * spans away. The 2D plan already ignores those points. The 3D bounds must too:
 * the route tube is placed from this box, and one far wall sends it off the model.
 */
export const MODEL_BOUNDS_SPAN_FACTOR = 20;

export type WorldAabb = {
  minX: number;
  maxX: number;
  minY: number;
  maxY: number;
  minZ: number;
  maxZ: number;
};

function centreOf(box: WorldAabb): [number, number, number] {
  return [
    0.5 * (box.minX + box.maxX),
    0.5 * (box.minY + box.maxY),
    0.5 * (box.minZ + box.maxZ),
  ];
}

function median(values: number[]): number {
  const sorted = values.slice().sort((a, b) => a - b);
  return sorted[Math.floor((sorted.length - 1) / 2)]!;
}

/** Union of the boxes that sit with the main cluster. A lone far box is dropped. */
export function robustUnion(
  boxes: WorldAabb[],
  spanFactor = MODEL_BOUNDS_SPAN_FACTOR,
): WorldAabb | null {
  const finite = boxes.filter((b) =>
    [b.minX, b.maxX, b.minY, b.maxY, b.minZ, b.maxZ].every((n) => Number.isFinite(n)),
  );
  if (!finite.length) return null;
  if (finite.length === 1) return finite[0]!;

  const centres = finite.map(centreOf);
  const origin: [number, number, number] = [
    median(centres.map((c) => c[0])),
    median(centres.map((c) => c[1])),
    median(centres.map((c) => c[2])),
  ];
  const distances = centres.map((c) =>
    Math.hypot(c[0] - origin[0], c[1] - origin[1], c[2] - origin[2]),
  );
  const typical = median(
    finite.map((b) =>
      0.5 *
      Math.hypot(b.maxX - b.minX, b.maxY - b.minY, b.maxZ - b.minZ),
    ),
  );
  const order = distances.map((d, i) => ({ d, i })).sort((a, b) => a.d - b.d);
  let cut = order.length;
  for (let k = 1; k < order.length; k++) {
    const prev = order[k - 1]!.d;
    const gap = order[k]!.d - prev;
    const base = Math.max(prev, typical, 25);
    if (gap > base * spanFactor) {
      cut = k;
      break;
    }
  }
  const kept = order.slice(0, cut).map((item) => finite[item.i]!);
  const use = kept.length ? kept : finite;

  let minX = Infinity;
  let minY = Infinity;
  let minZ = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  let maxZ = -Infinity;
  for (const b of use) {
    minX = Math.min(minX, b.minX);
    minY = Math.min(minY, b.minY);
    minZ = Math.min(minZ, b.minZ);
    maxX = Math.max(maxX, b.maxX);
    maxY = Math.max(maxY, b.maxY);
    maxZ = Math.max(maxZ, b.maxZ);
  }
  return { minX, maxX, minY, maxY, minZ, maxZ };
}

function pushBox(out: WorldAabb[], box: THREE.Box3) {
  if (box.isEmpty()) return;
  const { min, max } = box;
  if (![min.x, min.y, min.z, max.x, max.y, max.z].every((n) => Number.isFinite(n))) return;
  out.push({
    minX: min.x,
    maxX: max.x,
    minY: min.y,
    maxY: max.y,
    minZ: min.z,
    maxZ: max.z,
  });
}

/**
 * One world box per mesh, or per instance when the mesh is instanced.
 * A single merged mesh whose own box is enormous is split by its vertices,
 * so a few millimetre-placed corners cannot inflate the whole building.
 */
export function collectWorldAabbs(root: THREE.Object3D): WorldAabb[] {
  root.updateMatrixWorld(true);
  const out: WorldAabb[] = [];
  const local = new THREE.Box3();
  const world = new THREE.Box3();
  const matrix = new THREE.Matrix4();
  const corner = new THREE.Vector3();

  const addTransformed = (source: THREE.Box3, transform: THREE.Matrix4) => {
    world.makeEmpty();
    const { min, max } = source;
    for (const x of [min.x, max.x]) {
      for (const y of [min.y, max.y]) {
        for (const z of [min.z, max.z]) {
          corner.set(x, y, z).applyMatrix4(transform);
          world.expandByPoint(corner);
        }
      }
    }
    pushBox(out, world);
  };

  root.traverse((obj) => {
    const mesh = obj as THREE.Mesh;
    if (!mesh.isMesh || !mesh.geometry) return;
    const geometry = mesh.geometry;
    if (!geometry.boundingBox) geometry.computeBoundingBox();
    const bounds = geometry.boundingBox;
    if (!bounds || bounds.isEmpty()) return;

    const batched = mesh as THREE.Mesh & {
      isBatchedMesh?: boolean;
      maxGeometryCount?: number;
      getBoundingBoxAt?: (id: number, target: THREE.Box3) => THREE.Box3 | null;
      getMatrixAt?: (id: number, target: THREE.Matrix4) => THREE.Matrix4;
    };
    if (batched.isBatchedMesh && batched.getBoundingBoxAt && batched.getMatrixAt) {
      const count = batched.maxGeometryCount ?? 0;
      for (let id = 0; id < count; id++) {
        const item = batched.getBoundingBoxAt(id, local);
        if (!item || item.isEmpty()) continue;
        batched.getMatrixAt(id, matrix);
        matrix.premultiply(mesh.matrixWorld);
        addTransformed(item, matrix);
      }
      return;
    }

    const instanced = mesh as THREE.InstancedMesh;
    if (instanced.isInstancedMesh && instanced.count > 0) {
      for (let i = 0; i < instanced.count; i++) {
        instanced.getMatrixAt(i, matrix);
        matrix.premultiply(mesh.matrixWorld);
        addTransformed(bounds, matrix);
      }
      return;
    }

    const size = new THREE.Vector3();
    bounds.getSize(size);
    if (size.length() > 1000) {
      const positions = geometry.getAttribute("position");
      if (positions && positions.count > 1) {
        const step = Math.max(1, Math.floor(positions.count / 8000));
        const samples: WorldAabb[] = [];
        for (let i = 0; i < positions.count; i += step) {
          corner.fromBufferAttribute(positions, i).applyMatrix4(mesh.matrixWorld);
          samples.push({
            minX: corner.x,
            maxX: corner.x,
            minY: corner.y,
            maxY: corner.y,
            minZ: corner.z,
            maxZ: corner.z,
          });
        }
        const tight = robustUnion(samples);
        if (tight) out.push(tight);
        return;
      }
    }

    addTransformed(bounds, mesh.matrixWorld);
  });
  return out;
}

export function robustObjectBounds(root: THREE.Object3D): WorldAabb | null {
  return robustUnion(collectWorldAabbs(root));
}
