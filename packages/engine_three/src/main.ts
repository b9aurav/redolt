import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { buildSceneFromIR } from "./scene.js";
import type { SceneIR } from "./types.js";

async function loadBundle(): Promise<void> {
  const statusEl = document.getElementById("status")!;
  const canvasWrap = document.getElementById("viewport")!;
  const camSelect = document.getElementById("camera-select") as HTMLSelectElement | null;

  const irRes = await fetch("./scene_ir.json");
  if (!irRes.ok) {
    throw new Error(`Failed to load scene_ir.json (${irRes.status})`);
  }
  const ir: SceneIR = await irRes.json();

  const hashes = new Set<string>();
  for (const node of ir.objects) {
    if (node.geometry.kind === "mesh_recipe" && node.geometry.recipe_hash) {
      hashes.add(node.geometry.recipe_hash);
    }
  }

  const meshesByHash = new Map<string, ArrayBuffer>();
  await Promise.all(
    Array.from(hashes).map(async (hash) => {
      const res = await fetch(`./meshes/${hash}.emsh`);
      if (!res.ok) {
        throw new Error(`Failed to load meshes/${hash}.emsh (${res.status})`);
      }
      meshesByHash.set(hash, await res.arrayBuffer());
    }),
  );

  const built = buildSceneFromIR(ir, meshesByHash);
  let activeCamera = built.activeCamera;

  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.shadowMap.enabled = true;

  const cm = ir.output.color_management;
  if (!cm || cm.view_transform === "AgX") {
    renderer.toneMapping = THREE.AgXToneMapping;
  } else if (cm.view_transform === "Filmic") {
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
  }
  if (cm && typeof cm.exposure === "number") {
    renderer.toneMappingExposure = Math.pow(2, cm.exposure);
  }

  canvasWrap.appendChild(renderer.domElement);

  const controls = new OrbitControls(activeCamera, renderer.domElement);
  controls.enableDamping = true;
  if (ir.camera) {
    const t = new THREE.Vector3(...ir.camera.look_at);
    built.worldRoot.localToWorld(t);
    controls.target.copy(t);
  }
  controls.update();

  if (camSelect && built.camerasById.size > 0) {
    for (const [camId, cam] of built.camerasById.entries()) {
      const opt = document.createElement("option");
      opt.value = camId;
      opt.textContent = camId;
      if (cam === activeCamera) {
        opt.selected = true;
      }
      camSelect.appendChild(opt);
    }
    camSelect.addEventListener("change", () => {
      const chosen = built.camerasById.get(camSelect.value);
      if (chosen) {
        activeCamera = chosen;
        controls.object = activeCamera;
        resize();
        controls.update();
      }
    });
  }

  function resize(): void {
    const w = canvasWrap.clientWidth || window.innerWidth;
    const h = canvasWrap.clientHeight || window.innerHeight;
    activeCamera.aspect = w / Math.max(1, h);
    activeCamera.updateProjectionMatrix();
    renderer.setSize(w, h, false);
  }

  window.addEventListener("resize", resize);
  resize();
  statusEl.textContent = `Loaded ${ir.objects.length} nodes (${hashes.size} EMSH meshes)`;

  function animate(): void {
    requestAnimationFrame(animate);
    controls.update();
    renderer.render(built.scene, activeCamera);
  }
  animate();
}

loadBundle().catch((err) => {
  const statusEl = document.getElementById("status");
  if (statusEl) {
    statusEl.textContent = `Error: ${err instanceof Error ? err.message : String(err)}`;
    statusEl.classList.add("error");
  }
  console.error(err);
});
