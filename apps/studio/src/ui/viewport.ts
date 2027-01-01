import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";
import {
  buildSceneFromIR,
  evaluateSceneAtFrame,
  type BuiltScene,
  type CompiledMeshBuffers,
} from "@engine-three/scene";
import type { SceneIR } from "@engine-three/types";
import {
  buildSceneMetadataSnapshot,
  type CameraViewPreset,
  type SceneMetadataSnapshot,
} from "../catalog/metadata";
import {
  GeometryWorkerClient,
  StaleGeometryRequestError,
  sceneRequiresGeometryWorker,
  type NodeGeometryTelemetry,
} from "../worker/geometry-client";

export type { CameraViewPreset, SceneMetadataSnapshot };

function emshFilename(recipeHash: string): string {
  return `${recipeHash.replace(/[:/\\]/g, "_")}.emsh`;
}

function applyToneMapping(renderer: THREE.WebGLRenderer, ir: SceneIR): void {
  const cm = ir.output?.color_management;
  if (!cm || cm.view_transform === "AgX") {
    renderer.toneMapping = THREE.AgXToneMapping;
  } else if (cm.view_transform === "Filmic") {
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
  } else {
    renderer.toneMapping = THREE.NoToneMapping;
  }
  renderer.toneMappingExposure =
    cm && typeof cm.exposure === "number" ? Math.pow(2, cm.exposure) : 1.0;
}

function disposeBuiltScene(built: BuiltScene | null): void {
  if (!built) return;
  built.scene.traverse((obj) => {
    const mesh = obj as THREE.Mesh;
    if (mesh.geometry && typeof mesh.geometry.dispose === "function") {
      mesh.geometry.dispose();
    }
    if (mesh.material) {
      const mats = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
      for (const mat of mats) {
        if (mat && "alphaMap" in mat) {
          const alphaMap = (mat as THREE.MeshStandardMaterial).alphaMap;
          if (alphaMap && typeof alphaMap.dispose === "function") {
            alphaMap.dispose();
          }
        }
        if (mat && typeof mat.dispose === "function") {
          mat.dispose();
        }
      }
    }
  });
}

export class StudioViewport {
  private readonly container: HTMLElement;
  private readonly wrapperEl: HTMLElement | null;
  private readonly baseUrl: string;
  private readonly statusEl: HTMLElement | null;
  private readonly frameLabelEl: HTMLElement | null;
  private readonly playBtnEl: HTMLButtonElement | null;
  private readonly scrubEl: HTMLInputElement | null;
  private readonly modeBtnEl: HTMLButtonElement | null;
  private readonly fullscreenBtnEl: HTMLButtonElement | null;

  private renderer: THREE.WebGLRenderer | null = null;
  private built: BuiltScene | null = null;
  private ir: SceneIR | null = null;
  private sceneName = "audio_dial";
  private meshesByHash = new Map<string, ArrayBuffer>();
  private gltfByKey = new Map<string, THREE.Object3D>();
  private localAssetUrls = new Map<string, string>();
  private gltfLoader = new GLTFLoader();
  private textureByAssetKey = new Map<string, THREE.Texture>();
  private textureLoader = new THREE.TextureLoader();
  private objectUrls = new Set<string>();
  private geometryClient: GeometryWorkerClient | null = null;
  private nodeTelemetryById = new Map<string, NodeGeometryTelemetry>();
  private mountVersion = 0;
  private orbitCam: THREE.PerspectiveCamera | null = null;
  private controls: OrbitControls | null = null;

  private playing = true;
  private orbitMode = false;
  private activePreset: CameraViewPreset = "reset";
  private currentFrame = 0;
  private accumSec = 0;
  private lastNow = performance.now();
  private rafId: number | null = null;

  constructor(options: {
    container: HTMLElement;
    wrapperEl?: HTMLElement | null;
    baseUrl: string;
    statusEl?: HTMLElement | null;
    frameLabelEl?: HTMLElement | null;
    playBtnEl?: HTMLButtonElement | null;
    scrubEl?: HTMLInputElement | null;
    modeBtnEl?: HTMLButtonElement | null;
    fullscreenBtnEl?: HTMLButtonElement | null;
  }) {
    this.container = options.container;
    this.wrapperEl = options.wrapperEl ?? options.container.parentElement;
    this.baseUrl = options.baseUrl;
    this.statusEl = options.statusEl ?? null;
    this.frameLabelEl = options.frameLabelEl ?? null;
    this.playBtnEl = options.playBtnEl ?? null;
    this.scrubEl = options.scrubEl ?? null;
    this.modeBtnEl = options.modeBtnEl ?? null;
    this.fullscreenBtnEl = options.fullscreenBtnEl ?? null;

    this.initRenderer();
    this.bindControls();
  }

  private initRenderer(): void {
    try {
      const renderer = new THREE.WebGLRenderer({ antialias: true });
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
      renderer.outputColorSpace = THREE.SRGBColorSpace;
      renderer.shadowMap.enabled = true;
      renderer.transmissionResolutionScale = 1.0;
      this.container.appendChild(renderer.domElement);
      this.renderer = renderer;

      if (typeof ResizeObserver !== "undefined") {
        const ro = new ResizeObserver(() => this.resize());
        ro.observe(this.container);
      }
      window.addEventListener("resize", () => this.resize());
    } catch (error) {
      console.warn("WebGL viewport unavailable; running in metadata-only mode:", error);
      if (this.statusEl) {
        this.statusEl.textContent = "Viewport: WebGL unavailable (scene IR loaded)";
      }
    }
  }

  private bindControls(): void {
    this.playBtnEl?.addEventListener("click", () => {
      this.playing = !this.playing;
      this.syncHud();
    });

    this.scrubEl?.addEventListener("input", () => {
      if (!this.ir || !this.built) return;
      this.playing = false;
      this.applyFrame(Number(this.scrubEl!.value));
    });

    this.modeBtnEl?.addEventListener("click", () => {
      if (this.orbitMode) {
        this.setCameraView("reset");
      } else {
        this.enterOrbitFromShot();
      }
    });

    this.fullscreenBtnEl?.addEventListener("click", () => {
      void this.toggleFullscreen();
    });

    document.addEventListener("fullscreenchange", () => {
      if (this.wrapperEl && document.fullscreenElement === this.wrapperEl) {
        this.wrapperEl.classList.remove("is-fullscreen");
      }
      this.syncFullscreenState();
      this.scheduleResize();
    });

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && this.wrapperEl?.classList.contains("is-fullscreen")) {
        event.preventDefault();
        void this.exitFullscreen();
        return;
      }
      if (
        (event.key === "f" || event.key === "F") &&
        !event.ctrlKey &&
        !event.metaKey &&
        !event.altKey &&
        !event.shiftKey
      ) {
        const active = (event.target as HTMLElement | null) ?? (document.activeElement as HTMLElement | null);
        if (
          active &&
          (active.closest("textarea, input, select, [contenteditable]") ||
            active.isContentEditable)
        ) {
          return;
        }
        event.preventDefault();
        void this.toggleFullscreen();
      }
    });
  }

  private scheduleResize(): void {
    requestAnimationFrame(() => this.resize());
  }

  isFullscreen(): boolean {
    if (!this.wrapperEl) return false;
    return (
      document.fullscreenElement === this.wrapperEl ||
      this.wrapperEl.classList.contains("is-fullscreen")
    );
  }

  private syncFullscreenState(): void {
    if (!this.fullscreenBtnEl) return;
    const active = this.isFullscreen();
    this.fullscreenBtnEl.setAttribute("aria-pressed", active ? "true" : "false");
    this.fullscreenBtnEl.setAttribute("aria-label", active ? "Exit fullscreen" : "Enter fullscreen");
    this.fullscreenBtnEl.title = active ? "Exit fullscreen (F / Esc)" : "Fullscreen (F)";
    const expandIcon = this.fullscreenBtnEl.querySelector<SVGElement>(".hud-fs-expand");
    const compressIcon = this.fullscreenBtnEl.querySelector<SVGElement>(".hud-fs-compress");
    if (expandIcon) expandIcon.toggleAttribute("hidden", active);
    if (compressIcon) compressIcon.toggleAttribute("hidden", !active);
  }

  async exitFullscreen(): Promise<void> {
    if (!this.wrapperEl) return;
    if (document.fullscreenElement === this.wrapperEl && document.exitFullscreen) {
      try {
        await document.exitFullscreen();
      } catch {
        // Fallback below
      }
    }
    this.wrapperEl.classList.remove("is-fullscreen");
    this.syncFullscreenState();
    this.scheduleResize();
  }

  async toggleFullscreen(): Promise<void> {
    if (!this.wrapperEl) return;
    if (this.isFullscreen()) {
      await this.exitFullscreen();
      return;
    }

    if (typeof this.wrapperEl.requestFullscreen === "function") {
      try {
        await this.wrapperEl.requestFullscreen();
        this.syncFullscreenState();
        this.scheduleResize();
        return;
      } catch {
        // Fall through to CSS window-fill fallback when blocked/unsupported
      }
    }

    this.wrapperEl.classList.add("is-fullscreen");
    this.syncFullscreenState();
    this.scheduleResize();
  }

  private revokeObjectUrls(): void {
    for (const url of this.objectUrls) {
      URL.revokeObjectURL(url);
    }
    this.objectUrls.clear();
  }

  registerLocalAsset(name: string, fileOrBlob: Blob): string {
    const cleanName = name.replace(/^local:\/\//, "").replace(/^\/+/, "");
    const uri = `local://${cleanName}`;
    const prevUrl = this.localAssetUrls.get(uri);
    if (prevUrl) {
      URL.revokeObjectURL(prevUrl);
      this.gltfByKey.delete(uri);
    }
    const objUrl = URL.createObjectURL(fileOrBlob);
    this.localAssetUrls.set(uri, objUrl);
    return uri;
  }

  private async loadSceneGltfs(ir: SceneIR): Promise<Map<string, THREE.Object3D>> {
    const gltfs = new Map<string, THREE.Object3D>();
    const assetsById = new Map((ir.assets ?? []).map((a) => [a.id, a]));

    await Promise.all(
      ir.objects.map(async (node) => {
        if (node.geometry.kind !== "asset") return;
        const g = node.geometry;
        if (g.src) {
          let loaded = this.gltfByKey.get(g.src);
          if (!loaded) {
            let fetchUrl: string | undefined;
            if (g.src.startsWith("local://")) {
              fetchUrl = this.localAssetUrls.get(g.src);
              if (!fetchUrl) {
                throw new Error(`Local asset '${g.src}' has not been registered in Studio memory`);
              }
            } else if (g.src.startsWith("preset://")) {
              const rel = g.src.slice("preset://".length).replace(/^\/+/, "");
              const normRel = rel.startsWith("assets/") ? rel : `assets/${rel}`;
              fetchUrl = `${this.baseUrl}preload/${normRel}`;
            }
            if (fetchUrl) {
              const gltf = await this.gltfLoader.loadAsync(fetchUrl);
              loaded = gltf.scene;
              this.gltfByKey.set(g.src, loaded);
            }
          }
          if (loaded) {
            gltfs.set(g.src, loaded);
          }
        } else if (g.asset_id) {
          const entry = assetsById.get(g.asset_id);
          if (!entry || !/\.(glb|gltf)$/i.test(entry.path)) return;
          const cacheKey = `${entry.id}:${entry.sha256}`;
          let loaded = this.gltfByKey.get(cacheKey);
          if (!loaded) {
            const cleanPath = entry.path.replace(/^\/+/, "");
            const gltf = await this.gltfLoader.loadAsync(`${this.baseUrl}preload/${cleanPath}`);
            loaded = gltf.scene;
            this.gltfByKey.set(cacheKey, loaded);
          }
          gltfs.set(g.asset_id, loaded);
        }
      }),
    );
    return gltfs;
  }

  private async loadSceneTextures(ir: SceneIR): Promise<Map<string, THREE.Texture>> {
    const textures = new Map<string, THREE.Texture>();
    if (!ir.assets || ir.assets.length === 0) {
      return textures;
    }
    await Promise.all(
      ir.assets.map(async (asset) => {
        if (!/\.(png|jpe?g)$/i.test(asset.path)) return;
        const key = `${asset.id}:${asset.sha256}`;
        let tex = this.textureByAssetKey.get(key);
        if (!tex) {
          const cleanPath = asset.path.replace(/^\/+/, "");
          const res = await fetch(`${this.baseUrl}preload/${cleanPath}`, { cache: "no-store" });
          if (!res.ok) return;
          const blobUrl = URL.createObjectURL(await res.blob());
          this.objectUrls.add(blobUrl);
          tex = await this.textureLoader.loadAsync(blobUrl);
          tex.colorSpace = THREE.SRGBColorSpace;
          this.textureByAssetKey.set(key, tex);
        }
        textures.set(asset.id, tex);
      }),
    );
    return textures;
  }

  private async mountBuiltScene(
    sceneName: string,
    nextIr: SceneIR,
    meshMap: Map<string, ArrayBuffer>,
    labelPrefix: string,
    meshCount: number,
  ): Promise<void> {
    const version = ++this.mountVersion;
    this.revokeObjectUrls();

    let precompiledByNodeId = new Map<string, CompiledMeshBuffers>();
    const nextTelemetry = new Map<string, NodeGeometryTelemetry>();

    if (sceneRequiresGeometryWorker(nextIr)) {
      if (!this.geometryClient) {
        this.geometryClient = new GeometryWorkerClient();
      }
      try {
        const workerOut = await this.geometryClient.compileSceneSolids(nextIr);
        if (version !== this.mountVersion) {
          return;
        }
        precompiledByNodeId = workerOut.meshesByNodeId;
        for (const [nid, telem] of workerOut.telemetryByNodeId.entries()) {
          nextTelemetry.set(nid, telem);
        }
      } catch (err) {
        if (err instanceof StaleGeometryRequestError || version !== this.mountVersion) {
          return;
        }
        throw err;
      }
    }

    for (const node of nextIr.objects) {
      if (node.geometry.kind === "mesh" && !nextTelemetry.has(node.id)) {
        const verts = node.geometry.vertices;
        const faces = node.geometry.faces;
        if (verts.length > 0 && faces.length > 0) {
          let minX = Infinity, minY = Infinity, minZ = Infinity;
          let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
          for (const [x, y, z] of verts) {
            if (x < minX) minX = x;
            if (y < minY) minY = y;
            if (z < minZ) minZ = z;
            if (x > maxX) maxX = x;
            if (y > maxY) maxY = y;
            if (z > maxZ) maxZ = z;
          }
          nextTelemetry.set(node.id, {
            nodeId: node.id,
            triCount: faces.length,
            bboxZUp: [
              [minX, minY, minZ],
              [maxX, maxY, maxZ],
            ],
            volumeM3: 0,
            surfaceAreaM2: 0,
            isWatertight: false,
          });
        }
      }
    }

    const [textures, gltfs] = await Promise.all([
      this.loadSceneTextures(nextIr),
      this.loadSceneGltfs(nextIr),
    ]);
    if (version !== this.mountVersion) {
      return;
    }

    const nextBuilt = buildSceneFromIR(nextIr, meshMap, gltfs, textures, precompiledByNodeId);
    disposeBuiltScene(this.built);

    this.sceneName = sceneName;
    this.ir = nextIr;
    this.built = nextBuilt;
    this.nodeTelemetryById = nextTelemetry;
    this.currentFrame = nextIr.video.frame_start;
    this.playing = nextIr.tracks.length > 0 || (nextIr.cuts?.length ?? 0) > 1;
    this.orbitMode = false;
    this.activePreset = "reset";
    this.accumSec = 0;

    if (this.renderer && this.built) {
      applyToneMapping(this.renderer, nextIr);
      this.orbitCam = this.built.activeCamera.clone();
      this.controls?.dispose();
      this.controls = new OrbitControls(this.orbitCam, this.renderer.domElement);
      this.controls.enableDamping = true;
      this.controls.maxPolarAngle = Math.PI / 2 - 0.03;
      this.controls.enabled = false;
      this.controls.target.copy(this.computeSceneCenter());
      this.controls.update();
    }

    this.resize();
    this.applyFrame(nextIr.video.frame_start);

    const totalMeshes = meshCount + precompiledByNodeId.size;
    if (this.statusEl) {
      const meshLabel = totalMeshes === 1 ? "mesh" : "meshes";
      this.statusEl.textContent = `${sceneName} · ${nextIr.objects.length} nodes · ${totalMeshes} ${meshLabel}`;
      this.statusEl.title = `${labelPrefix}: ${sceneName} (${nextIr.objects.length} nodes, ${totalMeshes} ${meshLabel})`;
    }
    this.startLoop();
  }

  async loadPreload(sceneName: string, irUrl: string, meshBaseUrl: string): Promise<void> {
    const res = await fetch(irUrl, { cache: "no-store" });
    if (!res.ok) {
      throw new Error(`Failed to fetch preload IR (${res.status})`);
    }
    const nextIr = (await res.json()) as SceneIR;

    const hashes = new Set<string>();
    for (const node of nextIr.objects) {
      if (node.geometry.kind === "mesh_recipe" && node.geometry.recipe_hash) {
        hashes.add(node.geometry.recipe_hash);
      }
    }

    await Promise.all(
      Array.from(hashes).map(async (hash) => {
        if (!this.meshesByHash.has(hash)) {
          const fname = emshFilename(hash);
          const meshRes = await fetch(`${meshBaseUrl}${fname}`, { cache: "no-store" });
          if (!meshRes.ok) {
            throw new Error(`Failed to fetch preload mesh ${fname} (${meshRes.status})`);
          }
          this.meshesByHash.set(hash, await meshRes.arrayBuffer());
        }
      }),
    );

    await this.mountBuiltScene(sceneName, nextIr, this.meshesByHash, "Preloaded", hashes.size);
  }

  async loadCompiledScene(
    sceneName: string,
    nextIr: SceneIR,
    meshes: Record<string, ArrayBuffer>,
  ): Promise<void> {
    const meshMap = new Map<string, ArrayBuffer>();
    let count = 0;
    for (const [recipeHash, buf] of Object.entries(meshes)) {
      meshMap.set(recipeHash, buf);
      this.meshesByHash.set(recipeHash, buf);
      count += 1;
    }
    await this.mountBuiltScene(sceneName, nextIr, meshMap, "Live", count);
  }

  private computeSubjectBox(): THREE.Box3 {
    const box = new THREE.Box3();
    if (!this.built) return box;

    this.built.worldRoot.updateMatrixWorld(true);
    const cameraIds = new Set<string>(this.built.camerasById.keys());
    const skyBackdropNames = new Set<string>(["engine_floor", "floor", "ground", "backdrop"]);
    const fallbackBox = new THREE.Box3();

    this.built.worldRoot.traverse((node) => {
      const mesh = node as THREE.Mesh;
      if (!mesh.isMesh) return;
      if (node.name === "engine_floor") return;
      if (cameraIds.has(node.name)) return;
      fallbackBox.expandByObject(mesh, true);
      if (!skyBackdropNames.has(node.name.toLowerCase())) {
        box.expandByObject(mesh, true);
      }
    });

    return box.isEmpty() ? fallbackBox : box;
  }

  private computeSceneCenter(): THREE.Vector3 {
    const box = this.computeSubjectBox();
    if (box.isEmpty()) return new THREE.Vector3(0, 0, 0);
    const center = new THREE.Vector3();
    box.getCenter(center);
    return center;
  }

  private computeSceneRadius(center: THREE.Vector3): number {
    const box = this.computeSubjectBox();
    if (box.isEmpty()) return 0.5;
    const sphere = new THREE.Sphere();
    box.getBoundingSphere(sphere);
    const r = sphere.radius || center.distanceTo(box.max);
    return Math.max(0.05, r);
  }

  private enterOrbitFromShot(): void {
    if (!this.built || !this.orbitCam || !this.controls) return;
    const src = this.built.activeCamera;
    src.getWorldPosition(this.orbitCam.position);
    src.getWorldQuaternion(this.orbitCam.quaternion);
    this.orbitCam.up.set(0, 1, 0);
    this.orbitCam.fov = src.fov;
    this.orbitCam.near = src.near;
    this.orbitCam.far = src.far;
    this.orbitCam.aspect = src.aspect;
    this.orbitCam.updateProjectionMatrix();
    this.controls.target.copy(this.computeSceneCenter());
    this.orbitMode = true;
    this.controls.enabled = true;
    this.controls.update();
    this.syncHud();
  }

  setCameraView(preset: CameraViewPreset): { ok: boolean; view: CameraViewPreset; camera_mode: "shot" | "orbit" } {
    this.activePreset = preset;
    if (preset === "reset") {
      this.orbitMode = false;
      if (this.controls) {
        this.controls.enabled = false;
      }
      this.syncHud();
      return { ok: true, view: preset, camera_mode: "shot" };
    }

    if (this.built && this.orbitCam && this.controls) {
      const center = this.computeSceneCenter();
      const radius = this.computeSceneRadius(center);
      const src = this.built.activeCamera;
      this.orbitCam.fov = src.fov;
      this.orbitCam.aspect = src.aspect;
      this.orbitCam.near = Math.min(src.near, Math.max(0.005, radius * 0.02));
      this.orbitCam.far = Math.max(src.far, radius * 120, 100);

      const halfV = THREE.MathUtils.degToRad(this.orbitCam.fov) * 0.5;
      const tanV = Math.max(0.15, Math.tan(halfV));
      const tanMin = Math.min(tanV, tanV * Math.max(0.35, this.orbitCam.aspect || 1));
      const baseDist = Math.max(radius * 1.6, (radius / tanMin) * 1.2);

      let dir = new THREE.Vector3(0.75, 0.55, 0.85).normalize();
      let distScale = 1.0;

      if (preset === "front") {
        dir = new THREE.Vector3(0, 0.22, 1).normalize();
      } else if (preset === "back") {
        dir = new THREE.Vector3(0, 0.22, -1).normalize();
      } else if (preset === "left") {
        dir = new THREE.Vector3(-1, 0.22, 0).normalize();
      } else if (preset === "right") {
        dir = new THREE.Vector3(1, 0.22, 0).normalize();
      } else if (preset === "top") {
        dir = new THREE.Vector3(0.001, 1, 0.08).normalize();
      } else if (preset === "three_quarter") {
        dir = new THREE.Vector3(0.75, 0.55, 0.85).normalize();
      } else if (preset === "close") {
        distScale = 0.72;
      } else if (preset === "medium") {
        distScale = 1.0;
      } else if (preset === "wide") {
        distScale = 1.55;
      }

      this.orbitCam.up.set(0, 1, 0);
      this.orbitCam.position.copy(center).addScaledVector(dir, baseDist * distScale);
      this.controls.target.copy(center);
      this.orbitCam.lookAt(center);
      this.orbitCam.updateProjectionMatrix();
      this.orbitMode = true;
      this.controls.enabled = true;
      this.controls.update();
    }

    this.syncHud();
    return {
      ok: true,
      view: preset,
      camera_mode: this.orbitMode ? "orbit" : "shot",
    };
  }

  getMetadata(): SceneMetadataSnapshot | null {
    if (!this.ir) return null;

    let bounds: SceneMetadataSnapshot["bounds_m"] = null;
    if (this.built) {
      const box = this.computeSubjectBox();
      if (!box.isEmpty()) {
        const size = new THREE.Vector3();
        box.getSize(size);
        bounds = {
          min: [Number(box.min.x.toFixed(4)), Number(box.min.y.toFixed(4)), Number(box.min.z.toFixed(4))],
          max: [Number(box.max.x.toFixed(4)), Number(box.max.y.toFixed(4)), Number(box.max.z.toFixed(4))],
          size: [Number(size.x.toFixed(4)), Number(size.y.toFixed(4)), Number(size.z.toFixed(4))],
        };
      }
    }

    const telemetryRecord: Record<string, NodeGeometryTelemetry> = {};
    for (const [k, v] of this.nodeTelemetryById.entries()) {
      telemetryRecord[k] = v;
    }

    return buildSceneMetadataSnapshot(this.sceneName, this.ir, {
      activeCamera: this.built ? this.built.activeCameraId : "camera",
      cameraMode: this.orbitMode ? "orbit" : "shot",
      activeViewPreset: this.activePreset,
      cameras: this.built ? Array.from(this.built.camerasById.keys()) : undefined,
      boundsM: bounds,
      geometryTelemetry: telemetryRecord,
    });
  }

  getNodeTelemetry(): Map<string, NodeGeometryTelemetry> {
    return this.nodeTelemetryById;
  }

  dispose(): void {
    if (this.rafId !== null) {
      cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }
    this.geometryClient?.dispose();
    this.geometryClient = null;
    for (const objUrl of this.localAssetUrls.values()) {
      URL.revokeObjectURL(objUrl);
    }
    this.localAssetUrls.clear();
    this.revokeObjectUrls();
    disposeBuiltScene(this.built);
    this.built = null;
    this.controls?.dispose();
    this.renderer?.dispose();
    this.renderer = null;
  }

  getCanvas(): HTMLCanvasElement | null {
    return this.renderer?.domElement ?? null;
  }

  hasCompiledScene(): boolean {
    return Boolean(this.ir && this.built);
  }

  getTimelineState(): {
    hasCompiledScene: boolean;
    sceneName: string;
    durationSec: number;
    fps: number;
    frameStart: number;
    frameEnd: number;
    currentFrame: number;
    playing: boolean;
  } {
    const fps = Math.max(1, this.ir?.video.fps ?? 24);
    const frameStart = this.ir?.video.frame_start ?? 0;
    const frameEnd = this.ir?.video.frame_end ?? 0;
    const durationSec = frameEnd > frameStart ? (frameEnd - frameStart) / fps : 4;
    return {
      hasCompiledScene: Boolean(this.ir && this.built),
      sceneName: this.sceneName,
      durationSec,
      fps,
      frameStart,
      frameEnd,
      currentFrame: this.currentFrame,
      playing: this.playing,
    };
  }

  startPreviewPlaybackFromZero(): { prevFrame: number; prevPlaying: boolean } {
    const prevFrame = this.currentFrame;
    const prevPlaying = this.playing;
    if (this.ir && this.built) {
      const fStart = this.ir.video.frame_start;
      this.playing = true;
      this.accumSec = 0;
      this.applyFrame(fStart);
      this.startLoop();
      const cam = this.getRenderCamera();
      if (this.renderer && cam) {
        this.renderer.render(this.built.scene, cam);
      }
    }
    return { prevFrame, prevPlaying };
  }

  restorePlaybackState(prevFrame: number, prevPlaying: boolean): void {
    this.playing = prevPlaying;
    this.accumSec = 0;
    if (this.ir && this.built) {
      this.applyFrame(prevFrame);
      const cam = this.getRenderCamera();
      if (this.renderer && cam) {
        this.renderer.render(this.built.scene, cam);
      }
    }
  }

  private getRenderCamera(): THREE.PerspectiveCamera | null {
    if (!this.built) return null;
    if (this.orbitMode && this.orbitCam) {
      return this.orbitCam;
    }
    return this.built.activeCamera;
  }

  private applyFrame(frame: number): void {
    if (!this.ir || !this.built) return;
    const fStart = this.ir.video.frame_start;
    const fEnd = this.ir.video.frame_end;
    this.currentFrame = Math.max(fStart, Math.min(fEnd, Math.round(frame)));
    evaluateSceneAtFrame(this.built, this.ir, this.currentFrame);

    const cam = this.getRenderCamera();
    if (cam) {
      const w = Math.max(1, this.container.clientWidth || 640);
      const h = Math.max(1, this.container.clientHeight || 400);
      const aspect = w / h;
      if (Math.abs(cam.aspect - aspect) > 1e-4) {
        cam.aspect = aspect;
        cam.updateProjectionMatrix();
      }
    }
    this.syncHud();
  }

  private syncHud(): void {
    if (!this.ir) return;
    const fStart = this.ir.video.frame_start;
    const fEnd = this.ir.video.frame_end;
    const fps = Math.max(1, this.ir.video.fps);

    if (this.scrubEl) {
      this.scrubEl.min = String(fStart);
      this.scrubEl.max = String(fEnd);
      this.scrubEl.step = "1";
      this.scrubEl.value = String(this.currentFrame);
    }
    if (this.frameLabelEl) {
      const curSec = ((this.currentFrame - fStart) / fps).toFixed(1);
      const totSec = ((fEnd - fStart) / fps).toFixed(1);
      this.frameLabelEl.textContent = `${curSec} / ${totSec}s`;
    }
    if (this.playBtnEl) {
      this.playBtnEl.textContent = this.playing ? "Pause" : "Play";
    }
    if (this.modeBtnEl) {
      this.modeBtnEl.textContent = this.orbitMode ? "Orbit Inspect" : "Shot Camera";
    }
  }

  private resize(): void {
    if (!this.renderer) return;
    const w = Math.max(1, this.container.clientWidth || 640);
    const h = Math.max(1, this.container.clientHeight || 400);
    const aspect = w / h;
    if (this.built) {
      for (const cam of this.built.camerasById.values()) {
        cam.aspect = aspect;
        cam.updateProjectionMatrix();
      }
    }
    if (this.orbitCam) {
      this.orbitCam.aspect = aspect;
      this.orbitCam.updateProjectionMatrix();
    }
    this.renderer.setSize(w, h, false);
  }

  private startLoop(): void {
    if (this.rafId !== null) return;
    this.lastNow = performance.now();
    const tick = (now: number) => {
      this.rafId = requestAnimationFrame(tick);
      const dt = Math.min(0.1, Math.max(0, (now - this.lastNow) / 1000));
      this.lastNow = now;

      if (this.ir && this.built) {
        if (this.playing && this.ir.video.frame_end > this.ir.video.frame_start) {
          const fps = Math.max(1, this.ir.video.fps);
          this.accumSec += dt;
          const stepFrames = Math.floor(this.accumSec * fps);
          if (stepFrames > 0) {
            this.accumSec -= stepFrames / fps;
            let next = this.currentFrame + stepFrames;
            if (next > this.ir.video.frame_end) {
              next = this.ir.video.frame_start;
            }
            this.applyFrame(next);
          }
        }
        if (this.orbitMode && this.controls) {
          this.controls.update();
        }
        const cam = this.getRenderCamera();
        if (this.renderer && cam) {
          this.renderer.render(this.built.scene, cam);
        }
      }
    };
    this.rafId = requestAnimationFrame(tick);
  }

  getBaseUrl(): string {
    return this.baseUrl;
  }
}
