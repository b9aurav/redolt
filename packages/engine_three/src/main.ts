import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";
import { buildSceneFromIR, evaluateSceneAtFrame, type BuiltScene } from "./scene.js";
import type { SceneIR } from "./types.js";

interface Stage1DiagPayload {
  code?: string;
  message?: string;
  hint?: string | null;
  src?: { file?: string; line?: number; column?: number; yaml_path?: string };
}

function formatStage1Overlay(errors: Stage1DiagPayload[]): string {
  return errors
    .map((e) => {
      const s = e.src;
      const loc = s && s.file ? `${s.file}:${s.line ?? 1}:${s.column ?? 1} (${s.yaml_path ?? ""})` : "";
      const head = `${e.code ?? "E_SCHEMA"}${loc ? ` [${loc}]` : ""}: ${e.message ?? "Compile error"}`;
      return e.hint ? `${head}\n  hint: ${e.hint}` : head;
    })
    .join("\n\n");
}

function applyToneMapping(renderer: THREE.WebGLRenderer, ir: SceneIR): void {
  const cm = ir.output.color_management;
  if (!cm || cm.view_transform === "AgX") {
    renderer.toneMapping = THREE.AgXToneMapping;
  } else if (cm.view_transform === "Filmic") {
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
  } else {
    renderer.toneMapping = THREE.NoToneMapping;
  }
  renderer.toneMappingExposure = cm && typeof cm.exposure === "number" ? Math.pow(2, cm.exposure) : 1.0;
}

async function fetchJsonNoCache<T>(url: string): Promise<T> {
  const res = await fetch(`${url}?t=${Date.now()}`, { cache: "no-store" });
  if (!res.ok) {
    throw new Error(`Failed to load ${url} (${res.status})`);
  }
  return res.json();
}

async function loadBundle(): Promise<void> {
  const statusEl = document.getElementById("status")!;
  const errorOverlay = document.getElementById("error-overlay")!;
  const canvasWrap = document.getElementById("viewport")!;
  const camSelect = document.getElementById("camera-select") as HTMLSelectElement;
  const modeBtn = document.getElementById("mode-btn") as HTMLButtonElement;
  const playBtn = document.getElementById("play-btn") as HTMLButtonElement;
  const loopBtn = document.getElementById("loop-btn") as HTMLButtonElement;
  const scrub = document.getElementById("scrub") as HTMLInputElement;
  const frameLabel = document.getElementById("frame-label")!;

  const meshesByHash = new Map<string, ArrayBuffer>();
  const gltfByAssetKey = new Map<string, THREE.Object3D>();
  const gltfLoader = new GLTFLoader();

  async function syncSceneAssets(nextIr: SceneIR, forceHashes: Set<string>): Promise<Map<string, THREE.Object3D>> {
    const neededHashes = new Set<string>();
    for (const node of nextIr.objects) {
      if (node.geometry.kind === "mesh_recipe" && node.geometry.recipe_hash) {
        neededHashes.add(node.geometry.recipe_hash);
      }
    }
    await Promise.all(
      Array.from(neededHashes).map(async (hash) => {
        if (!meshesByHash.has(hash) || forceHashes.has(hash)) {
          const res = await fetch(`./meshes/${hash}.emsh?t=${Date.now()}`, { cache: "no-store" });
          if (!res.ok) {
            throw new Error(`Failed to load meshes/${hash}.emsh (${res.status})`);
          }
          meshesByHash.set(hash, await res.arrayBuffer());
        }
      }),
    );

    const gltfs = new Map<string, THREE.Object3D>();
    if (nextIr.assets && nextIr.assets.length > 0) {
      await Promise.all(
        nextIr.assets.map(async (asset) => {
          if (/\.(glb|gltf)$/i.test(asset.path)) {
            const key = `${asset.id}:${asset.sha256}`;
            let loaded = gltfByAssetKey.get(key);
            if (!loaded) {
              const gltf = await gltfLoader.loadAsync(`./${asset.path}?t=${Date.now()}`);
              loaded = gltf.scene;
              gltfByAssetKey.set(key, loaded);
            }
            gltfs.set(asset.id, loaded);
          }
        }),
      );
    }
    return gltfs;
  }

  let ir = await fetchJsonNoCache<SceneIR>("./scene_ir.json");
  let gltfs = await syncSceneAssets(ir, new Set());
  let built: BuiltScene = buildSceneFromIR(ir, meshesByHash, gltfs);

  let fStart = ir.video.frame_start;
  let fEnd = ir.video.frame_end;
  let fps = Math.max(1, ir.video.fps);
  let currentFrame = fStart;
  let playing = ir.tracks.length > 0 || (ir.cuts?.length ?? 0) > 1;
  let loop = true;
  let orbitMode = false;
  let manualCamId: string | null = null;
  let accumSec = 0;
  let lastNow = performance.now();
  let lastReloadSha: string | null = null;

  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.shadowMap.enabled = true;
  applyToneMapping(renderer, ir);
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

  function populateCameraSelect(): void {
    camSelect.innerHTML = "";
    for (const camId of built.camerasById.keys()) {
      const opt = document.createElement("option");
      opt.value = camId;
      opt.textContent = camId;
      camSelect.appendChild(opt);
    }
    if (manualCamId && !built.camerasById.has(manualCamId)) {
      manualCamId = null;
    }
  }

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
    scrub.min = String(fStart);
    scrub.max = String(fEnd);
    scrub.step = "1";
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

  async function hotReload(changedHashes: string[]): Promise<void> {
    const prevFrame = currentFrame;
    const nextIr = await fetchJsonNoCache<SceneIR>("./scene_ir.json");
    const nextGltfs = await syncSceneAssets(nextIr, new Set(changedHashes));
    const nextBuilt = buildSceneFromIR(nextIr, meshesByHash, nextGltfs);

    ir = nextIr;
    gltfs = nextGltfs;
    built = nextBuilt;
    fStart = ir.video.frame_start;
    fEnd = ir.video.frame_end;
    fps = Math.max(1, ir.video.fps);

    applyToneMapping(renderer, ir);
    populateCameraSelect();
    resize();
    // Preserve current scrub frame & orbit camera across live reload
    applyFrame(Math.max(fStart, Math.min(fEnd, prevFrame)));
    errorOverlay.style.display = "none";
    errorOverlay.textContent = "";
    statusEl.classList.remove("error");
    statusEl.textContent = `Live: ${ir.objects.length} nodes (${meshesByHash.size} EMSH)`;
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

  window.addEventListener("resize", resize);
  populateCameraSelect();
  resize();
  applyFrame(currentFrame);
  statusEl.textContent = `Loaded ${ir.objects.length} nodes (${meshesByHash.size} EMSH)`;

  // Connect to SSE live reload only when served by `engine export-web --watch`
  fetch("./__watch", { cache: "no-store" })
    .then((r) => (r.ok ? r.json() : null))
    .then((info) => {
      if (!info || !info.watch) return;
      const evSrc = new EventSource("./__events");
      evSrc.addEventListener("reload", (ev) => {
        const payload = JSON.parse((ev as MessageEvent).data) as {
          ir_sha256?: string;
          changed_meshes?: string[];
        };
        if (payload.ir_sha256 && payload.ir_sha256 === lastReloadSha) {
          return;
        }
        lastReloadSha = payload.ir_sha256 ?? null;
        hotReload(payload.changed_meshes ?? []).catch((err) => {
          errorOverlay.style.display = "block";
          errorOverlay.textContent = `Reload failed: ${err instanceof Error ? err.message : String(err)}`;
        });
      });
      evSrc.addEventListener("stage1_error", (ev) => {
        const payload = JSON.parse((ev as MessageEvent).data) as { errors?: Stage1DiagPayload[] };
        errorOverlay.style.display = "block";
        errorOverlay.textContent = formatStage1Overlay(payload.errors ?? []);
        statusEl.textContent = "Stage 1 error";
        statusEl.classList.add("error");
      });
    })
    .catch(() => {
      // Static bundle without watch server
    });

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
