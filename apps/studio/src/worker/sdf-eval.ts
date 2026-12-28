import type { SdfNodeIR } from "@engine-three/types";

function sminQuad(a: number, b: number, k: number): number {
  if (k <= 1e-12) {
    return a < b ? a : b;
  }
  const diff = Math.abs(a - b);
  if (diff >= k) {
    return a < b ? a : b;
  }
  const h = (k - diff) / k;
  const m = a < b ? a : b;
  return m - h * h * k * 0.25;
}

function inverseTransformPoint(
  x: number,
  y: number,
  z: number,
  translate?: [number, number, number],
  rotateDeg?: [number, number, number],
  scale?: [number, number, number],
): [number, number, number, number] {
  let px = translate ? x - translate[0] : x;
  let py = translate ? y - translate[1] : y;
  let pz = translate ? z - translate[2] : z;

  if (rotateDeg) {
    const rx = -(rotateDeg[0] * Math.PI) / 180;
    const ry = -(rotateDeg[1] * Math.PI) / 180;
    const rz = -(rotateDeg[2] * Math.PI) / 180;
    if (rz !== 0) {
      const cz = Math.cos(rz);
      const sz = Math.sin(rz);
      const nx = px * cz - py * sz;
      const ny = px * sz + py * cz;
      px = nx;
      py = ny;
    }
    if (ry !== 0) {
      const cy = Math.cos(ry);
      const sy = Math.sin(ry);
      const nx = px * cy + pz * sy;
      const nz = -px * sy + pz * cy;
      px = nx;
      pz = nz;
    }
    if (rx !== 0) {
      const cx = Math.cos(rx);
      const sx = Math.sin(rx);
      const ny = py * cx - pz * sx;
      const nz = py * sx + pz * cx;
      py = ny;
      pz = nz;
    }
  }

  let scaleFactor = 1.0;
  if (scale) {
    const [sx, sy, sz] = scale;
    px /= sx;
    py /= sy;
    pz /= sz;
    scaleFactor = Math.min(Math.abs(sx), Math.abs(sy), Math.abs(sz));
  }

  return [px, py, pz, scaleFactor];
}

/**
 * Evaluates a structured SDF op tree at world point (x, y, z).
 * Mirrors packages/engine_ir/src/engine_ir/sdf_eval.py line-for-line:
 * negative distances are inside the solid, positive outside.
 */
export function evalSdf(node: SdfNodeIR, x: number, y: number, z: number): number {
  const [lx, ly, lz, scaleFactor] = inverseTransformPoint(
    x,
    y,
    z,
    node.translate,
    node.rotate_deg,
    node.scale,
  );

  switch (node.op) {
    case "sphere": {
      const r = node.radius ?? 0;
      const d = Math.sqrt(lx * lx + ly * ly + lz * lz) - r;
      return d * scaleFactor;
    }
    case "box": {
      const sz = node.size ?? [1, 1, 1];
      const r = (node as { radius?: number }).radius ?? 0;
      const hx = 0.5 * sz[0] - r;
      const hy = 0.5 * sz[1] - r;
      const hz = 0.5 * sz[2] - r;
      const qx = Math.abs(lx) - hx;
      const qy = Math.abs(ly) - hy;
      const qz = Math.abs(lz) - hz;
      const ox = qx > 0 ? qx : 0;
      const oy = qy > 0 ? qy : 0;
      const oz = qz > 0 ? qz : 0;
      const inside = Math.min(Math.max(qx, Math.max(qy, qz)), 0);
      const d = Math.sqrt(ox * ox + oy * oy + oz * oz) + inside - r;
      return d * scaleFactor;
    }
    case "cylinder": {
      const r = node.radius ?? 0;
      const h = node.height ?? 0;
      const dx = Math.hypot(lx, ly) - r;
      const dy = Math.abs(lz) - 0.5 * h;
      const ox = dx > 0 ? dx : 0;
      const oy = dy > 0 ? dy : 0;
      const d = Math.min(Math.max(dx, dy), 0) + Math.hypot(ox, oy);
      return d * scaleFactor;
    }
    case "capsule": {
      const r = node.radius ?? 0;
      let ax = 0;
      let ay = 0;
      let az = 0;
      let bx = 0;
      let by = 0;
      let bz = 0;
      if (node.a && node.b) {
        [ax, ay, az] = node.a;
        [bx, by, bz] = node.b;
      } else {
        const halfH = 0.5 * (node.height ?? 0);
        az = -halfH;
        bz = halfH;
      }
      const pax = lx - ax;
      const pay = ly - ay;
      const paz = lz - az;
      const bax = bx - ax;
      const bay = by - ay;
      const baz = bz - az;
      const ba2 = bax * bax + bay * bay + baz * baz;
      let d: number;
      if (ba2 <= 1e-18) {
        d = Math.sqrt(pax * pax + pay * pay + paz * paz) - r;
      } else {
        let t = (pax * bax + pay * bay + paz * baz) / ba2;
        if (t < 0) t = 0;
        else if (t > 1) t = 1;
        const rx = pax - bax * t;
        const ry = pay - bay * t;
        const rz = paz - baz * t;
        d = Math.sqrt(rx * rx + ry * ry + rz * rz) - r;
      }
      return d * scaleFactor;
    }
    case "smooth_union": {
      const k = node.k ?? 0.05;
      let acc = evalSdf(node.children[0], lx, ly, lz);
      for (let i = 1; i < node.children.length; i++) {
        acc = sminQuad(acc, evalSdf(node.children[i], lx, ly, lz), k);
      }
      return acc * scaleFactor;
    }
    case "smooth_subtract": {
      const k = node.k ?? 0.05;
      let acc = evalSdf(node.children[0], lx, ly, lz);
      for (let i = 1; i < node.children.length; i++) {
        const bVal = evalSdf(node.children[i], lx, ly, lz);
        acc = -sminQuad(-acc, bVal, k);
      }
      return acc * scaleFactor;
    }
    case "smooth_intersect": {
      const k = node.k ?? 0.05;
      let acc = evalSdf(node.children[0], lx, ly, lz);
      for (let i = 1; i < node.children.length; i++) {
        const bVal = evalSdf(node.children[i], lx, ly, lz);
        acc = -sminQuad(-acc, -bVal, k);
      }
      return acc * scaleFactor;
    }
  }
}
