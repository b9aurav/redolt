import * as THREE from "three";
import type { PrimitiveShape } from "./types.js";

/**
 * Builds canonical Z-up primitive BufferGeometry with exact full bounding-box extents `size`.
 */
export function createPrimitiveGeometry(
  shape: PrimitiveShape,
  size: [number, number, number],
  segments: number,
): THREE.BufferGeometry {
  const [sx, sy, sz] = size;
  const segs = Math.max(1, Math.floor(segments));
  let geom: THREE.BufferGeometry;

  switch (shape) {
    case "box": {
      geom = new THREE.BoxGeometry(sx, sy, sz, segs, segs, segs);
      break;
    }
    case "sphere": {
      geom = new THREE.SphereGeometry(0.5, Math.max(3, segs), Math.max(2, Math.floor(segs / 2)));
      geom.rotateX(Math.PI / 2);
      geom.scale(sx, sy, sz);
      break;
    }
    case "cylinder": {
      geom = new THREE.CylinderGeometry(0.5, 0.5, 1.0, Math.max(3, segs), segs);
      geom.rotateX(Math.PI / 2);
      geom.scale(sx, sy, sz);
      break;
    }
    case "cone": {
      geom = new THREE.ConeGeometry(0.5, 1.0, Math.max(3, segs), segs);
      geom.rotateX(Math.PI / 2);
      geom.scale(sx, sy, sz);
      break;
    }
  }

  geom.computeBoundingBox();
  geom.computeBoundingSphere();
  return geom;
}
