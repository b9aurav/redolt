import * as THREE from "three";
import { buildEmshGeometry } from "./emsh.js";
import {
  computeCameraUpWorld,
  evaluateTrack,
  horizontalToVerticalFovDeg,
  reverseRotationOrder,
} from "./math.js";
import { createPrimitiveGeometry } from "./primitives.js";
import type {
  AssetPivot,
  BendDeformIR,
  DecalFacing,
  MaterialIR,
  ObjectNodeIR,
  SceneIR,
} from "./types.js";

export interface CompiledMeshBuffers {
  positions: Float32Array;
  normals: Float32Array;
  indices: Uint32Array;
}

interface NodeBaseState {
  location: [number, number, number];
  rotation: [number, number, number];
  scale: [number, number, number];
  color?: [number, number, number];
  lensMm?: number;
  sensorWidthMm?: number;
  morphBases?: Array<{ mesh: THREE.Mesh; values: number[] }>;
}

interface BendTargetMesh {
  geometry: THREE.BufferGeometry;
  restPositions: Float32Array;
  uSpan: number;
}

interface BendDeformState {
  axis: "X" | "Y" | "Z";
  baseAngle: number;
  pivot: [number, number, number];
  targets: BendTargetMesh[];
  lastAngle: number;
  currentAngle: number;
}

export interface BuiltScene {
  scene: THREE.Scene;
  worldRoot: THREE.Group;
  objectsById: Map<string, THREE.Object3D>;
  pivotsById: Map<string, THREE.Group>;
  camerasById: Map<string, THREE.PerspectiveCamera>;
  trackToByCamId: Map<string, string>;
  baseStates: Map<string, NodeBaseState>;
  morphMeshesByNode: Map<string, THREE.Mesh[]>;
  bendsByNode: Map<string, BendDeformState>;
  activeCameraId: string;
  activeCamera: THREE.PerspectiveCamera;
}

function orderNodesParentsFirst(nodes: ObjectNodeIR[]): ObjectNodeIR[] {
  const byId = new Map<string, ObjectNodeIR>();
  for (const n of nodes) {
    byId.set(n.id, n);
  }
  const ordered: ObjectNodeIR[] = [];
  const visited = new Set<string>();

  function visit(node: ObjectNodeIR): void {
    if (visited.has(node.id)) {
      return;
    }
    if (node.parent && byId.has(node.parent)) {
      visit(byId.get(node.parent)!);
    }
    visited.add(node.id);
    ordered.push(node);
  }

  for (const n of nodes) {
    visit(n);
  }
  return ordered;
}

function createMaterial(spec: MaterialIR): THREE.Material {
  const baseColor = new THREE.Color().setRGB(
    spec.color[0],
    spec.color[1],
    spec.color[2],
    THREE.LinearSRGBColorSpace,
  );

  const hasTransmission =
    spec.transmission !== undefined && spec.transmission !== null && spec.transmission > 0;
  const hasPbr2 =
    hasTransmission ||
    (spec.clearcoat !== undefined && spec.clearcoat !== null && spec.clearcoat > 0) ||
    (spec.sheen !== undefined && spec.sheen !== null && spec.sheen > 0) ||
    (spec.anisotropy !== undefined && spec.anisotropy !== null && spec.anisotropy > 0);
  const params: THREE.MeshPhysicalMaterialParameters = {
    color: baseColor,
    roughness: spec.roughness,
    metalness: spec.metallic,
  };

  if (spec.emission && spec.emission.strength > 0) {
    params.emissive = new THREE.Color().setRGB(
      spec.emission.color[0],
      spec.emission.color[1],
      spec.emission.color[2],
      THREE.LinearSRGBColorSpace,
    );
    params.emissiveIntensity = spec.emission.strength;
  }

  if (hasPbr2) {
    if (hasTransmission) {
      const txVal = spec.transmission ?? 0;
      // Suppress Three.js's `(1 - transmission) * color` diffuse haze under bright lights
      // while keeping dielectric refraction and crisp rim speculars intact.
      params.transmission =
        txVal >= 0.5 ? Math.min(0.99, txVal + (1.0 - txVal) * 0.85) : txVal;
      params.transparent = false;
      params.depthWrite = true;
      params.side = THREE.FrontSide;
      params.thickness = 0.004;
      params.attenuationDistance = Infinity;
      params.envMapIntensity = 0.4;
      params.specularIntensity = 0.55;
      // Guard against small metallic values clouding Three.js transmission vs Blender dielectric clarity
      if (txVal >= 0.5) {
        params.metalness = 0.0;
      } else if (spec.metallic > 0) {
        params.metalness = spec.metallic * 0.2;
      }
      if (spec.ior !== undefined && spec.ior !== null) {
        params.ior = spec.ior;
      }
    }
    if (spec.clearcoat !== undefined && spec.clearcoat !== null) {
      params.clearcoat = spec.clearcoat;
    }
    if (spec.clearcoat_roughness !== undefined && spec.clearcoat_roughness !== null) {
      params.clearcoatRoughness = spec.clearcoat_roughness;
    }
    if (spec.sheen !== undefined && spec.sheen !== null) {
      params.sheen = spec.sheen;
    }
    if (spec.anisotropy !== undefined && spec.anisotropy !== null) {
      params.anisotropy = spec.anisotropy;
    }
    if (spec.anisotropy_rotation !== undefined && spec.anisotropy_rotation !== null) {
      params.anisotropyRotation = spec.anisotropy_rotation * Math.PI * 2;
    }
    return new THREE.MeshPhysicalMaterial(params);
  }

  return new THREE.MeshStandardMaterial(params);
}

function buildIndexedMeshGeometry(
  vertices: Array<[number, number, number]>,
  faces: Array<[number, number, number]>,
  smoothAngleDeg: number,
): THREE.BufferGeometry {
  const cosThresh = Math.cos((smoothAngleDeg * Math.PI) / 180) - 1e-9;
  const faceNormals: Array<[number, number, number]> = [];
  const vertToFaces: number[][] = Array.from({ length: vertices.length }, () => []);

  for (let fi = 0; fi < faces.length; fi++) {
    const [i0, i1, i2] = faces[fi];
    const v0 = vertices[i0];
    const v1 = vertices[i1];
    const v2 = vertices[i2];
    const ax = v1[0] - v0[0];
    const ay = v1[1] - v0[1];
    const az = v1[2] - v0[2];
    const bx = v2[0] - v0[0];
    const by = v2[1] - v0[1];
    const bz = v2[2] - v0[2];
    let nx = ay * bz - az * by;
    let ny = az * bx - ax * bz;
    let nz = ax * by - ay * bx;
    const len = Math.hypot(nx, ny, nz);
    if (len > 1e-12) {
      nx /= len;
      ny /= len;
      nz /= len;
    } else {
      nx = 0;
      ny = 0;
      nz = 1;
    }
    faceNormals.push([nx, ny, nz]);
    vertToFaces[i0].push(fi);
    vertToFaces[i1].push(fi);
    vertToFaces[i2].push(fi);
  }

  const splitMap = new Map<string, number>();
  const positions: number[] = [];
  const normals: number[] = [];
  const indices: number[] = [];

  for (let fi = 0; fi < faces.length; fi++) {
    const fn = faceNormals[fi];
    const tri = faces[fi];
    for (let c = 0; c < 3; c++) {
      const vi = tri[c];
      let sx = 0;
      let sy = 0;
      let sz = 0;
      for (const adjFi of vertToFaces[vi]) {
        const afn = faceNormals[adjFi];
        const dot = fn[0] * afn[0] + fn[1] * afn[1] + fn[2] * afn[2];
        if (dot >= cosThresh) {
          sx += afn[0];
          sy += afn[1];
          sz += afn[2];
        }
      }
      const mag = Math.hypot(sx, sy, sz);
      const nx = mag > 1e-12 ? sx / mag : fn[0];
      const ny = mag > 1e-12 ? sy / mag : fn[1];
      const nz = mag > 1e-12 ? sz / mag : fn[2];
      const qx = Math.round(nx * 1e5);
      const qy = Math.round(ny * 1e5);
      const qz = Math.round(nz * 1e5);
      const key = `${vi}:${qx}:${qy}:${qz}`;
      let idx = splitMap.get(key);
      if (idx === undefined) {
        idx = positions.length / 3;
        splitMap.set(key, idx);
        const v = vertices[vi];
        positions.push(v[0], v[1], v[2]);
        normals.push(nx, ny, nz);
      }
      indices.push(idx);
    }
  }

  const geom = new THREE.BufferGeometry();
  geom.setAttribute("position", new THREE.BufferAttribute(new Float32Array(positions), 3));
  geom.setAttribute("normal", new THREE.BufferAttribute(new Float32Array(normals), 3));
  geom.setIndex(new THREE.BufferAttribute(new Uint32Array(indices), 1));
  geom.computeBoundingBox();
  geom.computeBoundingSphere();
  return geom;
}

function buildBufferGeometryFromTypedArrays(bufs: CompiledMeshBuffers): THREE.BufferGeometry {
  const geom = new THREE.BufferGeometry();
  geom.setAttribute("position", new THREE.BufferAttribute(new Float32Array(bufs.positions), 3));
  geom.setAttribute("normal", new THREE.BufferAttribute(new Float32Array(bufs.normals), 3));
  geom.setIndex(new THREE.BufferAttribute(new Uint32Array(bufs.indices), 1));
  geom.computeBoundingBox();
  geom.computeBoundingSphere();
  return geom;
}

function normalizeLoadedAssetGroup(
  comp: THREE.Group,
  fitHeight: number | null | undefined,
  pivot: AssetPivot | null | undefined,
): void {
  if (!fitHeight && !pivot) {
    return;
  }
  const measureBox = new THREE.Box3();
  const computeLocalZUpBox = () => {
    comp.updateMatrixWorld(true);
    measureBox.makeEmpty();
    const pt = new THREE.Vector3();
    comp.traverse((child) => {
      if (child instanceof THREE.Mesh && child.geometry) {
        const pos = child.geometry.getAttribute("position");
        if (!pos) return;
        for (let i = 0; i < pos.count; i++) {
          pt.fromBufferAttribute(pos, i).applyMatrix4(child.matrixWorld);
          measureBox.expandByPoint(pt);
        }
      }
    });
  };

  computeLocalZUpBox();
  if (measureBox.isEmpty()) {
    return;
  }

  if (typeof fitHeight === "number" && fitHeight > 0) {
    const heightZ = measureBox.max.z - measureBox.min.z;
    if (heightZ > 1e-9) {
      const s = fitHeight / heightZ;
      comp.scale.multiplyScalar(s);
      computeLocalZUpBox();
    }
  }

  const resolvedPivot: AssetPivot = pivot ?? "bottom_center";
  if (resolvedPivot === "origin") {
    return;
  }
  const cx = 0.5 * (measureBox.min.x + measureBox.max.x);
  const cy = 0.5 * (measureBox.min.y + measureBox.max.y);
  const cz =
    resolvedPivot === "center"
      ? 0.5 * (measureBox.min.z + measureBox.max.z)
      : measureBox.min.z;
  comp.position.set(-cx, -cy, -cz);
}

export function resolveActiveCameraId(ir: SceneIR, frame: number): string | null {
  if (!ir.cuts || ir.cuts.length === 0) {
    return null;
  }
  let chosen = ir.cuts[0].camera;
  for (const cut of ir.cuts) {
    if (cut.frame <= frame) {
      chosen = cut.camera;
    } else {
      break;
    }
  }
  return chosen;
}

const DECAL_FACING_BASIS: Record<
  DecalFacing,
  (hw: number, hh: number, lift: number) => number[]
> = {
  "+z": (hw, hh, l) => [-hw, -hh, l, hw, -hh, l, hw, hh, l, -hw, hh, l],
  "-z": (hw, hh, l) => [-hw, hh, -l, hw, hh, -l, hw, -hh, -l, -hw, -hh, -l],
  "-y": (hw, hh, l) => [-hw, -l, -hh, hw, -l, -hh, hw, -l, hh, -hw, -l, hh],
  "+y": (hw, hh, l) => [hw, l, -hh, -hw, l, -hh, -hw, l, hh, hw, l, hh],
  "+x": (hw, hh, l) => [l, -hw, -hh, l, hw, -hh, l, hw, hh, l, -hw, hh],
  "-x": (hw, hh, l) => [-l, hw, -hh, -l, -hw, -hh, -l, -hw, hh, -l, hw, hh],
};

function createDecalGeometry(w: number, h: number, facing: DecalFacing): THREE.BufferGeometry {
  const vertsFn = DECAL_FACING_BASIS[facing] ?? DECAL_FACING_BASIS["+z"];
  const geom = new THREE.BufferGeometry();
  geom.setAttribute("position", new THREE.BufferAttribute(new Float32Array(vertsFn(w / 2, h / 2, 0.00005)), 3));
  geom.setAttribute("uv", new THREE.BufferAttribute(new Float32Array([0, 0, 1, 0, 1, 1, 0, 1]), 2));
  geom.setIndex([0, 1, 2, 0, 2, 3]);
  geom.computeVertexNormals();
  return geom;
}

function createBendState(obj: THREE.Object3D, spec: BendDeformIR): BendDeformState | null {
  const targets: BendTargetMesh[] = [];
  const [px, py, pz] = spec.pivot;
  const collectMesh = (mesh: THREE.Mesh): void => {
    const posAttr = mesh.geometry.getAttribute("position");
    if (!posAttr) return;
    const rest = new Float32Array(posAttr.array as ArrayLike<number>);
    let uMin = Infinity;
    let uMax = -Infinity;
    for (let i = 0; i < rest.length; i += 3) {
      const u = spec.axis === "Z" ? rest[i] - px : rest[i + 2] - pz;
      if (u < uMin) uMin = u;
      if (u > uMax) uMax = u;
    }
    const uSpan = uMax - uMin;
    if (uSpan > 1e-8) {
      targets.push({ geometry: mesh.geometry, restPositions: rest, uSpan });
    }
  };
  if (obj instanceof THREE.Mesh) {
    collectMesh(obj);
  } else {
    obj.traverse((child) => {
      if (child instanceof THREE.Mesh) collectMesh(child);
    });
  }
  if (targets.length === 0) return null;
  return {
    axis: spec.axis,
    baseAngle: spec.angle ?? 0,
    pivot: [px, py, pz],
    targets,
    lastAngle: 0,
    currentAngle: spec.angle ?? 0,
  };
}

function applyBendDeform(state: BendDeformState, angle: number): void {
  const [px, py, pz] = state.pivot;
  const nearZero = Math.abs(angle) < 1e-6;
  for (const target of state.targets) {
    const posAttr = target.geometry.getAttribute("position") as THREE.BufferAttribute;
    const dst = posAttr.array as Float32Array;
    const src = target.restPositions;
    if (nearZero) {
      dst.set(src);
    } else {
      const radius = target.uSpan / angle;
      for (let i = 0; i < src.length; i += 3) {
        const rx = src[i] - px;
        const ry = src[i + 1] - py;
        const rz = src[i + 2] - pz;
        const u = state.axis === "Z" ? rx : rz;
        const v = state.axis === "X" ? ry : state.axis === "Y" ? rx : ry;
        const w = state.axis === "X" ? rx : state.axis === "Y" ? ry : rz;
        const theta = u / radius;
        const arm = radius - v;
        const vp = radius - arm * Math.cos(theta);
        const up = arm * Math.sin(theta);
        if (state.axis === "X") {
          dst[i] = w + px;
          dst[i + 1] = vp + py;
          dst[i + 2] = up + pz;
        } else if (state.axis === "Y") {
          dst[i] = vp + px;
          dst[i + 1] = w + py;
          dst[i + 2] = up + pz;
        } else {
          dst[i] = up + px;
          dst[i + 1] = vp + py;
          dst[i + 2] = w + pz;
        }
      }
    }
    posAttr.needsUpdate = true;
    target.geometry.computeVertexNormals();
    target.geometry.computeBoundingBox();
    target.geometry.computeBoundingSphere();
  }
  state.lastAngle = angle;
}

/**
 * Creates a procedural 256x256 radial alpha gradient texture so the studio floor
 * blends seamlessly into the background at grazing angles without fog.
 */
export function createFloorAlphaFadeTexture(solidFraction = 0.08): THREE.CanvasTexture | null {
  if (typeof document === "undefined") {
    return null;
  }
  const size = 256;
  const canvas = document.createElement("canvas");
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext("2d");
  if (!ctx) {
    return null;
  }
  const s0 = Math.max(0.08, Math.min(0.45, solidFraction));
  const rem = 1.0 - s0;
  const half = size / 2;
  const grad = ctx.createRadialGradient(half, half, 0, half, half, half);
  grad.addColorStop(0.0, "#ffffff");
  grad.addColorStop(s0, "#e6e6e6");
  grad.addColorStop(s0 + rem * 0.22, "#686868");
  grad.addColorStop(s0 + rem * 0.52, "#181818");
  grad.addColorStop(s0 + rem * 0.82, "#030303");
  grad.addColorStop(1.0, "#000000");
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, size, size);

  const tex = new THREE.CanvasTexture(canvas);
  tex.wrapS = THREE.ClampToEdgeWrapping;
  tex.wrapT = THREE.ClampToEdgeWrapping;
  tex.needsUpdate = true;
  tex.userData.procedural = true;
  return tex;
}

function computeNonFloorSubjectBox(
  worldRoot: THREE.Group,
  camerasById: Map<string, THREE.PerspectiveCamera>,
): THREE.Box3 {
  worldRoot.updateMatrixWorld(true);
  const camSet = new Set<THREE.Object3D>(camerasById.values());
  const box = new THREE.Box3();
  const excluded = new Set<string>(["engine_floor", "floor", "ground", "backdrop"]);
  worldRoot.traverse((node) => {
    if (camSet.has(node)) return;
    if (!(node instanceof THREE.Mesh)) return;
    if (node.name === "engine_floor" || excluded.has(node.name.toLowerCase())) return;
    box.expandByObject(node, true);
  });
  return box;
}

function fitShadowCamerasToSubjectBox(worldRoot: THREE.Group, subjectBox: THREE.Box3): number {
  if (subjectBox.isEmpty()) {
    return 0.5;
  }
  const sphere = new THREE.Sphere();
  subjectBox.getBoundingSphere(sphere);
  const sceneRadius = Math.max(0.02, sphere.radius);
  const normalBias = Math.min(0.01, Math.max(sceneRadius * 0.015, 0.0005));

  const corners = [
    new THREE.Vector3(subjectBox.min.x, subjectBox.min.y, subjectBox.min.z),
    new THREE.Vector3(subjectBox.min.x, subjectBox.min.y, subjectBox.max.z),
    new THREE.Vector3(subjectBox.min.x, subjectBox.max.y, subjectBox.min.z),
    new THREE.Vector3(subjectBox.min.x, subjectBox.max.y, subjectBox.max.z),
    new THREE.Vector3(subjectBox.max.x, subjectBox.min.y, subjectBox.min.z),
    new THREE.Vector3(subjectBox.max.x, subjectBox.min.y, subjectBox.max.z),
    new THREE.Vector3(subjectBox.max.x, subjectBox.max.y, subjectBox.min.z),
    new THREE.Vector3(subjectBox.max.x, subjectBox.max.y, subjectBox.max.z),
  ];
  const targetWorld = new THREE.Vector3();
  const lightWorld = new THREE.Vector3();
  const pt = new THREE.Vector3();

  worldRoot.updateMatrixWorld(true);
  worldRoot.traverse((node) => {
    if (node instanceof THREE.DirectionalLight && node.castShadow) {
      node.shadow.camera.position.setFromMatrixPosition(node.matrixWorld);
      targetWorld.setFromMatrixPosition(node.target.matrixWorld);
      node.shadow.camera.lookAt(targetWorld);
      node.shadow.camera.updateMatrixWorld(true);

      let minX = Infinity, minY = Infinity, minZ = Infinity;
      let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
      for (const c of corners) {
        pt.copy(c).applyMatrix4(node.shadow.camera.matrixWorldInverse);
        if (pt.x < minX) minX = pt.x;
        if (pt.y < minY) minY = pt.y;
        if (pt.z < minZ) minZ = pt.z;
        if (pt.x > maxX) maxX = pt.x;
        if (pt.y > maxY) maxY = pt.y;
        if (pt.z > maxZ) maxZ = pt.z;
      }

      const cx = 0.5 * (minX + maxX);
      const cy = 0.5 * (minY + maxY);
      const halfExtent = Math.max(
        0.04,
        0.5 * Math.max(maxX - minX, maxY - minY) * 1.4,
        sceneRadius * 1.4,
      );
      node.shadow.camera.left = cx - halfExtent;
      node.shadow.camera.right = cx + halfExtent;
      node.shadow.camera.bottom = cy - halfExtent;
      node.shadow.camera.top = cy + halfExtent;
      node.shadow.camera.near = Math.max(0.005, -maxZ - sceneRadius * 2.0);
      node.shadow.camera.far = Math.max(node.shadow.camera.near + 0.5, -minZ + sceneRadius * 2.5);
      node.shadow.camera.updateProjectionMatrix();
      node.shadow.bias = -0.00025;
      node.shadow.normalBias = normalBias;
      node.shadow.radius = 2;
    } else if ((node instanceof THREE.SpotLight || node instanceof THREE.PointLight) && node.castShadow) {
      lightWorld.setFromMatrixPosition(node.matrixWorld);
      const dist = lightWorld.distanceTo(sphere.center);
      node.shadow.camera.near = Math.max(0.005, dist - sceneRadius * 2.5);
      node.shadow.camera.far = Math.max(node.shadow.camera.near + 0.5, dist + sceneRadius * 3.0);
      node.shadow.camera.updateProjectionMatrix();
      node.shadow.bias = -0.00025;
      node.shadow.normalBias = normalBias;
    }
  });
  return sceneRadius;
}

export function buildSceneFromIR(
  ir: SceneIR,
  meshesByHash: Map<string, ArrayBuffer>,
  gltfByAssetId?: Map<string, THREE.Object3D>,
  textureByAssetId?: Map<string, THREE.Texture>,
  precompiledByNodeId?: Map<string, CompiledMeshBuffers>,
): BuiltScene {
  const scene = new THREE.Scene();
  const worldRoot = new THREE.Group();
  worldRoot.name = "worldRoot";
  worldRoot.rotation.set(-Math.PI / 2, 0, 0, "XYZ");
  scene.add(worldRoot);

  const aspect = ir.video.width / ir.video.height;
  const objectsById = new Map<string, THREE.Object3D>();
  const pivotsById = new Map<string, THREE.Group>();
  const camerasById = new Map<string, THREE.PerspectiveCamera>();
  const trackToByCamId = new Map<string, string>();
  const baseStates = new Map<string, NodeBaseState>();
  const morphMeshesByNode = new Map<string, THREE.Mesh[]>();
  const bendsByNode = new Map<string, BendDeformState>();
  const geometryCache = new Map<string, THREE.BufferGeometry>();

  for (const node of orderNodesParentsFirst(ir.objects)) {
    let obj: THREE.Object3D;
    const g = node.geometry;
    const baseState: NodeBaseState = {
      location: [...node.transform.location],
      rotation: [...node.transform.rotation_euler],
      scale: [...node.transform.scale],
    };

    if (g.kind === "group") {
      obj = new THREE.Group();
    } else if (g.kind === "primitive") {
      const geom = createPrimitiveGeometry(g.shape, g.size, g.segments);
      const mat = node.material ? createMaterial(node.material) : new THREE.MeshStandardMaterial();
      const mesh = new THREE.Mesh(geom, mat);
      mesh.castShadow = true;
      mesh.receiveShadow = true;
      if (node.material) {
        baseState.color = [node.material.color[0], node.material.color[1], node.material.color[2]];
      }
      obj = mesh;
    } else if (g.kind === "mesh_recipe") {
      let geom = geometryCache.get(g.recipe_hash);
      if (!geom) {
        const buf = meshesByHash.get(g.recipe_hash);
        if (!buf) {
          throw new Error(`Missing EMSH mesh buffer for recipe_hash '${g.recipe_hash}'`);
        }
        geom = buildEmshGeometry(buf);
        geometryCache.set(g.recipe_hash, geom);
      }
      if (node.deform?.bend) {
        geom = geom.clone();
      }
      const mat = node.material ? createMaterial(node.material) : new THREE.MeshStandardMaterial();
      const mesh = new THREE.Mesh(geom, mat);
      mesh.castShadow = true;
      mesh.receiveShadow = true;
      if (node.material) {
        baseState.color = [node.material.color[0], node.material.color[1], node.material.color[2]];
      }
      obj = mesh;
    } else if (g.kind === "mesh") {
      const precompiled = precompiledByNodeId?.get(node.id);
      let geom = precompiled
        ? buildBufferGeometryFromTypedArrays(precompiled)
        : buildIndexedMeshGeometry(g.vertices, g.faces, g.smooth_angle ?? 35);
      if (node.deform?.bend) {
        geom = geom.clone();
      }
      const mat = node.material ? createMaterial(node.material) : new THREE.MeshStandardMaterial();
      const mesh = new THREE.Mesh(geom, mat);
      mesh.castShadow = true;
      mesh.receiveShadow = true;
      if (node.material) {
        baseState.color = [node.material.color[0], node.material.color[1], node.material.color[2]];
      }
      obj = mesh;
    } else if (g.kind === "extrude" || g.kind === "lathe" || g.kind === "csg" || g.kind === "sdf") {
      const precompiled = precompiledByNodeId?.get(node.id);
      if (!precompiled) {
        throw new Error(
          `Missing precompiled geometry buffers for '${node.id}' (kind='${g.kind}')`,
        );
      }
      let geom = buildBufferGeometryFromTypedArrays(precompiled);
      if (node.deform?.bend) {
        geom = geom.clone();
      }
      const mat = node.material ? createMaterial(node.material) : new THREE.MeshStandardMaterial();
      const mesh = new THREE.Mesh(geom, mat);
      mesh.castShadow = true;
      mesh.receiveShadow = true;
      if (node.material) {
        baseState.color = [node.material.color[0], node.material.color[1], node.material.color[2]];
      }
      obj = mesh;
    } else if (g.kind === "asset") {
      const assetGroup = new THREE.Group();
      const assetKey = g.asset_id ?? g.src ?? "";
      const loaded = assetKey ? gltfByAssetId?.get(assetKey) : undefined;
      if (loaded) {
        const comp = new THREE.Group();
        comp.name = `${node.id}.gltf_up`;
        // glTF is Y-up; rotate +90deg X inside Z-up worldRoot so it aligns with Blender glTF import
        comp.rotation.set(Math.PI / 2, 0, 0, "XYZ");
        const clone = loaded.clone(true);
        const morphMeshes: THREE.Mesh[] = [];
        const morphBases: Array<{ mesh: THREE.Mesh; values: number[] }> = [];
        clone.traverse((child) => {
          if (child instanceof THREE.Mesh) {
            if (node.deform?.bend) {
              child.geometry = child.geometry.clone();
            }
            child.castShadow = true;
            child.receiveShadow = true;
            if (g.material_overrides && child.material) {
              const mats = Array.isArray(child.material) ? child.material : [child.material];
              for (let mi = 0; mi < mats.length; mi++) {
                const mName = mats[mi].name;
                const ov = g.material_overrides[mName];
                if (ov) {
                  mats[mi] = createMaterial(ov);
                }
              }
              child.material = Array.isArray(child.material) ? mats : mats[0];
            }
            if (child.morphTargetDictionary && child.morphTargetInfluences) {
              morphMeshes.push(child);
              morphBases.push({ mesh: child, values: [...child.morphTargetInfluences] });
            }
          }
        });
        if (morphMeshes.length > 0) {
          morphMeshesByNode.set(node.id, morphMeshes);
          baseState.morphBases = morphBases;
        }
        comp.add(clone);
        normalizeLoadedAssetGroup(comp, g.fit_height, g.pivot);
        assetGroup.add(comp);
      }
      obj = assetGroup;
    } else if (g.kind === "decal") {
      const geom = createDecalGeometry(g.size[0], g.size[1], g.facing ?? "+z");
      const tex = textureByAssetId?.get(g.asset_id) ?? null;
      const matParams: THREE.MeshStandardMaterialParameters = {
        map: tex,
        transparent: true,
        roughness: g.roughness ?? 0.5,
        metalness: 0.0,
        polygonOffset: true,
        polygonOffsetFactor: -1,
        polygonOffsetUnits: -1,
      };
      if (g.emission_strength > 0) {
        matParams.emissive = new THREE.Color(1, 1, 1);
        matParams.emissiveMap = tex;
        matParams.emissiveIntensity = g.emission_strength;
      }
      const mesh = new THREE.Mesh(geom, new THREE.MeshStandardMaterial(matParams));
      mesh.castShadow = false;
      mesh.receiveShadow = true;
      obj = mesh;
    } else if (g.kind === "camera") {
      const fovDeg = horizontalToVerticalFovDeg(g.lens_mm, g.sensor_width_mm, aspect);
      const near = g.clip_start_m ?? 0.05;
      const far = g.clip_end_m ?? 1000;
      const cam = new THREE.PerspectiveCamera(fovDeg, aspect, near, far);
      camerasById.set(node.id, cam);
      if (node.track_to) {
        trackToByCamId.set(node.id, node.track_to);
      }
      baseState.lensMm = g.lens_mm;
      baseState.sensorWidthMm = g.sensor_width_mm;
      obj = cam;
    } else {
      throw new Error(`Unsupported geometry kind in Three.js target: ${(g as { kind: string }).kind}`);
    }

    obj.name = node.id;
    const parentObj = node.parent ? objectsById.get(node.parent) : worldRoot;
    if (!parentObj) {
      throw new Error(`Parent '${node.parent}' not found for '${node.id}'`);
    }
    parentObj.add(obj);

    const tf = node.transform;
    obj.position.set(tf.location[0], tf.location[1], tf.location[2]);
    obj.rotation.set(
      tf.rotation_euler[0],
      tf.rotation_euler[1],
      tf.rotation_euler[2],
      reverseRotationOrder(tf.rotation_order),
    );
    obj.scale.set(tf.scale[0], tf.scale[1], tf.scale[2]);
    if (node.deform?.bend) {
      const bState = createBendState(obj, node.deform.bend);
      if (bState) {
        bendsByNode.set(node.id, bState);
        if (Math.abs(bState.baseAngle) > 1e-6) {
          applyBendDeform(bState, bState.baseAngle);
        }
      }
    }
    objectsById.set(node.id, obj);
    baseStates.set(node.id, baseState);
  }

  for (const node of ir.objects) {
    if (!node.pivot) {
      continue;
    }
    const obj = objectsById.get(node.id)!;
    const [px, py, pz] = node.pivot;
    const pivotGroup = new THREE.Group();
    pivotGroup.name = `${node.id}.pivot`;
    const parent = obj.parent ?? worldRoot;
    parent.add(pivotGroup);
    pivotGroup.position.set(obj.position.x + px, obj.position.y + py, obj.position.z + pz);
    pivotGroup.rotation.order = obj.rotation.order;
    pivotGroup.add(obj);
    obj.position.set(-px, -py, -pz);
    pivotsById.set(node.id, pivotGroup);

    // For pivoted nodes, rotation_euler tracks drive pivotGroup around [0, 0, 0]
    const bState = baseStates.get(node.id)!;
    bState.location = [-px, -py, -pz];
    bState.rotation = [0, 0, 0];
  }

  worldRoot.updateMatrixWorld(true);

  let activeCameraId: string;
  let activeCamera: THREE.PerspectiveCamera;
  const targetVec = new THREE.Vector3();

  for (const [camId, targetId] of trackToByCamId.entries()) {
    const cam = camerasById.get(camId)!;
    const targetObj = objectsById.get(targetId);
    if (!targetObj) {
      throw new Error(`Camera '${camId}' track_to target '${targetId}' not found`);
    }
    targetObj.getWorldPosition(targetVec);
    cam.up.set(...computeCameraUpWorld(false));
    cam.lookAt(targetVec);
  }

  if (camerasById.size > 0) {
    const firstCutId = resolveActiveCameraId(ir, ir.video.frame_start);
    const chosenId = firstCutId && camerasById.has(firstCutId) ? firstCutId : camerasById.keys().next().value!;
    activeCameraId = chosenId;
    activeCamera = camerasById.get(chosenId)!;
  } else if (ir.camera) {
    const c = ir.camera;
    const fovDeg = horizontalToVerticalFovDeg(c.lens_mm, c.sensor_width_mm, aspect);
    const cam = new THREE.PerspectiveCamera(
      fovDeg,
      aspect,
      c.clip_start_m ?? 0.05,
      c.clip_end_m ?? 1000,
    );
    cam.name = "engine_camera";
    worldRoot.add(cam);
    cam.position.set(c.location[0], c.location[1], c.location[2]);
    worldRoot.updateMatrixWorld(true);

    const dx = c.look_at[0] - c.location[0];
    const dy = c.look_at[1] - c.location[1];
    const dz = c.look_at[2] - c.location[2];
    const isTop = Math.abs(dx) < 1e-6 && Math.abs(dy) < 1e-6 && dz < 0;

    targetVec.set(c.look_at[0], c.look_at[1], c.look_at[2]);
    worldRoot.localToWorld(targetVec);
    cam.up.set(...computeCameraUpWorld(isTop));
    cam.lookAt(targetVec);
    camerasById.set("engine_camera", cam);
    activeCameraId = "engine_camera";
    activeCamera = cam;
  } else {
    throw new Error("SceneIR specifies neither camera nodes nor static camera");
  }

  const bg = ir.environment.sky?.color ?? ir.environment.background;
  scene.background = new THREE.Color().setRGB(bg[0], bg[1], bg[2], THREE.LinearSRGBColorSpace);

  const ambient = new THREE.HemisphereLight(0xffffff, 0x333840, 0.35);
  scene.add(ambient);

  ir.lights.forEach((lt, idx) => {
    const color = new THREE.Color().setRGB(lt.color[0], lt.color[1], lt.color[2], THREE.LinearSRGBColorSpace);
    if (lt.type === "SUN" || lt.type === "AREA") {
      const intensity = lt.type === "SUN" ? lt.energy * 0.9 : Math.min(4.0, lt.energy / 80.0);
      const dirLight = new THREE.DirectionalLight(color, intensity);
      dirLight.name = `engine_light_${idx}`;
      if (lt.location) {
        dirLight.position.set(lt.location[0], lt.location[1], lt.location[2]);
      } else {
        dirLight.position.set(0, 0, 5);
      }
      dirLight.rotation.set(lt.rotation_euler[0], lt.rotation_euler[1], lt.rotation_euler[2], "ZYX");
      dirLight.target.position.set(0, 0, -1);
      dirLight.add(dirLight.target);
      if (idx === 0) {
        dirLight.castShadow = true;
        dirLight.shadow.mapSize.set(2048, 2048);
        dirLight.shadow.bias = -0.00025;
        dirLight.shadow.normalBias = 0.002;
      }
      worldRoot.add(dirLight);
    } else if (lt.type === "POINT") {
      // Align Blender point light radiant Watts to Three.js candela (W / 4π)
      const candela = lt.energy / (4 * Math.PI);
      const ptLight = new THREE.PointLight(color, candela, 0, 2);
      ptLight.name = `engine_light_${idx}`;
      if (lt.location) {
        ptLight.position.set(lt.location[0], lt.location[1], lt.location[2]);
      }
      if (idx === 0) {
        ptLight.castShadow = true;
        ptLight.shadow.mapSize.set(1024, 1024);
        ptLight.shadow.bias = -0.00025;
      }
      worldRoot.add(ptLight);
    } else if (lt.type === "SPOT") {
      const candela = lt.energy / (4 * Math.PI);
      const spLight = new THREE.SpotLight(color, candela, 0, Math.PI / 4, 0.25, 2);
      spLight.name = `engine_light_${idx}`;
      if (lt.location) {
        spLight.position.set(lt.location[0], lt.location[1], lt.location[2]);
      }
      spLight.rotation.set(lt.rotation_euler[0], lt.rotation_euler[1], lt.rotation_euler[2], "ZYX");
      spLight.target.position.set(0, 0, -1);
      spLight.add(spLight.target);
      if (idx === 0) {
        spLight.castShadow = true;
        spLight.shadow.mapSize.set(1024, 1024);
        spLight.shadow.bias = -0.00025;
      }
      worldRoot.add(spLight);
    }
  });

  const built: BuiltScene = {
    scene,
    worldRoot,
    objectsById,
    pivotsById,
    camerasById,
    trackToByCamId,
    baseStates,
    morphMeshesByNode,
    bendsByNode,
    activeCameraId,
    activeCamera,
  };
  evaluateSceneAtFrame(built, ir, ir.video.frame_start);

  const subjectBox = computeNonFloorSubjectBox(worldRoot, camerasById);
  const sceneRadius = fitShadowCamerasToSubjectBox(worldRoot, subjectBox);

  if (ir.environment.floor) {
    const fl = ir.environment.floor;
    const floorGeom = new THREE.PlaneGeometry(fl.size, fl.size);
    const solidFraction = Math.min(0.45, Math.max(0.08, (sceneRadius * 2.2) / Math.max(1.0, fl.size * 0.5)));
    const alphaMap = createFloorAlphaFadeTexture(solidFraction);
    const floorMat = new THREE.MeshStandardMaterial({
      color: new THREE.Color().setRGB(fl.color[0], fl.color[1], fl.color[2], THREE.LinearSRGBColorSpace),
      roughness: 0.82,
      metalness: 0.0,
      envMapIntensity: 0.25,
      polygonOffset: true,
      polygonOffsetFactor: 1,
      polygonOffsetUnits: 1,
      ...(alphaMap ? { alphaMap, transparent: true, depthWrite: false } : {}),
    });
    const floorMesh = new THREE.Mesh(floorGeom, floorMat);
    floorMesh.name = "engine_floor";
    floorMesh.position.z = -0.0002;
    floorMesh.receiveShadow = true;
    worldRoot.add(floorMesh);
  }

  return built;
}

/**
 * Evaluates all IR tracks, pivots, `track_to` constraints, and camera cuts at `frame`.
 */
export function evaluateSceneAtFrame(
  built: BuiltScene,
  ir: SceneIR,
  frame: number,
): { activeCameraId: string; activeCamera: THREE.PerspectiveCamera } {
  // 1. Restore base values before applying track channels at `frame`
  for (const [id, b] of built.baseStates.entries()) {
    const obj = built.objectsById.get(id);
    if (!obj) {
      continue;
    }
    const piv = built.pivotsById.get(id);
    if (piv) {
      piv.rotation.set(b.rotation[0], b.rotation[1], b.rotation[2], piv.rotation.order);
    } else {
      obj.position.set(b.location[0], b.location[1], b.location[2]);
      obj.rotation.set(b.rotation[0], b.rotation[1], b.rotation[2], obj.rotation.order);
    }
    obj.scale.set(b.scale[0], b.scale[1], b.scale[2]);

    if (b.color && obj instanceof THREE.Mesh && obj.material instanceof THREE.MeshStandardMaterial) {
      obj.material.color.setRGB(b.color[0], b.color[1], b.color[2], THREE.LinearSRGBColorSpace);
    }
    if (b.lensMm !== undefined && b.sensorWidthMm !== undefined && obj instanceof THREE.PerspectiveCamera) {
      const nextFov = horizontalToVerticalFovDeg(b.lensMm, b.sensorWidthMm, obj.aspect);
      if (Math.abs(obj.fov - nextFov) > 1e-6) {
        obj.fov = nextFov;
        obj.updateProjectionMatrix();
      }
    }
    if (b.morphBases) {
      for (const mb of b.morphBases) {
        if (mb.mesh.morphTargetInfluences) {
          for (let i = 0; i < mb.values.length; i++) {
            mb.mesh.morphTargetInfluences[i] = mb.values[i];
          }
        }
      }
    }
  }

  for (const bendState of built.bendsByNode.values()) {
    bendState.currentAngle = bendState.baseAngle;
  }

  // 2. Evaluate tracks
  for (const trk of ir.tracks) {
    const val = evaluateTrack(trk.keys, frame);
    if (val === null) {
      continue;
    }
    const objId = trk.target.object;
    const ch = trk.target.channel;
    const obj = built.objectsById.get(objId);
    if (!obj) {
      continue;
    }

    if (ch === "location.x") {
      obj.position.x = val;
    } else if (ch === "location.y") {
      obj.position.y = val;
    } else if (ch === "location.z") {
      obj.position.z = val;
    } else if (ch === "rotation_euler.x") {
      (built.pivotsById.get(objId) ?? obj).rotation.x = val;
    } else if (ch === "rotation_euler.y") {
      (built.pivotsById.get(objId) ?? obj).rotation.y = val;
    } else if (ch === "rotation_euler.z") {
      (built.pivotsById.get(objId) ?? obj).rotation.z = val;
    } else if (ch === "scale.x") {
      obj.scale.x = val;
    } else if (ch === "scale.y") {
      obj.scale.y = val;
    } else if (ch === "scale.z") {
      obj.scale.z = val;
    } else if (
      (ch === "material.color.r" || ch === "material.color.g" || ch === "material.color.b") &&
      obj instanceof THREE.Mesh &&
      obj.material instanceof THREE.MeshStandardMaterial
    ) {
      if (ch === "material.color.r") obj.material.color.r = val;
      if (ch === "material.color.g") obj.material.color.g = val;
      if (ch === "material.color.b") obj.material.color.b = val;
    } else if (ch === "camera.lens_mm" && obj instanceof THREE.PerspectiveCamera) {
      const b = built.baseStates.get(objId);
      const sensorW = b?.sensorWidthMm ?? 36;
      obj.fov = horizontalToVerticalFovDeg(val, sensorW, obj.aspect);
      obj.updateProjectionMatrix();
    } else if (ch.startsWith("shape_key.")) {
      const skName = ch.slice("shape_key.".length);
      const morphMeshes = built.morphMeshesByNode.get(objId) ?? [];
      for (const m of morphMeshes) {
        const idx = m.morphTargetDictionary?.[skName];
        if (idx !== undefined && m.morphTargetInfluences) {
          m.morphTargetInfluences[idx] = val;
        }
      }
    } else if (ch === "deform.bend.angle") {
      const bendState = built.bendsByNode.get(objId);
      if (bendState) {
        bendState.currentAngle = val;
      }
    }
  }

  for (const bendState of built.bendsByNode.values()) {
    if (Math.abs(bendState.currentAngle - bendState.lastAngle) > 1e-7) {
      applyBendDeform(bendState, bendState.currentAngle);
    }
  }

  // 3. Update world matrices, then re-evaluate track_to cameras in world space
  built.worldRoot.updateMatrixWorld(true);
  if (built.trackToByCamId.size > 0) {
    const targetVec = new THREE.Vector3();
    for (const [camId, targetId] of built.trackToByCamId.entries()) {
      const cam = built.camerasById.get(camId);
      const targetObj = built.objectsById.get(targetId);
      if (cam && targetObj) {
        targetObj.getWorldPosition(targetVec);
        cam.up.set(...computeCameraUpWorld(false));
        cam.lookAt(targetVec);
      }
    }
    built.worldRoot.updateMatrixWorld(true);
  }

  // 4. Resolve active cut camera for `frame`
  const cutCamId = resolveActiveCameraId(ir, frame);
  if (cutCamId && built.camerasById.has(cutCamId)) {
    built.activeCameraId = cutCamId;
    built.activeCamera = built.camerasById.get(cutCamId)!;
  }
  return { activeCameraId: built.activeCameraId, activeCamera: built.activeCamera };
}
