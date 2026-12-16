import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";
import { buildSceneFromIR, evaluateSceneAtFrame } from "./scene.js";
import type { SceneIR } from "./types.js";

async function loadBundle(): Promise<void> {
  const statusEl = document.getElementById("status")!;
  const canvasWrap = document.getElementById("viewport")!;
  const camSelect = document.getElementById("camera-select") as HTMLSelectElement;
  const modeBtn = document.getElementById("mode-btn") as HTMLButtonElement;
  const playBtn = document.getElementById("play-btn") as HTMLButtonElement;
  const loopBtn = document.getElementById("loop-btn") as HTMLButtonElement;
  const scrub = document.getElementById("scrub") as HTMLInputElement;
  const frameLabel = document.getElementById("frame-label")!;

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

  const gltfByAssetId = new Map<string, THREE.Object3D>();
  if (ir.assets && ir.assets.length > 0) {
    const loader = new GLTFLoader();
    await Promise.all(
      ir.assets.map(async (asset) => {
        if (/\.(glb|gltf)$/i.test(asset.path)) {
          const gltf = await loader.loadAsync(`./${asset.path}`);
          gltfByAssetId.set(asset.id, gltf.scene);
        }
      }),
    );
  }

  const built = buildSceneFromIR(ir, meshesByHash, gltfByAssetId);
  const fStart = ir.video.frame_start;
  const fEnd = ir.video.frame_end;
  const fps = Math.max(1, ir.video.fps);

  let currentFrame = fStart;
  let playing = ir.tracks.length > 0 || (ir.cuts?.length ?? 0) > 1;
  let loop = true;
  let orbitMode = false;
  let manualCamId: string | null = null;
  let accumSec = 0;
  let lastNow = performance.now();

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

  const orbitCam = built.activeCamera.clone();
  const controls = new OrbitControls(orbitCam, renderer.domElement);
  controls.enableDamping = true;
  controls.enabled = false;
  if (ir.camera) {
    const t = new THREE.Vector3(...ir.camera.look_at);
    built.worldRoot.localToWorld(t);
    controls.target.copy(t);
  }
  controls.update();

  for (const camId of built.camerasById.keys()) {
    const opt = document.createElement("option");
    opt.value = camId;
    opt.textContent = camId;
    camSelect.appendChild(opt);
  }

  scrub.min = String(fStart);
  scrub.max = String(fEnd);
  scrub.step = "1";
  scrub.value = String(currentFrame);

  function getRenderCamera(): THREE.PerspectiveCamera {
    if (orbitMode) {
      return orbitCam;
    }
    if (manualCamId && built.camerasById.has(manualCamId)) {
      return built.camerasById.get(manualCamId)!;
    }
    return built.activeCamera;
  }

  function syncUi(): void {
    scrub.value = String(currentFrame);
    const sec = ((currentFrame - fStart) / fps).toFixed(2);
    frameLabel.textContent = `f ${currentFrame}/${fEnd} (${sec}s)`;
    playBtn.textContent = playing ? "Pause" : "Play";
    loopBtn.textContent = loop ? "Loop: On" : "Loop: Off";
    modeBtn.textContent = orbitMode ? "Orbit Inspect" : "Shot Camera";
    camSelect.value = manualCamId ?? built.activeCameraId;
  }

  function applyFrame(frame: number): void {
    currentFrame = Math.max(fStart, Math.min(fEnd, Math.round(frame)));
    evaluateSceneAtFrame(built, ir, currentFrame);
    const cam = getRenderCamera();
    const w = canvasWrap.clientWidth || window.innerWidth;
    const h = canvasWrap.clientHeight || window.innerHeight;
    const aspect = w / Math.max(1, h);
    if (Math.abs(cam.aspect - aspect) > 1e-4) {
      cam.aspect = aspect;
      cam.updateProjectionMatrix();
    }
    syncUi();
  }

  function enterOrbitFromShot(): void {
    if (orbitMode) return;
    const srcCam = getRenderCamera();
    srcCam.getWorldPosition(orbitCam.position);
    srcCam.getWorldQuaternion(orbitCam.quaternion);
    orbitCam.fov = srcCam.fov;
    orbitCam.near = srcCam.near;
    orbitCam.far = srcCam.far;
    orbitCam.aspect = srcCam.aspect;
    orbitCam.updateProjectionMatrix();
    const fwd = new THREE.Vector3(0, 0, -1).applyQuaternion(orbitCam.quaternion);
    controls.target.copy(orbitCam.position).addScaledVector(fwd, 2.5);
    orbitMode = true;
    controls.enabled = true;
    controls.update();
    syncUi();
  }

  playBtn.addEventListener("click", () => {
    if (!playing && currentFrame >= fEnd) {
      currentFrame = fStart;
      accumSec = 0;
    }
    playing = !playing;
    syncUi();
  });

  loopBtn.addEventListener("click", () => {
    loop = !loop;
    syncUi();
  });

  modeBtn.addEventListener("click", () => {
    if (orbitMode) {
      orbitMode = false;
      controls.enabled = false;
      syncUi();
    } else {
      enterOrbitFromShot();
    }
  });

  camSelect.addEventListener("change", () => {
    manualCamId = camSelect.value;
    orbitMode = false;
    controls.enabled = false;
    applyFrame(currentFrame);
  });

  scrub.addEventListener("input", () => {
    playing = false;
    accumSec = 0;
    applyFrame(Number(scrub.value));
  });

  window.addEventListener("keydown", (ev) => {
    if (ev.code === "Space" && ev.target === document.body) {
      ev.preventDefault();
      playBtn.click();
    }
  });

  function resize(): void {
    const w = canvasWrap.clientWidth || window.innerWidth;
    const h = canvasWrap.clientHeight || window.innerHeight;
    const aspect = w / Math.max(1, h);
    for (const cam of built.camerasById.values()) {
      cam.aspect = aspect;
      cam.updateProjectionMatrix();
    }
    orbitCam.aspect = aspect;
    orbitCam.updateProjectionMatrix();
    renderer.setSize(w, h, false);
  }

  window.addEventListener("resize", resize);
  resize();
  applyFrame(currentFrame);
  statusEl.textContent = `Loaded ${ir.objects.length} nodes (${hashes.size} EMSH)`;

  function animate(now: number): void {
    requestAnimationFrame(animate);
    const dt = Math.min(0.1, Math.max(0, (now - lastNow) / 1000));
    lastNow = now;
    if (playing && fEnd > fStart) {
      accumSec += dt;
      const stepFrames = Math.floor(accumSec * fps);
      if (stepFrames > 0) {
        accumSec -= stepFrames / fps;
        let next = currentFrame + stepFrames;
        if (next > fEnd) {
          if (loop) {
            next = fStart + ((next - fStart) % (fEnd - fStart + 1));
          } else {
            next = fEnd;
            playing = false;
          }
        }
        applyFrame(next);
      }
    }
    if (orbitMode) {
      controls.update();
    }
    renderer.render(built.scene, getRenderCamera());
  }
  requestAnimationFrame(animate);
}

loadBundle().catch((err) => {
  const statusEl = document.getElementById("status");
  if (statusEl) {
    statusEl.textContent = `Error: ${err instanceof Error ? err.message : String(err)}`;
    statusEl.classList.add("error");
  }
  console.error(err);
});
