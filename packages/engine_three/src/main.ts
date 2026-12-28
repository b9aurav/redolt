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
  const sep = url.includes("?") ? "&" : "?";
  const res = await fetch(`${url}${sep}t=${Date.now()}`, { cache: "no-store" });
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

  const editorPane = document.getElementById("editor-pane")!;
  const splitter = document.getElementById("splitter")!;
  const editorToggleBtn = document.getElementById("editor-toggle-btn") as HTMLButtonElement;
  const fileSelect = document.getElementById("file-select") as HTMLSelectElement;
  const editorFilename = document.getElementById("editor-filename")!;
  const autoBtn = document.getElementById("auto-btn") as HTMLButtonElement;
  const saveBtn = document.getElementById("save-btn") as HTMLButtonElement;
  const editState = document.getElementById("edit-state")!;
  const yamlEditor = document.getElementById("yaml-editor") as HTMLTextAreaElement;

  const meshesByHash = new Map<string, ArrayBuffer>();
  const gltfByAssetKey = new Map<string, THREE.Object3D>();
  const textureByAssetKey = new Map<string, THREE.Texture>();
  const gltfLoader = new GLTFLoader();
  const textureLoader = new THREE.TextureLoader();

  function emshFilename(recipeHash: string): string {
    return `${recipeHash.replace(/[:/\\]/g, "_")}.emsh`;
  }

  async function syncSceneAssets(
    nextIr: SceneIR,
    forceHashes: Set<string>,
  ): Promise<{ gltfs: Map<string, THREE.Object3D>; textures: Map<string, THREE.Texture> }> {
    const neededHashes = new Set<string>();
    for (const node of nextIr.objects) {
      if (node.geometry.kind === "mesh_recipe" && node.geometry.recipe_hash) {
        neededHashes.add(node.geometry.recipe_hash);
      }
    }
    await Promise.all(
      Array.from(neededHashes).map(async (hash) => {
        if (!meshesByHash.has(hash) || forceHashes.has(hash)) {
          const fname = emshFilename(hash);
          const res = await fetch(`./meshes/${fname}?t=${Date.now()}`, { cache: "no-store" });
          if (!res.ok) {
            throw new Error(`Failed to load meshes/${fname} (${res.status})`);
          }
          meshesByHash.set(hash, await res.arrayBuffer());
        }
      }),
    );

    const gltfs = new Map<string, THREE.Object3D>();
    const textures = new Map<string, THREE.Texture>();
    if (nextIr.assets && nextIr.assets.length > 0) {
      await Promise.all(
        nextIr.assets.map(async (asset) => {
          const key = `${asset.id}:${asset.sha256}`;
          if (/\.(glb|gltf)$/i.test(asset.path)) {
            let loaded = gltfByAssetKey.get(key);
            if (!loaded) {
              const gltf = await gltfLoader.loadAsync(`./${asset.path}?t=${Date.now()}`);
              loaded = gltf.scene;
              gltfByAssetKey.set(key, loaded);
            }
            gltfs.set(asset.id, loaded);
          } else if (/\.(png|jpe?g)$/i.test(asset.path)) {
            let tex = textureByAssetKey.get(key);
            if (!tex) {
              tex = await textureLoader.loadAsync(`./${asset.path}?t=${Date.now()}`);
              tex.colorSpace = THREE.SRGBColorSpace;
              textureByAssetKey.set(key, tex);
            }
            textures.set(asset.id, tex);
          }
        }),
      );
    }
    return { gltfs, textures };
  }

  let ir = await fetchJsonNoCache<SceneIR>("./scene_ir.json");
  let sceneAssets = await syncSceneAssets(ir, new Set());
  let built: BuiltScene = buildSceneFromIR(ir, meshesByHash, sceneAssets.gltfs, sceneAssets.textures);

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
  renderer.transmissionResolutionScale = 1.0;
  applyToneMapping(renderer, ir);
  canvasWrap.appendChild(renderer.domElement);

  const orbitCam = built.activeCamera.clone();
  const controls = new OrbitControls(orbitCam, renderer.domElement);
  controls.enableDamping = true;
  controls.maxPolarAngle = Math.PI / 2 - 0.03;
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

  function resolveOrbitTarget(cam: THREE.PerspectiveCamera): THREE.Vector3 {
    const camId = manualCamId ?? built.activeCameraId;
    const trackTargetId = built.trackToByCamId.get(camId);
    const trackedObj = trackTargetId ? built.objectsById.get(trackTargetId) : undefined;
    if (trackedObj) {
      const pos = new THREE.Vector3();
      trackedObj.getWorldPosition(pos);
      return pos;
    }
    if (ir.camera?.look_at) {
      const t = new THREE.Vector3(...ir.camera.look_at);
      built.worldRoot.localToWorld(t);
      return t;
    }
    const fwd = new THREE.Vector3(0, 0, -1).applyQuaternion(cam.quaternion);
    return cam.position.clone().addScaledVector(fwd, 2.5);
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
    controls.target.copy(resolveOrbitTarget(srcCam));
    orbitMode = true;
    controls.enabled = true;
    controls.update();
    syncUi();
  }

  function resize(): void {
    const w = Math.max(1, canvasWrap.clientWidth || window.innerWidth);
    const h = Math.max(1, canvasWrap.clientHeight || window.innerHeight);
    const aspect = w / h;
    for (const cam of built.camerasById.values()) {
      cam.aspect = aspect;
      cam.updateProjectionMatrix();
    }
    orbitCam.aspect = aspect;
    orbitCam.updateProjectionMatrix();
    renderer.setSize(w, h, false);
  }

  async function hotReload(changedHashes: string[], resetView = false): Promise<void> {
    const prevFrame = currentFrame;
    const nextIr = await fetchJsonNoCache<SceneIR>("./scene_ir.json");
    const nextAssets = await syncSceneAssets(nextIr, new Set(changedHashes));
    const nextBuilt = buildSceneFromIR(nextIr, meshesByHash, nextAssets.gltfs, nextAssets.textures);

    ir = nextIr;
    sceneAssets = nextAssets;
    built = nextBuilt;
    fStart = ir.video.frame_start;
    fEnd = ir.video.frame_end;
    fps = Math.max(1, ir.video.fps);

    if (resetView) {
      manualCamId = null;
      orbitMode = false;
      controls.enabled = false;
      playing = ir.tracks.length > 0 || (ir.cuts?.length ?? 0) > 1;
      accumSec = 0;
    }

    applyToneMapping(renderer, ir);
    populateCameraSelect();
    resize();
    const targetFrame = resetView ? fStart : Math.max(fStart, Math.min(fEnd, prevFrame));
    applyFrame(targetFrame);
    errorOverlay.style.display = "none";
    errorOverlay.textContent = "";
    statusEl.classList.remove("error");
    statusEl.textContent = `Live: ${ir.objects.length} nodes (${meshesByHash.size} EMSH)`;
  }

  // Split-pane YAML editor state (active in --watch mode)
  let editorOpen = false;
  let autoSave = true;
  let activeFile = "";
  let dirty = false;
  let saving = false;
  let autoTimer: number | null = null;

  function setEditState(label: string, cls: "ok" | "dirty" | "err" | ""): void {
    editState.textContent = label;
    editState.className = cls;
  }

  function setEditorOpen(open: boolean): void {
    editorOpen = open;
    editorPane.classList.toggle("open", open);
    splitter.classList.toggle("open", open);
    editorToggleBtn.textContent = open ? "Hide Editor" : "Editor";
    resize();
  }

  async function openYamlFile(relPath: string): Promise<void> {
    const data = await fetchJsonNoCache<{ path: string; content: string }>(
      `./__file?path=${encodeURIComponent(relPath)}`,
    );
    activeFile = data.path;
    editorFilename.textContent = data.path;
    yamlEditor.value = data.content;
    dirty = false;
    setEditState("Synced", "ok");
  }

  async function saveActiveFile(): Promise<void> {
    if (!activeFile || saving) return;
    if (autoTimer !== null) {
      window.clearTimeout(autoTimer);
      autoTimer = null;
    }
    saving = true;
    const snapshotContent = yamlEditor.value;
    setEditState("Saving...", "dirty");
    try {
      const res = await fetch("./__file", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: activeFile, content: snapshotContent }),
      });
      const payload = (await res.json()) as {
        status?: string;
        ir_sha256?: string;
        changed_meshes?: string[];
        errors?: Stage1DiagPayload[];
        message?: string;
      };
      if (!res.ok) {
        setEditState("Save failed", "err");
        errorOverlay.style.display = "block";
        errorOverlay.textContent = payload.message ?? `HTTP ${res.status}`;
        return;
      }
      if (yamlEditor.value === snapshotContent) {
        dirty = false;
      }
      if (payload.status === "stage1_error") {
        setEditState("Error", "err");
        errorOverlay.style.display = "block";
        errorOverlay.textContent = formatStage1Overlay(payload.errors ?? []);
        statusEl.textContent = "Stage 1 error";
        statusEl.classList.add("error");
      } else {
        setEditState(dirty ? "Modified" : "Synced", dirty ? "dirty" : "ok");
        if (payload.ir_sha256 && payload.ir_sha256 !== lastReloadSha) {
          lastReloadSha = payload.ir_sha256;
          await hotReload(payload.changed_meshes ?? []);
        }
      }
    } catch (err) {
      setEditState("Save failed", "err");
      errorOverlay.style.display = "block";
      errorOverlay.textContent = err instanceof Error ? err.message : String(err);
    } finally {
      saving = false;
      if (dirty && autoSave && autoTimer === null) {
        autoTimer = window.setTimeout(() => {
          autoTimer = null;
          void saveActiveFile();
        }, 450);
      }
    }
  }

  async function initWatchEditor(): Promise<void> {
    const list = await fetchJsonNoCache<{
      entry: string;
      scenes?: string[];
      models?: string[];
      files: string[];
    }>("./__files");
    fileSelect.innerHTML = "";
    const scenes = list.scenes ?? list.files;
    const models = list.models ?? [];
    if (scenes.length > 0) {
      const grp = document.createElement("optgroup");
      grp.label = "Scenes";
      for (const s of scenes) {
        const opt = document.createElement("option");
        opt.value = s;
        opt.textContent = s;
        grp.appendChild(opt);
      }
      fileSelect.appendChild(grp);
    }
    if (models.length > 0) {
      const grp = document.createElement("optgroup");
      grp.label = "Models (Solo)";
      for (const m of models) {
        const opt = document.createElement("option");
        opt.value = m;
        opt.textContent = m;
        grp.appendChild(opt);
      }
      fileSelect.appendChild(grp);
    }

    if (list.entry) {
      fileSelect.value = list.entry;
      await openYamlFile(list.entry);
    }
    fileSelect.classList.add("visible");
    editorToggleBtn.classList.add("visible");
    setEditorOpen(true);
  }

  async function switchActiveFile(relPath: string): Promise<void> {
    if (dirty && autoSave) {
      await saveActiveFile();
    }
    statusEl.textContent = `Loading ${relPath}...`;
    const res = await fetch("./__scene", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: relPath }),
    });
    const payload = (await res.json()) as {
      status?: string;
      entry?: string;
      ir_sha256?: string;
      changed_meshes?: string[];
      errors?: Stage1DiagPayload[];
      message?: string;
    };
    await openYamlFile(relPath);
    if (!res.ok) {
      errorOverlay.style.display = "block";
      errorOverlay.textContent = payload.message ?? `HTTP ${res.status}`;
      statusEl.textContent = "Switch failed";
      statusEl.classList.add("error");
      return;
    }
    if (payload.status === "stage1_error") {
      errorOverlay.style.display = "block";
      errorOverlay.textContent = formatStage1Overlay(payload.errors ?? []);
      statusEl.textContent = "Stage 1 error";
      statusEl.classList.add("error");
      setEditState("Error", "err");
      return;
    }
    if (payload.ir_sha256 && payload.ir_sha256 !== lastReloadSha) {
      lastReloadSha = payload.ir_sha256;
      await hotReload(payload.changed_meshes ?? [], true);
    }
  }

  // Draggable split divider
  let draggingSplit = false;
  splitter.addEventListener("mousedown", (ev) => {
    ev.preventDefault();
    draggingSplit = true;
  });
  window.addEventListener("mousemove", (ev) => {
    if (!draggingSplit) return;
    const totalW = window.innerWidth || 1;
    const pct = Math.max(20, Math.min(75, (ev.clientX / totalW) * 100));
    editorPane.style.flexBasis = `${pct.toFixed(1)}%`;
    resize();
  });
  window.addEventListener("mouseup", () => {
    draggingSplit = false;
  });

  editorToggleBtn.addEventListener("click", () => setEditorOpen(!editorOpen));
  autoBtn.addEventListener("click", () => {
    autoSave = !autoSave;
    autoBtn.textContent = autoSave ? "Auto: On" : "Auto: Off";
    if (!autoSave && autoTimer !== null) {
      window.clearTimeout(autoTimer);
      autoTimer = null;
    } else if (autoSave && dirty) {
      void saveActiveFile();
    }
  });
  saveBtn.addEventListener("click", () => void saveActiveFile());

  fileSelect.addEventListener("change", () => {
    void switchActiveFile(fileSelect.value);
  });

  yamlEditor.addEventListener("input", () => {
    dirty = true;
    setEditState("Modified", "dirty");
    if (autoSave) {
      if (autoTimer !== null) {
        window.clearTimeout(autoTimer);
      }
      autoTimer = window.setTimeout(() => {
        autoTimer = null;
        void saveActiveFile();
      }, 450);
    }
  });

  yamlEditor.addEventListener("keydown", (ev) => {
    if (ev.key === "Tab") {
      ev.preventDefault();
      const start = yamlEditor.selectionStart;
      const end = yamlEditor.selectionEnd;
      yamlEditor.setRangeText("  ", start, end, "end");
      yamlEditor.dispatchEvent(new Event("input"));
    }
  });

  window.addEventListener("keydown", (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s") {
      if (editorToggleBtn.classList.contains("visible")) {
        ev.preventDefault();
        void saveActiveFile();
      }
    } else if (ev.code === "Space" && ev.target === document.body) {
      ev.preventDefault();
      playBtn.click();
    }
  });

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

  const enableOrbitOnInteract = (): void => {
    if (!orbitMode) {
      enterOrbitFromShot();
    }
  };
  renderer.domElement.addEventListener("pointerdown", enableOrbitOnInteract, { capture: true });
  renderer.domElement.addEventListener("wheel", enableOrbitOnInteract, { capture: true, passive: true });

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

  if (typeof ResizeObserver !== "undefined") {
    new ResizeObserver(() => resize()).observe(canvasWrap);
  }
  window.addEventListener("resize", resize);
  populateCameraSelect();
  resize();
  applyFrame(currentFrame);
  statusEl.textContent = `Loaded ${ir.objects.length} nodes (${meshesByHash.size} EMSH)`;

  fetch("./__watch", { cache: "no-store" })
    .then((r) => (r.ok ? r.json() : null))
    .then(async (info) => {
      if (!info || !info.watch) return;
      if (info.editor) {
        await initWatchEditor();
      }
      const evSrc = new EventSource("./__events");
      evSrc.addEventListener("reload", (ev) => {
        const payload = JSON.parse((ev as MessageEvent).data) as {
          ir_sha256?: string;
          changed_meshes?: string[];
          reset_view?: boolean;
        };
        if (payload.ir_sha256 && payload.ir_sha256 === lastReloadSha) {
          return;
        }
        lastReloadSha = payload.ir_sha256 ?? null;
        hotReload(payload.changed_meshes ?? [], Boolean(payload.reset_view))
          .then(() => {
            if (activeFile && !dirty && !saving) {
              return openYamlFile(activeFile);
            }
            return undefined;
          })
          .catch((err) => {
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
        setEditState("Error", "err");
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
