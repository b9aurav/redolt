import * as THREE from "three";

export interface DecodedEmsh {
  version: number;
  vertexCount: number;
  indexCount: number;
  positions: Float32Array;
  normals: Float32Array;
  indices: Uint32Array;
}

const EMSH_MAGIC_BYTES = [0x45, 0x4d, 0x53, 0x48] as const; // "EMSH"
const EMSH_VERSION = 1;
const EMSH_HEADER_BYTES = 16;

export function decodeEmsh(buffer: ArrayBuffer): DecodedEmsh {
  if (buffer.byteLength < EMSH_HEADER_BYTES) {
    throw new Error(`EMSH buffer too short: ${buffer.byteLength} bytes`);
  }
  const headerBytes = new Uint8Array(buffer, 0, 4);
  for (let i = 0; i < 4; i++) {
    if (headerBytes[i] !== EMSH_MAGIC_BYTES[i]) {
      throw new Error("Invalid EMSH magic header");
    }
  }

  const view = new DataView(buffer);
  const version = view.getUint32(4, true);
  if (version !== EMSH_VERSION) {
    throw new Error(`Unsupported EMSH version: ${version}`);
  }
  const vertexCount = view.getUint32(8, true);
  const indexCount = view.getUint32(12, true);
  if (indexCount % 3 !== 0) {
    throw new Error(`Invalid EMSH indexCount ${indexCount}`);
  }

  const expectedBytes = EMSH_HEADER_BYTES + vertexCount * 3 * 4 * 2 + indexCount * 4;
  if (buffer.byteLength !== expectedBytes) {
    throw new Error(`EMSH byteLength mismatch: expected ${expectedBytes}, got ${buffer.byteLength}`);
  }

  let offset = EMSH_HEADER_BYTES;
  const posBytes = vertexCount * 3 * 4;
  const positions = new Float32Array(buffer.slice(offset, offset + posBytes));
  offset += posBytes;
  const normals = new Float32Array(buffer.slice(offset, offset + posBytes));
  offset += posBytes;
  const idxBytes = indexCount * 4;
  const indices = new Uint32Array(buffer.slice(offset, offset + idxBytes));

  return { version, vertexCount, indexCount, positions, normals, indices };
}

export function buildEmshGeometry(buffer: ArrayBuffer): THREE.BufferGeometry {
  const decoded = decodeEmsh(buffer);
  const geom = new THREE.BufferGeometry();
  geom.setAttribute("position", new THREE.BufferAttribute(decoded.positions, 3));
  geom.setAttribute("normal", new THREE.BufferAttribute(decoded.normals, 3));
  geom.setIndex(new THREE.BufferAttribute(decoded.indices, 1));
  geom.computeBoundingBox();
  geom.computeBoundingSphere();
  return geom;
}
