import * as THREE from "three";
import { buildEmshGeometry } from "./emsh.js";
import {
  computeCameraUpWorld,
  horizontalToVerticalFovDeg,
  reverseRotationOrder,
} from "./math.js";
import { createPrimitiveGeometry } from "./primitives.js";
import type { MaterialIR, ObjectNodeIR, SceneIR } from "./types.js";

export interface BuiltScene {
  scene: THREE.Scene;
  worldRoot: THREE.Group;
  objectsById: Map<string, THREE.Object3D>;
  pivotsById: Map<string, THREE.Group>;
  camerasById: Map<string, THREE.PerspectiveCamera>;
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

  const hasTransmission = spec.transmission !== undefined && spec.transmission !== null && spec.transmission > 0;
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

  if (hasTransmission) {
    params.transmission = spec.transmission ?? 0;
    if (spec.ior !== undefined && spec.ior !== null) {
      params.ior = spec.ior;
    }
    return new THREE.MeshPhysicalMaterial(params);
  }

  return new THREE.MeshStandardMaterial(params);
}

export function buildSceneFromIR(
  ir: SceneIR,
  meshesByHash: Map<string, ArrayBuffer>,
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
  const geometryCache = new Map<string, THREE.BufferGeometry>();

  for (const node of orderNodesParentsFirst(ir.objects)) {
    let obj: THREE.Object3D;
    const g = node.geometry;

    if (g.kind === "group") {
      obj = new THREE.Group();
    } else if (g.kind === "primitive") {
      const geom = createPrimitiveGeometry(g.shape, g.size, g.segments);
      const mat = node.material ? createMaterial(node.material) : new THREE.MeshStandardMaterial();
      const mesh = new THREE.Mesh(geom, mat);
      mesh.castShadow = true;
      mesh.receiveShadow = true;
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
      const mat = node.material ? createMaterial(node.material) : new THREE.MeshStandardMaterial();
      const mesh = new THREE.Mesh(geom, mat);
      mesh.castShadow = true;
      mesh.receiveShadow = true;
      obj = mesh;
    } else if (g.kind === "camera") {
      const fovDeg = horizontalToVerticalFovDeg(g.lens_mm, g.sensor_width_mm, aspect);
      const near = g.clip_start_m ?? 0.05;
      const far = g.clip_end_m ?? 1000;
      const cam = new THREE.PerspectiveCamera(fovDeg, aspect, near, far);
      camerasById.set(node.id, cam);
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
    objectsById.set(node.id, obj);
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
  }

  worldRoot.updateMatrixWorld(true);

  let activeCamera: THREE.PerspectiveCamera | null = null;
  const targetVec = new THREE.Vector3();

  for (const node of ir.objects) {
    if (node.geometry.kind !== "camera") {
      continue;
    }
    const cam = camerasById.get(node.id)!;
    if (node.track_to) {
      const targetObj = objectsById.get(node.track_to);
      if (!targetObj) {
        throw new Error(`Camera '${node.id}' track_to target '${node.track_to}' not found`);
      }
      targetObj.getWorldPosition(targetVec);
      cam.up.set(...computeCameraUpWorld(false));
      cam.lookAt(targetVec);
    }
  }

  if (camerasById.size > 0) {
    const firstCutCam = ir.cuts && ir.cuts.length > 0 ? camerasById.get(ir.cuts[0].camera) : undefined;
    activeCamera = firstCutCam ?? camerasById.values().next().value!;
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
    activeCamera = cam;
  } else {
    throw new Error("SceneIR specifies neither camera nodes nor static camera");
  }

  // Environment background and floor
  const bg = ir.environment.sky?.color ?? ir.environment.background;
  scene.background = new THREE.Color().setRGB(bg[0], bg[1], bg[2], THREE.LinearSRGBColorSpace);

  if (ir.environment.floor) {
    const fl = ir.environment.floor;
    const floorGeom = new THREE.PlaneGeometry(fl.size, fl.size);
    const floorMat = new THREE.MeshStandardMaterial({
      color: new THREE.Color().setRGB(fl.color[0], fl.color[1], fl.color[2], THREE.LinearSRGBColorSpace),
      roughness: 0.5,
      metalness: 0.0,
    });
    const floorMesh = new THREE.Mesh(floorGeom, floorMat);
    floorMesh.name = "engine_floor";
    floorMesh.receiveShadow = true;
    worldRoot.add(floorMesh);
  }

  // Lights in canonical Z-up worldRoot (Blender SUN/AREA default emission is local -Z)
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
        dirLight.shadow.mapSize.set(1024, 1024);
      }
      worldRoot.add(dirLight);
    }
  });

  worldRoot.updateMatrixWorld(true);
  return { scene, worldRoot, objectsById, pivotsById, camerasById, activeCamera };
}
