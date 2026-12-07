import * as THREE from "three";

/** Round a corner sharper than this. Gentler bends are left as drawn. */
const MIN_TURN_RAD = (18 * Math.PI) / 180;
/** A turn this sharp is a reversal; an arc there would loop. */
const MAX_TURN_RAD = Math.PI - 0.12;
/** Smallest centreline radius that still reads as round beside a 0.14 m tube. */
const MIN_RADIUS_M = 0.16;
/** Largest radius. The bend stays local instead of bowing across the room. */
const MAX_RADIUS_M = 0.45;
/** Arc sample spacing (metres). Chord error at the max radius is about 2 mm. */
const SAMPLE_M = 0.06;
/**
 * A resampled corridor wobbles a few degrees per cell. A leg still counts as
 * straight while it stays within this of the corner's own incoming/outgoing
 * heading, so that wobble does not cancel the arc.
 */
const LEG_SLACK_RAD = (22 * Math.PI) / 180;

type Vec = { x: number; y: number; z: number };

function turnAngle(a: THREE.Vector3, b: THREE.Vector3, c: THREE.Vector3): number {
  const vin = new THREE.Vector3().subVectors(b, a);
  const vout = new THREE.Vector3().subVectors(c, b);
  const la = vin.length();
  const lb = vout.length();
  if (la < 1e-8 || lb < 1e-8) return 0;
  const cos = Math.min(1, Math.max(-1, vin.dot(vout) / (la * lb)));
  return Math.acos(cos);
}

function headingSlack(step: THREE.Vector3, dir: THREE.Vector3): number {
  const sl = step.length();
  if (sl < 1e-8) return 0;
  return Math.acos(Math.min(1, Math.max(-1, dir.dot(step) / sl)));
}

/** Length of the outgoing leg, ignoring cell-to-cell wobble along the same heading. */
function straightRunForward(src: THREE.Vector3[], i: number): number {
  const dir = new THREE.Vector3().subVectors(src[i + 1]!, src[i]!);
  if (dir.lengthSq() < 1e-8) return 0;
  dir.normalize();
  let len = 0;
  let prev = src[i]!;
  const cap = MAX_RADIUS_M * 4;
  for (let idx = i + 1; idx < src.length; idx++) {
    const step = new THREE.Vector3().subVectors(src[idx]!, prev);
    const sl = step.length();
    if (sl < 1e-8) {
      prev = src[idx]!;
      continue;
    }
    if (idx > i + 1 && headingSlack(step, dir) > LEG_SLACK_RAD) break;
    len += sl;
    prev = src[idx]!;
    if (len >= cap) return cap;
  }
  return len;
}

/** Length of the incoming leg, from `corner` back through `out`. */
function stableBackLength(out: THREE.Vector3[], corner: THREE.Vector3): number {
  const end = out[out.length - 1]!;
  const dir = new THREE.Vector3().subVectors(end, corner);
  const pending = dir.length();
  if (pending < 1e-8) return 0;
  dir.normalize();
  let len = pending;
  let prev = end;
  const cap = MAX_RADIUS_M * 4;
  for (let idx = out.length - 2; idx >= 0; idx--) {
    const step = new THREE.Vector3().subVectors(out[idx]!, prev);
    const sl = step.length();
    if (sl < 1e-8) {
      prev = out[idx]!;
      continue;
    }
    if (headingSlack(step, dir) > LEG_SLACK_RAD) break;
    len += sl;
    prev = out[idx]!;
    if (len >= cap) return cap;
  }
  return len;
}

/**
 * Point `dist` metres back from `corner` along `out` (which ends at the vertex
 * before the corner). `keep` is how much of `out` to retain before that point.
 */
function pointBackFromCorner(
  out: THREE.Vector3[],
  corner: THREE.Vector3,
  dist: number,
): { point: THREE.Vector3; keep: number } | null {
  const end = out[out.length - 1]!;
  const pending = end.distanceTo(corner);
  if (dist <= pending + 1e-8) {
    const t = pending < 1e-8 ? 0 : dist / pending;
    return { point: corner.clone().lerp(end, t), keep: out.length };
  }
  let remain = dist - pending;
  for (let idx = out.length - 1; idx > 0; idx--) {
    const seg = out[idx]!.distanceTo(out[idx - 1]!);
    if (seg < 1e-8) continue;
    if (seg + 1e-8 >= remain) {
      const t = remain / seg;
      const point = out[idx]!.clone().lerp(out[idx - 1]!, t);
      const keep = t > 1 - 1e-4 ? Math.max(1, idx - 1) : idx;
      return { point, keep };
    }
    remain -= seg;
  }
  return null;
}

/** Point `dist` metres forward from vertex `i`, and the next source index after it. */
function pointForward(
  src: THREE.Vector3[],
  i: number,
  dist: number,
): { point: THREE.Vector3; nextIndex: number } | null {
  let remain = dist;
  for (let idx = i; idx < src.length - 1; idx++) {
    const seg = src[idx]!.distanceTo(src[idx + 1]!);
    if (seg < 1e-8) continue;
    if (seg + 1e-8 >= remain) {
      const t = remain / seg;
      const point = src[idx]!.clone().lerp(src[idx + 1]!, t);
      const nextIndex = t > 1 - 1e-4 ? idx + 2 : idx + 1;
      return { point, nextIndex };
    }
    remain -= seg;
  }
  return null;
}

/**
 * Quarter-style fillet in the plane of the turn. Samples run from `t1` to `t2`
 * and bow off the corner vertex into the free side of the bend.
 */
function arcSamples(
  t1: THREE.Vector3,
  corner: THREE.Vector3,
  t2: THREE.Vector3,
  radius: number,
): THREE.Vector3[] | null {
  const vin = new THREE.Vector3().subVectors(corner, t1);
  const vout = new THREE.Vector3().subVectors(t2, corner);
  if (vin.lengthSq() < 1e-8 || vout.lengthSq() < 1e-8) return null;
  vin.normalize();
  vout.normalize();
  const axis = new THREE.Vector3().crossVectors(vin, vout);
  if (axis.lengthSq() < 1e-10) return null;
  axis.normalize();
  let normal = new THREE.Vector3().crossVectors(axis, vin).normalize();
  let center = t1.clone().addScaledVector(normal, radius);
  if (Math.abs(center.distanceTo(t2) - radius) > 0.05) {
    normal = normal.negate();
    center = t1.clone().addScaledVector(normal, radius);
    if (Math.abs(center.distanceTo(t2) - radius) > 0.05) return null;
  }
  const v1 = t1.clone().sub(center);
  const v2 = t2.clone().sub(center);
  const sweep = turnAngle(t1, corner, t2);
  const q = new THREE.Quaternion().setFromUnitVectors(
    v1.clone().normalize(),
    v2.clone().normalize(),
  );
  const steps = Math.max(4, Math.ceil((sweep * radius) / SAMPLE_M));
  const id = new THREE.Quaternion();
  const samples: THREE.Vector3[] = [];
  for (let s = 0; s <= steps; s++) {
    const partial = new THREE.Quaternion().slerpQuaternions(id, q, s / steps);
    samples.push(center.clone().add(v1.clone().applyQuaternion(partial)));
  }
  return samples;
}

/**
 * How far the fillet may step back before it would cut through a pinned
 * point (a door centre). A short cap leaves the straight run and makes the
 * radius too small to draw, so that corner stays on the run.
 */
function tangentBeforePin(
  out: readonly THREE.Vector3[],
  corner: THREE.Vector3,
  pins: readonly Vec[] | undefined,
): number {
  if (!pins?.length) return Infinity;
  let travelled = 0;
  let prev = corner;
  for (let i = out.length - 1; i >= 0; i--) {
    const p = out[i]!;
    travelled += prev.distanceTo(p);
    prev = p;
    for (const pin of pins) {
      const dx = p.x - pin.x;
      const dy = p.y - pin.y;
      const dz = p.z - pin.z;
      if (dx * dx + dy * dy + dz * dz < 0.05 * 0.05) return Math.min(0.04, travelled);
    }
    if (travelled > 1.5) break;
  }
  return Infinity;
}

/**
 * Replace sharp corners with a circular arc of at most {@link MAX_RADIUS_M}.
 * Straights stay straight. A corner whose legs are too short for the minimum
 * radius is left alone. `pins` are points the arc must not cut away.
 */
export function roundSharpCorners3(points: readonly Vec[], pins?: readonly Vec[]): Vec[] {
  const src = points.map((p) => new THREE.Vector3(p.x, p.y, p.z));
  if (src.length < 3) return src.map((p) => ({ x: p.x, y: p.y, z: p.z }));

  const out: THREE.Vector3[] = [src[0]!.clone()];
  let i = 1;
  while (i < src.length - 1) {
    const ang = turnAngle(src[i - 1]!, src[i]!, src[i + 1]!);
    if (ang < MIN_TURN_RAD || ang > MAX_TURN_RAD) {
      out.push(src[i]!.clone());
      i += 1;
      continue;
    }
    const half = ang / 2;
    const tanHalf = Math.tan(half);
    const corner = src[i]!;
    const backLen = stableBackLength(out, corner);
    const fwdLen = straightRunForward(src, i);
    const tangent = Math.min(
      backLen,
      fwdLen,
      MAX_RADIUS_M * tanHalf,
      tangentBeforePin(out, corner, pins),
    );
    const radius = tangent / tanHalf;
    const back = tangent > 1e-4 ? pointBackFromCorner(out, corner, tangent) : null;
    const fwd = tangent > 1e-4 ? pointForward(src, i, tangent) : null;
    const arc =
      radius >= MIN_RADIUS_M && back && fwd
        ? arcSamples(back.point, src[i]!, fwd.point, radius)
        : null;
    if (!arc || !fwd || !back || fwd.nextIndex <= i) {
      out.push(src[i]!.clone());
      i += 1;
      continue;
    }
    while (out.length > back.keep) out.pop();
    for (const p of arc) {
      const last = out[out.length - 1]!;
      if (last.distanceToSquared(p) > 1e-8) out.push(p);
    }
    i = fwd.nextIndex;
  }
  const end = src[src.length - 1]!;
  if (out[out.length - 1]!.distanceToSquared(end) > 1e-8) out.push(end.clone());
  return out.map((p) => ({ x: p.x, y: p.y, z: p.z }));
}
