import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { pathToFileURL } from "node:url";

import {
  isBundledModelPath,
  MAX_ACTIONS,
  MAX_CUSTOM_MODEL_FILES,
  MAX_NESTING_DEPTH,
  MAX_OBJECTS,
  MAX_PARTS_PER_OBJECT,
  MAX_YAML_BYTES,
  MAX_YAML_LINES,
  validateModelOverridePath,
  validateSceneFilename,
  validateScenePayloadLimits,
  validateYamlLimits,
} from "../src/worker/limits";
import {
  mergeMountedExamples,
  parseOutputStemFromYaml,
  parseSceneImports,
  resolveSceneDisplayLabel,
} from "../src/catalog/models";
import * as THREE from "three";
import { buildSceneFromIR } from "../../../packages/engine_three/src/scene";
import {
  appendImportToSceneYaml,
  buildNewModelTemplate,
  buildNewSceneTemplate,
  removeImportFromSceneYaml,
} from "../src/catalog/templates";
import {
  ConfirmationManager,
  isTimeoutOrAbortError,
  PausableRunTimer,
  RUN_ACTIVE_BUDGET_MS,
  RUN_OUT_OF_TIME_MESSAGE,
  type TimerClock,
} from "../src/actions/confirm-queue";
import {
  AgentStepStatusTracker,
  formatLiveStatusText,
  normalizeRunTimeoutMessage,
} from "../src/actions/run-status";
import { LlmStatusController } from "../src/actions/llm-status";
import { createExamplesMenuController } from "../src/ui/examples-menu";
import {
  bindStudioActions,
  buildApplyBundleFallbackSummary,
  createStudioActions,
  createTurnCheckLimiter,
  MAX_CHECKS_PER_TURN,
} from "../src/actions/site-actions";
import {
  AssistantExtensionStore,
  attachLlmMetaToTrace,
  DEFAULT_BYOK_MAX_TOKENS,
  DEFAULT_BYOK_REASONING_EFFORT,
  installLlmFetchMiddleware,
  LLM_CALL_TIMEOUT_MESSAGE,
  LLM_CALL_TIMEOUT_MS,
  LlmParamCapabilityCache,
  parseJsonChatCompletion,
  parseSseChatCompletion,
  prepareByokChatPayload,
} from "../src/transport/llm-fetch";
import { buildSceneZipBytes } from "../src/export/bundle";
import { buildZipBytes, crc32, sanitizeZipEntryPath } from "../src/export/zip";
import {
  StudioTransport,
  type CallerStorageLike,
  type WorkerLike,
} from "../src/transport/studio-transport";
import { registerActions as registerBridgeActions } from "../src/bridge/bridge-actions";
import { mergeSpatialMetadata, type SceneMetadataSnapshot } from "../src/catalog/metadata";
import type { SpatialSummary, WorkerRequest, WorkerResponse } from "../src/worker/protocol";
import { ActivityTracker } from "../src/activity-tracker";
import { evalSdf } from "../src/worker/sdf-eval";
import {
  COMPOSER_MAX_HEIGHT_PX,
  COMPOSER_MIN_HEIGHT_PX,
  computeComposerBoxMetrics,
  installStudioComposerAndIcons,
  resetComposerTextareaSize,
  shouldComposerSubmit,
  syncComposerTextareaSize,
} from "../src/ui/composer";
import { STUDIO_ICONS } from "../src/ui/icons";
import { ExportModalController } from "../src/ui/export-modal";
import {
  buildBlenderRenderGuide,
  buildPreviewVideoFilename,
  checkVideoCaptureSupport,
  DEFAULT_PREVIEW_DURATION_SEC,
  formatPreviewCodecLabel,
  PREVIEW_MIME_CANDIDATES,
  PreviewRecordingCancelledError,
  resolvePreviewDurationSec,
  selectPreviewVideoMime,
  startCanvasPreviewCapture,
  type CapturableCanvasLike,
  type MediaRecorderConstructorLike,
  type MediaRecorderLike,
} from "../src/export/preview-video";
import { sceneRequiresGeometryWorker } from "../src/worker/geometry-client";
import {
  applyYamlTabIndentation,
  highlightYaml,
  highlightYamlLine,
  highlightYamlLines,
} from "../src/yaml-highlight";

class FakeWorker implements WorkerLike {
  onmessage: ((event: MessageEvent<WorkerResponse>) => void) | null = null;
  onerror: ((event: ErrorEvent | Event) => void) | null = null;
  posted: WorkerRequest[] = [];
  terminated = false;

  postMessage(message: WorkerRequest): void {
    this.posted.push(message);
  }

  terminate(): void {
    this.terminated = true;
  }

  emit(data: WorkerResponse): void {
    this.onmessage?.({ data } as MessageEvent<WorkerResponse>);
  }
}

test("limits: accepts valid small YAML", () => {
  const res = validateYamlLimits(
    "video: {length: 2s, fps: 24, size: 640x480, quality: low}\nobjects:\n  box:\n    parts:\n      p: {shape: box, size: 1}\noutput: out.mp4\n",
  );
  assert.equal(res.ok, true);
  assert.equal(res.objectCount, 1);
});

test("limits: rejects payload exceeding 64 KB", () => {
  const big = `objects:\n  a:\n    note: "${"x".repeat(MAX_YAML_BYTES + 100)}"\n`;
  const res = validateYamlLimits(big);
  assert.equal(res.ok, false);
  assert.equal(res.reason, "E_LIMIT_EXCEEDED");
  assert.match(res.detail ?? "", /byte limit/i);
});

test("limits: rejects payload exceeding 1,500 lines", () => {
  const lines = Array.from({ length: MAX_YAML_LINES + 1 }, (_, i) => `# line ${i}`).join("\n");
  const res = validateYamlLimits(lines);
  assert.equal(res.ok, false);
  assert.equal(res.reason, "E_LIMIT_EXCEEDED");
  assert.match(res.detail ?? "", /line limit/i);
});

test("limits: rejects deeply nested YAML beyond 32 levels", () => {
  const deep = `${"{".repeat(MAX_NESTING_DEPTH + 2)}${"}".repeat(MAX_NESTING_DEPTH + 2)}`;
  const res = validateYamlLimits(deep);
  assert.equal(res.ok, false);
  assert.equal(res.reason, "E_LIMIT_EXCEEDED");
  assert.match(res.detail ?? "", /nesting depth/i);
});

test("limits: rejects object, part, and action counts exceeding caps", () => {
  const tooManyObjects = [
    "objects:",
    ...Array.from({ length: MAX_OBJECTS + 1 }, (_, i) => `  o${i}: {}`),
  ].join("\n");
  assert.equal(validateYamlLimits(tooManyObjects).reason, "E_LIMIT_EXCEEDED");

  const tooManyParts = [
    "objects:",
    "  hero:",
    "    parts:",
    ...Array.from({ length: MAX_PARTS_PER_OBJECT + 1 }, (_, i) => `      p${i}: {}`),
  ].join("\n");
  assert.equal(validateYamlLimits(tooManyParts).reason, "E_LIMIT_EXCEEDED");

  const tooManyActions = [
    "actions:",
    ...Array.from({ length: MAX_ACTIONS + 1 }, (_, i) => `  a${i}: {}`),
  ].join("\n");
  assert.equal(validateYamlLimits(tooManyActions).reason, "E_LIMIT_EXCEEDED");
});

test("transport: gates calls with E_NOT_READY during BOOTING and succeeds after READY", async () => {
  const workers: FakeWorker[] = [];
  const transport = new StudioTransport({
    baseUrl: "http://127.0.0.1:8080/redolt/",
    workerFactory: () => {
      const w = new FakeWorker();
      workers.push(w);
      return w;
    },
  });

  const startPromise = transport.start();
  assert.equal(transport.getState(), "BOOTING");
  assert.equal(workers.length, 1);

  const gated = await transport.check("video: {}", { caller: "local" });
  assert.equal(gated.ok, false);
  assert.equal(gated.reason, "E_NOT_READY");
  assert.equal(gated.retry_after_ms, 2000);
  // Only INIT was sent to the worker; gated check never reached worker
  assert.equal(workers[0].posted.length, 1);

  const initMsg = workers[0].posted[0];
  assert.equal(initMsg.type, "INIT");
  workers[0].emit({ id: initMsg.id, type: "READY", ok: true, pyodideVersion: "0.29.5", models: [] });
  await startPromise;
  assert.equal(transport.getState(), "READY");

  const checkPromise = transport.check("video: {}", { caller: "local" });
  const checkMsg = workers[0].posted[1];
  assert.equal(checkMsg.type, "CHECK");
  workers[0].emit({ id: checkMsg.id, type: "CHECK_RESULT", ok: true, valid: true, diagnostics: [] });
  const res = await checkPromise;
  assert.equal(res.ok, true);
  assert.equal(res.valid, true);
  transport.dispose();
});

test("transport: terminates hung worker on timeout, restarts, and applies exponential backoff", async () => {
  let clock = 1000;
  const workers: FakeWorker[] = [];
  const transport = new StudioTransport({
    baseUrl: "http://127.0.0.1:8080/redolt/",
    checkTimeoutMs: 25,
    compileTimeoutMs: 40,
    backoffBaseMs: 15_000,
    backoffMaxMs: 60_000,
    now: () => clock,
    workerFactory: () => {
      const w = new FakeWorker();
      workers.push(w);
      return w;
    },
  });

  const boot1 = transport.start();
  workers[0].emit({ id: workers[0].posted[0].id, type: "READY", ok: true });
  await boot1;

  // Trigger timeout #1 from external caller -> terminates worker[0], restarts worker[1], sets 15s cooldown
  const res1 = await transport.check("video: {}", { caller: "https://peer.example" });
  assert.equal(res1.ok, false);
  assert.equal(res1.reason, "E_COMPILE_TIMEOUT");
  assert.equal(workers[0].terminated, true);
  assert.equal(transport.getState(), "RESTARTING");
  assert.equal(workers.length, 2);

  // Immediately calling again from same peer hits 15s exponential backoff cooldown
  const cooled = await transport.check("video: {}", { caller: "https://peer.example" });
  assert.equal(cooled.ok, false);
  assert.equal(cooled.reason, "E_RATE_LIMITED");
  assert.equal(cooled.retry_after_ms, 15_000);

  // Ready worker[1] and advance clock past 15s cooldown -> timeout #2 triggers 30s cooldown
  workers[1].emit({ id: workers[1].posted[0].id, type: "READY", ok: true });
  assert.equal(transport.getState(), "READY");
  clock += 15_001;

  const res2 = await transport.check("video: {}", { caller: "https://peer.example" });
  assert.equal(res2.reason, "E_COMPILE_TIMEOUT");
  assert.equal(workers[1].terminated, true);

  const cooled2 = await transport.check("video: {}", { caller: "https://peer.example" });
  assert.equal(cooled2.reason, "E_RATE_LIMITED");
  assert.equal(cooled2.retry_after_ms, 30_000);

  // Ready worker[2] and advance clock past 30s -> timeout #3 triggers 60s cooldown
  workers[2].emit({ id: workers[2].posted[0].id, type: "READY", ok: true });
  clock += 30_001;
  const res3 = await transport.check("video: {}", { caller: "https://peer.example" });
  assert.equal(res3.reason, "E_COMPILE_TIMEOUT");

  const cooled3 = await transport.check("video: {}", { caller: "https://peer.example" });
  assert.equal(cooled3.reason, "E_RATE_LIMITED");
  assert.equal(cooled3.retry_after_ms, 60_000);

  transport.dispose();
});

test("transport: enforces 6 checks/minute rate limit per external caller", async () => {
  let clock = 10_000;
  const workers: FakeWorker[] = [];
  const transport = new StudioTransport({
    baseUrl: "http://127.0.0.1:8080/redolt/",
    externalMaxChecksPerMinute: 6,
    rateWindowMs: 60_000,
    now: () => clock,
    workerFactory: () => {
      const w = new FakeWorker();
      workers.push(w);
      return w;
    },
  });

  const boot = transport.start();
  workers[0].emit({ id: workers[0].posted[0].id, type: "READY", ok: true });
  await boot;

  for (let i = 0; i < 6; i += 1) {
    const p = transport.check("video: {}", { caller: "https://caller.example" });
    const lastMsg = workers[0].posted[workers[0].posted.length - 1];
    workers[0].emit({ id: lastMsg.id, type: "CHECK_RESULT", ok: true, valid: true, diagnostics: [] });
    const r = await p;
    assert.equal(r.ok, true);
  }

  // 7th check within 60s is rate-limited
  const blocked = await transport.check("video: {}", { caller: "https://caller.example" });
  assert.equal(blocked.ok, false);
  assert.equal(blocked.reason, "E_RATE_LIMITED");
  assert.ok((blocked.retry_after_ms ?? 0) > 0);

  // Local caller is not blocked by external caller's rate limit
  const localP = transport.check("video: {}", { caller: "local" });
  const localMsg = workers[0].posted[workers[0].posted.length - 1];
  workers[0].emit({ id: localMsg.id, type: "CHECK_RESULT", ok: true, valid: true, diagnostics: [] });
  assert.equal((await localP).ok, true);

  // Advancing 60s resets sliding window for external caller
  clock += 60_001;
  const afterWindowP = transport.check("video: {}", { caller: "https://caller.example" });
  const afterMsg = workers[0].posted[workers[0].posted.length - 1];
  workers[0].emit({ id: afterMsg.id, type: "CHECK_RESULT", ok: true, valid: true, diagnostics: [] });
  assert.equal((await afterWindowP).ok, true);

  transport.dispose();
});

test("cross-origin bridge: persists 6 checks/minute rate limit and 64 KB cap across iframe sessions", async () => {
  const backing = new Map<string, string>();
  const sharedStorage: CallerStorageLike = {
    getItem: (k) => backing.get(k) ?? null,
    setItem: (k, v) => {
      backing.set(k, v);
    },
  };
  let clock = 50_000;

  const makeIframeTransport = () => {
    const workers: FakeWorker[] = [];
    const t = new StudioTransport({
      baseUrl: "http://127.0.0.1:8081/redolt/",
      callerStorage: sharedStorage,
      now: () => clock,
      workerFactory: () => {
        const w = new FakeWorker();
        workers.push(w);
        return w;
      },
    });
    const boot = t.start();
    workers[0].emit({ id: workers[0].posted[0].id, type: "READY", ok: true });
    return { t, workers, boot };
  };

  // Simulate 6 sequential hidden-iframe check_scene calls from http://localhost:8082
  for (let i = 0; i < 6; i += 1) {
    const { t, workers, boot } = makeIframeTransport();
    await boot;
    const p = t.check("video: {}", { caller: "http://localhost:8082" });
    const msg = workers[0].posted[workers[0].posted.length - 1];
    workers[0].emit({ id: msg.id, type: "CHECK_RESULT", ok: true, valid: true, diagnostics: [] });
    const res = await p;
    assert.equal(res.ok, true);
    t.dispose();
  }

  // 7th iframe session from the same origin is immediately rate-limited
  const seventh = makeIframeTransport();
  await seventh.boot;
  const blocked = await seventh.t.check("video: {}", { caller: "http://localhost:8082" });
  assert.equal(blocked.ok, false);
  assert.equal(blocked.reason, "E_RATE_LIMITED");
  assert.ok((blocked.retry_after_ms ?? 0) > 0);
  // Rate limit stops the call before it ever reaches the Pyodide worker
  assert.equal(seventh.workers[0].posted.length, 1);

  // Oversized 64 KB payload from a distinct origin fails E_LIMIT_EXCEEDED without running worker CHECK
  const bigRes = await seventh.t.check(
    `objects:\n  a:\n    note: "${"z".repeat(MAX_YAML_BYTES + 32)}"\n`,
    { caller: "https://other-caller.example" },
  );
  assert.equal(bigRes.ok, false);
  assert.equal(bigRes.reason, "E_LIMIT_EXCEEDED");
  assert.equal(seventh.workers[0].posted.length, 1);
  seventh.t.dispose();
});

test("cross-origin bridge: exposes read actions and only update_scene_yaml write confirmation", () => {
  const registered: Array<{
    name: string;
    effect: string;
    availability: string;
    callerOrigins: string[];
    confirmsInWindow?: boolean;
  }> = [];

  registerBridgeActions({
    register: (def) => registered.push(def),
  });

  assert.deepEqual(
    registered.map((d) => d.name),
    ["check_scene", "get_model_yaml", "list_available_models", "get_scene_metadata", "update_scene_yaml"],
  );
  assert.ok(!registered.some((d) => d.name === "update_model_yaml"));

  for (const def of registered) {
    assert.equal(def.availability, "bridge");
    if (def.effect === "read") {
      assert.deepEqual(def.callerOrigins, ["*"]);
    } else {
      assert.equal(def.effect, "irreversible");
      assert.equal(def.confirmsInWindow, true);
      assert.ok(!def.callerOrigins.includes("*"));
      assert.ok(def.callerOrigins.includes("http://localhost:8082"));
    }
  }
});

test("transport: caches spatialSummary for get_scene_metadata and persists across storage", async () => {
  const backing = new Map<string, string>();
  const storage: CallerStorageLike = {
    getItem: (k) => backing.get(k) ?? null,
    setItem: (k, v) => {
      backing.set(k, v);
    },
  };
  const workers: FakeWorker[] = [];
  const transport = new StudioTransport({
    baseUrl: "http://127.0.0.1:8081/redolt/",
    callerStorage: storage,
    workerFactory: () => {
      const w = new FakeWorker();
      workers.push(w);
      return w;
    },
  });

  const boot = transport.start();
  workers[0].emit({ id: workers[0].posted[0].id, type: "READY", ok: true });
  await boot;

  const sampleSummary: SpatialSummary = {
    objects: [
      {
        id: "console_deck",
        size_m: [0.19, 0.1955, 0.041],
        min_m: [-0.095, -0.0977, 0.012],
        max_m: [0.095, 0.0977, 0.053],
        anchor: "studio_plinth.center",
      },
    ],
    cameras: [
      {
        id: "hero_establish",
        target: "studio_plinth",
        in_frame: "full",
        viewport_width_pct: 69.7,
        viewport_height_pct: 57.0,
        clipped_edges: [],
      },
    ],
  };

  const p = transport.check("video: {}", { caller: "local" });
  const msg = workers[0].posted[1];
  workers[0].emit({
    id: msg.id,
    type: "CHECK_RESULT",
    ok: true,
    valid: true,
    diagnostics: [],
    spatialSummary: sampleSummary,
  });
  const res = await p;
  assert.deepEqual(res.spatialSummary, sampleSummary);
  assert.deepEqual(transport.getLastSpatialSummary(), sampleSummary);

  const baseMeta: SceneMetadataSnapshot = {
    scene_name: "audio_dial",
    video: { fps: 60, width: 1280, height: 720, frame_start: 0, frame_end: 480 },
    active_camera: "hero_establish",
    camera_mode: "shot",
    active_view_preset: "reset",
    object_count: 1,
    objects: [{ id: "console_deck", kind: "group", parent: null, location: [0, 0, 0] }],
    cameras: ["hero_establish"],
    lights: [],
    bounds_m: null,
  };
  const enriched = mergeSpatialMetadata(baseMeta, transport.getLastSpatialSummary());
  assert.deepEqual(enriched.objects, sampleSummary.objects);
  assert.deepEqual(enriched.cameras, sampleSummary.cameras);

  // Fresh transport instance backed by same callerStorage sees cached spatial summary
  const transport2 = new StudioTransport({
    baseUrl: "http://127.0.0.1:8081/redolt/",
    callerStorage: storage,
  });
  assert.deepEqual(transport2.getLastSpatialSummary(), sampleSummary);
  transport.dispose();
  transport2.dispose();
});

test("multifile limits: validates modelOverrides paths and enforces combined caps", () => {
  assert.equal(validateModelOverridePath("models/audio_dial.model.yaml").ok, true);
  assert.equal(validateModelOverridePath("./models/audio_dial.model.yaml").ok, true);

  for (const bad of [
    "../etc/passwd",
    "models/../secret.model.yaml",
    "/etc/passwd",
    "models\\audio_dial.model.yaml",
    "models/audio_dial.yaml",
    "https://evil.example/audio_dial.model.yaml",
    "",
  ]) {
    assert.equal(validateModelOverridePath(bad).ok, false, `Expected '${bad}' to be rejected`);
  }

  // Rejects combined payload exceeding MAX_YAML_BYTES (64 KB)
  const half = "x".repeat(Math.floor(MAX_YAML_BYTES / 2) + 256);
  const res = validateScenePayloadLimits(`note: "${half}"\n`, {
    "models/audio_dial.model.yaml": `note: "${half}"\n`,
  });
  assert.equal(res.ok, false);
  assert.equal(res.reason, "E_LIMIT_EXCEEDED");

  // Rejects path traversal inside modelOverrides before worker ever receives it
  const trav = validateScenePayloadLimits("video: {}\n", {
    "../etc/passwd": "evil",
  });
  assert.equal(trav.ok, false);
  assert.equal(trav.reason, "E_LIMIT_EXCEEDED");
});

test("transport: forwards valid modelOverrides and rejects traversal/oversized overrides", async () => {
  const workers: FakeWorker[] = [];
  const transport = new StudioTransport({
    baseUrl: "http://127.0.0.1:8081/redolt/",
    workerFactory: () => {
      const w = new FakeWorker();
      workers.push(w);
      return w;
    },
  });
  const boot = transport.start();
  workers[0].emit({ id: workers[0].posted[0].id, type: "READY", ok: true });
  await boot;

  const overrides = { "models/audio_dial.model.yaml": "model: audio_dial\nparts: []\n" };
  const chkP = transport.check("import: [models/audio_dial.model.yaml]\n", {
    modelOverrides: overrides,
  });
  const sent = workers[0].posted[workers[0].posted.length - 1];
  assert.equal(sent.type, "CHECK");
  if (sent.type === "CHECK") {
    assert.deepEqual(sent.modelOverrides, overrides);
  }
  workers[0].emit({ id: sent.id, type: "CHECK_RESULT", ok: true, valid: true, diagnostics: [] });
  assert.equal((await chkP).ok, true);

  // Path traversal rejected without posting to worker
  const preCount = workers[0].posted.length;
  const badRes = await transport.compile("video: {}\n", {
    modelOverrides: { "../etc/passwd": "bad" },
  });
  assert.equal(badRes.ok, false);
  assert.equal(badRes.reason, "E_LIMIT_EXCEEDED");
  assert.equal(workers[0].posted.length, preCount);
  transport.dispose();
});

test("catalog & export: parseSceneImports handles inline/block YAML and buildZipBytes emits valid ZIP", () => {
  assert.deepEqual(
    parseSceneImports("import: [models/audio_console.model.yaml, ./models/audio_dial.model.yaml, builtin:gear]\n"),
    ["models/audio_console.model.yaml", "models/audio_dial.model.yaml"],
  );
  assert.deepEqual(
    parseSceneImports("import:\n  - models/lowpoly_owl.model.yaml\n  - \"models/potted_plant.model.yaml\"\n"),
    ["models/lowpoly_owl.model.yaml", "models/potted_plant.model.yaml"],
  );

  const zipBytes = buildZipBytes([
    { path: "scene.yaml", content: "import: [models/audio_dial.model.yaml]\n" },
    { path: "models/audio_dial.model.yaml", content: "model: audio_dial\n" },
  ]);
  // ZIP local file header signature PK\x03\x04
  assert.equal(zipBytes[0], 0x50);
  assert.equal(zipBytes[1], 0x4b);
  assert.equal(zipBytes[2], 0x03);
  assert.equal(zipBytes[3], 0x04);
  const decoded = new TextDecoder().decode(zipBytes);
  assert.ok(decoded.includes("scene.yaml"));
  assert.ok(decoded.includes("models/audio_dial.model.yaml"));
});

test("site actions: get_model_yaml, update_model_yaml confirmation gate, and multi-file check_scene", async () => {
  const workers: FakeWorker[] = [];
  const transport = new StudioTransport({
    baseUrl: "http://127.0.0.1:8081/redolt/",
    workerFactory: () => {
      const w = new FakeWorker();
      workers.push(w);
      return w;
    },
  });
  const boot = transport.start();
  workers[0].emit({ id: workers[0].posted[0].id, type: "READY", ok: true });
  await boot;

  const modelState = new Map<string, string>([
    ["models/audio_console.model.yaml", "model: audio_console\nparams:\n  deck_width: {type: number, default: 0.19}\n  deck_depth: {type: number, default: 0.19}\n# unsaved tab edit\nparts: {}\n"],
  ]);
  let sceneYaml = "import: [models/audio_console.model.yaml]\nvideo: {}\n";
  let lastViewportScene = "";
  let viewportLoads = 0;
  let lastDiags: unknown[] = [];

  const fakeEditor = {
    getYaml: () => sceneYaml,
    setYaml: (y: string) => {
      sceneYaml = y;
      return 2;
    },
    getFilename: () => "audio_dial.yaml",
    getVersion: () => 2,
    getLineCount: () => sceneYaml.split("\n").length,
    getModelOverrides: () => Object.fromEntries(modelState.entries()),
    getModelYaml: (rel: string) => modelState.get(rel) ?? null,
    isModelDirty: (rel: string) => modelState.has(rel),
    setModelYaml: (rel: string, yamlText: string) => {
      modelState.set(rel, yamlText);
      return 3;
    },
    setDiagnostics: (d: unknown[]) => {
      lastDiags = d;
    },
  };

  const fakeViewport = {
    getMetadata: () => null,
    setCameraView: () => ({ ok: true }),
    loadCompiledScene: async (name: string) => {
      lastViewportScene = name;
      viewportLoads += 1;
    },
  };

  const actions = createStudioActions({
    editor: fakeEditor as unknown as Parameters<typeof createStudioActions>[0]["editor"],
    viewport: fakeViewport as unknown as Parameters<typeof createStudioActions>[0]["viewport"],
    transport,
    baseUrl: "http://127.0.0.1:8081/redolt/",
    fallbackModels: [],
  });
  const byName = new Map(actions.map((a) => [a.name, a]));

  // 1. get_model_yaml returns unsaved tab buffer, parsed params, and rejects traversal
  const getModel = byName.get("get_model_yaml")!;
  const readOk = (await getModel.execute({ path: "models/audio_console.model.yaml" })) as Record<string, unknown>;
  assert.equal(readOk.ok, true);
  assert.equal(readOk.dirty, true);
  assert.deepEqual(readOk.params, ["deck_width", "deck_depth"]);
  assert.ok(String(readOk.yaml).includes("# unsaved tab edit"));

  const readBad = (await getModel.execute({ path: "../secret.model.yaml" })) as Record<string, unknown>;
  assert.equal(readBad.ok, false);
  assert.equal(readBad.reason, "E_INVALID_PATH");

  // 2. check_scene merges yaml + explicit model_overrides and rejects traversal keys
  const checkAction = byName.get("check_scene")!;
  const chkBad = (await checkAction.execute(
    { yaml: sceneYaml, model_overrides: { "../evil.model.yaml": "x" } },
    { callerOrigin: "local" },
  )) as Record<string, unknown>;
  assert.equal(chkBad.ok, false);
  assert.equal(chkBad.reason, "E_INVALID_PATH");

  const overrideYaml = "model: audio_console\nparams:\n  deck_width: {type: number, default: 0.26}\n";
  const chkP = checkAction.execute(
    {
      yaml: sceneYaml,
      model_overrides: [{ path: "models/audio_console.model.yaml", yaml: overrideYaml }],
    },
    { callerOrigin: "local" },
  );
  const chkReq = workers[0].posted[workers[0].posted.length - 1];
  assert.equal(chkReq.type, "CHECK");
  if (chkReq.type === "CHECK") {
    assert.equal(chkReq.modelOverrides?.["models/audio_console.model.yaml"], overrideYaml);
  }
  workers[0].emit({
    id: chkReq.id,
    type: "CHECK_RESULT",
    ok: true,
    valid: true,
    diagnostics: [
      {
        code: "W_OBJECT_OVERLAP",
        severity: "warning",
        file: "audio_dial.yaml",
        line: 12,
        column: 3,
        path: "objects.dial_2",
        message: "Overlap check",
      },
    ],
  });
  const chkRes = (await chkP) as { ok: boolean; warnings: Array<Record<string, unknown>> };
  assert.equal(chkRes.ok, true);
  assert.equal(chkRes.warnings[0].col, 3);
  assert.equal(chkRes.warnings[0].file, "audio_dial.yaml");

  // 3. update_model_yaml validates first, then declines cleanly when confirmation returns false
  const updateModel = byName.get("update_model_yaml")!;
  assert.equal(updateModel.effect, "irreversible");
  const preBuffer = modelState.get("models/audio_console.model.yaml");
  const declineP = updateModel.execute(
    { path: "models/audio_console.model.yaml", yaml: overrideYaml },
    {
      callerOrigin: "local",
      confirmMutation: async () => false,
    },
  );
  for (let i = 0; i < 20 && workers[0].posted[workers[0].posted.length - 1]?.type !== "CHECK"; i += 1) {
    await new Promise((r) => setTimeout(r, 5));
  }
  const preDeclineChk = workers[0].posted[workers[0].posted.length - 1];
  assert.equal(preDeclineChk.type, "CHECK");
  workers[0].emit({ id: preDeclineChk.id, type: "CHECK_RESULT", ok: true, valid: true, diagnostics: [] });
  const declined = (await declineP) as Record<string, unknown>;
  assert.equal(declined.applied, false);
  assert.equal(declined.reason, "user_declined");
  assert.equal(modelState.get("models/audio_console.model.yaml"), preBuffer);
  assert.equal(viewportLoads, 0);

  // 4. update_model_yaml validates, confirms, compiles and applies tab + viewport update when confirmed
  const confirmP = updateModel.execute(
    { path: "models/audio_console.model.yaml", yaml: overrideYaml, summary: "Widen deck to 0.26m" },
    {
      callerOrigin: "local",
      confirmMutation: async () => true,
    },
  );
  for (let i = 0; i < 20 && workers[0].posted[workers[0].posted.length - 1]?.type !== "CHECK"; i += 1) {
    await new Promise((r) => setTimeout(r, 5));
  }
  const preConfirmChk = workers[0].posted[workers[0].posted.length - 1];
  assert.equal(preConfirmChk.type, "CHECK");
  workers[0].emit({ id: preConfirmChk.id, type: "CHECK_RESULT", ok: true, valid: true, diagnostics: [] });
  for (let i = 0; i < 20 && workers[0].posted[workers[0].posted.length - 1]?.type !== "COMPILE"; i += 1) {
    await new Promise((r) => setTimeout(r, 5));
  }
  const cmpReq = workers[0].posted[workers[0].posted.length - 1];
  assert.equal(cmpReq.type, "COMPILE");
  workers[0].emit({
    id: cmpReq.id,
    type: "COMPILE_RESULT",
    ok: true,
    ir: { schema_version: 1, objects: [{ id: "console_deck", parent: null }] } as unknown as NonNullable<import("../worker/protocol").CompileResponse["ir"]>,
    meshes: {},
    diagnostics: [],
  });
  const appliedRes = (await confirmP) as Record<string, unknown>;
  assert.equal(appliedRes.ok, true);
  assert.equal(appliedRes.applied, true);
  assert.equal(appliedRes.path, "models/audio_console.model.yaml");
  assert.equal(modelState.get("models/audio_console.model.yaml"), overrideYaml);
  assert.equal(viewportLoads, 1);
  assert.equal(lastViewportScene, "audio_dial");
  assert.deepEqual(lastDiags, []);

  transport.dispose();
});

test("export zip: sanitizeZipEntryPath, headers/CRC-32, recursive models, modified overrides, and Python zipfile parity", async () => {
  assert.equal(sanitizeZipEntryPath("./models\\audio_dial.model.yaml"), "models/audio_dial.model.yaml");
  for (const bad of ["../secret.yaml", "/etc/passwd", "C:/evil.yaml", "models/../x.yaml", ""]) {
    assert.throws(() => sanitizeZipEntryPath(bad), `Expected '${bad}' to be rejected`);
  }

  const sources: Record<string, string> = {
    "models/audio_console.model.yaml": "import: [models/sub_part.model.yaml]\nmodel: audio_console\n",
    "models/sub_part.model.yaml": "import: [models/audio_console.model.yaml]\nmodel: sub_part\n",
    "models/audio_dial.model.yaml": "model: audio_dial\n# stale bundled\n",
  };
  const editedDial = "model: audio_dial\n# live edited override\n";
  const sceneYaml =
    "import: [models/audio_console.model.yaml, models/audio_dial.model.yaml, ../secret.yaml, models/missing.model.yaml]\nobjects: {}\n";

  const { bundle, bytes } = await buildSceneZipBytes({
    sceneFilename: "audio_dial.yaml",
    sceneYaml,
    modelBuffers: {
      "models/audio_dial.model.yaml": editedDial,
    },
    dirtyModelPaths: ["models/audio_dial.model.yaml"],
    resolveModelSource: async (p) => sources[p] ?? null,
  });

  assert.equal(bundle.zipFilename, "audio_dial-bundle.zip");
  assert.deepEqual(bundle.rejectedPaths, ["../secret.yaml"]);
  assert.deepEqual(bundle.missingPaths, ["models/missing.model.yaml"]);

  const entryNames = bundle.entries.map((e) => e.path);
  assert.deepEqual(entryNames, [
    "audio_dial.yaml",
    "models/audio_console.model.yaml",
    "models/audio_dial.model.yaml",
    "models/sub_part.model.yaml",
    "README.txt",
  ]);
  const exportedDial = bundle.entries.find((e) => e.path === "models/audio_dial.model.yaml")!;
  assert.equal(exportedDial.content, editedDial);
  const readme = String(bundle.entries.find((e) => e.path === "README.txt")!.content);
  assert.ok(readme.includes("redolt check audio_dial.yaml"));
  assert.ok(readme.includes("redolt render audio_dial.yaml"));
  assert.ok(readme.includes("models/audio_dial.model.yaml (edited locally)"));

  // Check local header, central directory, EOCD, UTF-8 flag, and CRC-32 directly
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  assert.equal(view.getUint32(0, true), 0x04034b50);
  assert.equal(view.getUint16(6, true), 0x0800);
  assert.equal(view.getUint32(14, true), crc32(new TextEncoder().encode(sceneYaml)));
  const eocdOffset = bytes.byteLength - 22;
  assert.equal(view.getUint32(eocdOffset, true), 0x06054b50);
  assert.equal(view.getUint16(eocdOffset + 10, true), bundle.entries.length);

  // Verify real extraction and CRC integrity via Python zipfile.ZipFile
  const b64 = Buffer.from(bytes).toString("base64");
  const pyOut = execFileSync(
    "python",
    [
      "-c",
      [
        "import base64, io, json, sys, zipfile",
        "data = base64.b64decode(sys.stdin.read())",
        "with zipfile.ZipFile(io.BytesIO(data), 'r') as zf:",
        "    assert zf.testzip() is None",
        "    print(json.dumps({n: zf.read(n).decode('utf-8') for n in zf.namelist()}))",
      ].join("\n"),
    ],
    { input: b64, encoding: "utf8" },
  );
  const extracted = JSON.parse(pyOut) as Record<string, string>;
  assert.deepEqual(Object.keys(extracted), entryNames);
  assert.equal(extracted["models/audio_dial.model.yaml"], editedDial);
  assert.equal(extracted["audio_dial.yaml"], sceneYaml);
});

test("create new files: slug validation, custom file cap, template helpers, upsert agent flow, and ZIP export", async () => {
  // 1. Strict slug & path validation
  assert.deepEqual(validateModelOverridePath("models/custom_knob.model.yaml"), {
    ok: true,
    normalized: "models/custom_knob.model.yaml",
  });
  for (const badModel of [
    "models/Bad Name.model.yaml",
    "models/Uppercase.model.yaml",
    "models/a/b.model.yaml",
    "../x.model.yaml",
    "models/a.model.yaml",
  ]) {
    assert.equal(validateModelOverridePath(badModel).ok, false, `Expected '${badModel}' rejected`);
  }

  assert.deepEqual(validateSceneFilename("custom_scene.yaml"), {
    ok: true,
    normalized: "custom_scene.yaml",
  });
  for (const badScene of ["Custom.yaml", "models/x.yaml", "../x.yaml", "x.yaml"]) {
    assert.equal(validateSceneFilename(badScene).ok, false, `Expected '${badScene}' rejected`);
  }

  assert.equal(isBundledModelPath("models/audio_dial.model.yaml"), true);
  assert.equal(isBundledModelPath("models/custom_knob.model.yaml"), false);

  // 2. MAX_CUSTOM_MODEL_FILES session cap
  const tooManyCustom: Record<string, string> = {};
  for (let i = 0; i <= MAX_CUSTOM_MODEL_FILES; i += 1) {
    tooManyCustom[`models/custom_${i}.model.yaml`] = `model: custom_${i}\n`;
  }
  const capRes = validateScenePayloadLimits("video: {}\n", tooManyCustom);
  assert.equal(capRes.ok, false);
  assert.equal(capRes.reason, "E_LIMIT_EXCEEDED");

  // 3. Import helper idempotency + removal
  const inlineScene = "import: [models/audio_dial.model.yaml]\nobjects: {}\n";
  const withAddedInline = appendImportToSceneYaml(inlineScene, "models/custom_knob.model.yaml");
  assert.ok(withAddedInline.includes("models/custom_knob.model.yaml"));
  assert.equal(appendImportToSceneYaml(withAddedInline, "models/custom_knob.model.yaml"), withAddedInline);
  const removedInline = removeImportFromSceneYaml(withAddedInline, "models/custom_knob.model.yaml");
  assert.deepEqual(parseSceneImports(removedInline), ["models/audio_dial.model.yaml"]);

  const blockScene = "video: {}\nimport:\n  - models/audio_dial.model.yaml\nobjects: {}\n";
  const withAddedBlock = appendImportToSceneYaml(blockScene, "models/custom_knob.model.yaml");
  assert.deepEqual(parseSceneImports(withAddedBlock), [
    "models/audio_dial.model.yaml",
    "models/custom_knob.model.yaml",
  ]);
  assert.deepEqual(parseSceneImports(removeImportFromSceneYaml(withAddedBlock, "models/custom_knob.model.yaml")), [
    "models/audio_dial.model.yaml",
  ]);

  const noImportScene = "video: {}\nobjects:\n  a: {}\n";
  const withCreatedImport = appendImportToSceneYaml(noImportScene, "models/custom_knob.model.yaml");
  assert.deepEqual(parseSceneImports(withCreatedImport), ["models/custom_knob.model.yaml"]);

  // 4. Verify starter templates compile cleanly with real Python engine_core
  const modelYaml = buildNewModelTemplate("custom_knob");
  const sceneYamlTemplate = buildNewSceneTemplate("custom_scene");
  const pkgRoots = ["engine_ir", "engine_geometry", "engine_core"]
    .map((pkg) => {
      const fromStudio = path.resolve(process.cwd(), `../../packages/${pkg}/src`);
      const fromRoot = path.resolve(process.cwd(), `packages/${pkg}/src`);
      return fs.existsSync(fromStudio) ? fromStudio : fromRoot;
    });
  const pyCompileCheck = execFileSync(
    "python",
    [
      "-c",
      [
        "import json, sys, tempfile",
        "from pathlib import Path",
        "payload = json.loads(sys.stdin.read())",
        "sys.path[:0] = payload['pkg_roots']",
        "from engine_core.parse import parse_config_text",
        "from engine_core.compile import compile_parsed",
        "from engine_core.spatial_checks import analyze_compiled_scene",
        "with tempfile.TemporaryDirectory() as td:",
        "    root = Path(td)",
        "    (root / 'models').mkdir()",
        "    (root / 'models' / 'custom_knob.model.yaml').write_text(payload['model'], encoding='utf-8')",
        "    s_with = \"video: {length: 3s, fps: 24, size: 1280x720, quality: low, seed: 1}\\nimport: [models/custom_knob.model.yaml]\\nobjects:\\n  k: {use: custom_knob, position: center}\\nscene: {light: studio_soft}\\ncamera: {view: three_quarter, shot: medium, fit: box, look_at: k}\\noutput: k.mp4\\n\"",
        "    for label, txt in [('model_scene', s_with), ('standalone', payload['scene'])]:",
        "        p = parse_config_text(txt, f'{label}.yaml')",
        "        o = compile_parsed(p, target='threejs', project_root=root, allow_preview_approximations=True)",
        "        sp = analyze_compiled_scene(json.loads(o.ir_json), raw_data=p.data, source_map=p.source_map)",
        "        assert len(o.warnings) == 0, o.warnings",
        "        assert len(sp['warnings']) == 0, sp['warnings']",
        "print('TEMPLATES_OK')",
      ].join("\n"),
    ],
    {
      input: JSON.stringify({ model: modelYaml, scene: sceneYamlTemplate, pkg_roots: pkgRoots }),
      encoding: "utf8",
    },
  );
  assert.equal(pyCompileCheck.trim(), "TEMPLATES_OK");

  // 5. Upsert update_model_yaml creating a brand-new model + discovery via get_model_yaml/list_available_models + ZIP export
  const workers: FakeWorker[] = [];
  const transport = new StudioTransport({
    baseUrl: "http://127.0.0.1:8081/redolt/",
    workerFactory: () => {
      const w = new FakeWorker();
      workers.push(w);
      return w;
    },
  });
  const boot = transport.start();
  workers[0].emit({ id: workers[0].posted[0].id, type: "READY", ok: true });
  await boot;

  const customModels = new Map<string, string>();
  let sceneText = "import: [models/custom_knob.model.yaml]\nvideo: {}\n";
  const fakeEditor = {
    getYaml: () => sceneText,
    setYaml: (y: string) => {
      sceneText = y;
      return 2;
    },
    getFilename: () => "custom.yaml",
    getVersion: () => 2,
    getLineCount: () => sceneText.split("\n").length,
    getModelOverrides: () => Object.fromEntries(customModels.entries()),
    getModelYaml: (rel: string) => customModels.get(rel) ?? null,
    hasModel: (rel: string) => isBundledModelPath(rel) || customModels.has(rel),
    isModelDirty: (rel: string) => customModels.has(rel),
    getCustomModels: () =>
      Array.from(customModels.entries()).map(([path]) => ({
        name: "custom_knob",
        path,
        source: "custom" as const,
        params: ["radius", "height", "color"],
      })),
    setModelYaml: (rel: string, text: string) => {
      customModels.set(rel, text);
      return 3;
    },
    setDiagnostics: () => {},
  };

  const fakeViewport = {
    getMetadata: () => null,
    setCameraView: () => ({ ok: true }),
    loadCompiledScene: async () => {},
  };

  const actions = createStudioActions({
    editor: fakeEditor as unknown as Parameters<typeof createStudioActions>[0]["editor"],
    viewport: fakeViewport as unknown as Parameters<typeof createStudioActions>[0]["viewport"],
    transport,
    baseUrl: "http://127.0.0.1:8081/redolt/",
    fallbackModels: [],
  });
  const byName = new Map(actions.map((a) => [a.name, a]));

  const updateModel = byName.get("update_model_yaml")!;
  // Declined creation leaves state untouched after isolated CHECK
  const declineCreateP = updateModel.execute(
    { path: "models/custom_knob.model.yaml", yaml: modelYaml },
    { callerOrigin: "local", confirmMutation: async () => false },
  );
  for (let i = 0; i < 20 && workers[0].posted[workers[0].posted.length - 1]?.type !== "CHECK"; i += 1) {
    await new Promise((r) => setTimeout(r, 5));
  }
  const chkDecline = workers[0].posted[workers[0].posted.length - 1];
  assert.equal(chkDecline.type, "CHECK");
  workers[0].emit({ id: chkDecline.id, type: "CHECK_RESULT", ok: true, valid: true, diagnostics: [] });
  const declined = (await declineCreateP) as Record<string, unknown>;
  assert.equal(declined.applied, false);
  assert.equal(declined.created, false);
  assert.equal(declined.reason, "user_declined");
  assert.equal(customModels.has("models/custom_knob.model.yaml"), false);

  // Confirmed creation marks created: true and registers model
  const createP = updateModel.execute(
    { path: "models/custom_knob.model.yaml", yaml: modelYaml, summary: "Create custom_knob model" },
    { callerOrigin: "local", confirmMutation: async () => true },
  );
  for (let i = 0; i < 20 && workers[0].posted[workers[0].posted.length - 1]?.type !== "CHECK"; i += 1) {
    await new Promise((r) => setTimeout(r, 5));
  }
  const chkCreate = workers[0].posted[workers[0].posted.length - 1];
  assert.equal(chkCreate.type, "CHECK");
  workers[0].emit({ id: chkCreate.id, type: "CHECK_RESULT", ok: true, valid: true, diagnostics: [] });
  for (let i = 0; i < 20 && workers[0].posted[workers[0].posted.length - 1]?.type !== "COMPILE"; i += 1) {
    await new Promise((r) => setTimeout(r, 5));
  }
  const cmpReq = workers[0].posted[workers[0].posted.length - 1];
  assert.equal(cmpReq.type, "COMPILE");
  workers[0].emit({
    id: cmpReq.id,
    type: "COMPILE_RESULT",
    ok: true,
    ir: { schema_version: 1, objects: [{ id: "knob_1", parent: null }] } as unknown as NonNullable<import("../src/worker/protocol").CompileResponse["ir"]>,
    meshes: {},
    diagnostics: [],
  });
  const createdRes = (await createP) as Record<string, unknown>;
  assert.equal(createdRes.ok, true);
  assert.equal(createdRes.applied, true);
  assert.equal(createdRes.created, true);
  assert.equal(customModels.get("models/custom_knob.model.yaml"), modelYaml);

  // list_available_models passes overrides & sees custom model
  const listP = byName.get("list_available_models")!.execute({}) as Promise<{ ok: boolean; models: Array<Record<string, unknown>> }>;
  for (let i = 0; i < 20 && workers[0].posted[workers[0].posted.length - 1]?.type !== "LIST_MODELS"; i += 1) {
    await new Promise((r) => setTimeout(r, 5));
  }
  const listReq = workers[0].posted[workers[0].posted.length - 1];
  assert.equal(listReq.type, "LIST_MODELS");
  workers[0].emit({
    id: listReq.id,
    type: "LIST_MODELS_RESULT",
    ok: true,
    models: [
      {
        name: "custom_knob",
        path: "models/custom_knob.model.yaml",
        source: "custom",
        params: ["radius", "height", "color"],
      },
    ],
  });
  const listed = await listP;
  assert.equal(listed.ok, true);
  assert.ok(listed.models.some((m) => m.path === "models/custom_knob.model.yaml" && m.source === "custom"));

  // get_model_yaml reads newly created model cleanly
  const readCreated = (await byName.get("get_model_yaml")!.execute({
    path: "models/custom_knob.model.yaml",
  })) as Record<string, unknown>;
  assert.equal(readCreated.ok, true);
  assert.equal(readCreated.yaml, modelYaml);

  // Export ZIP includes custom_knob.model.yaml at exact relative path
  const { bundle } = await buildSceneZipBytes({
    sceneFilename: "custom.yaml",
    sceneYaml: sceneText,
    modelBuffers: Object.fromEntries(customModels.entries()),
    dirtyModelPaths: customModels.keys(),
    customModelPaths: customModels.keys(),
  });
  assert.ok(bundle.entries.some((e) => e.path === "models/custom_knob.model.yaml"));

  transport.dispose();
});

test("yaml-highlight: escapes HTML, preserves quoted hex colors, tokenizes YAML constructs, and matches trailing lines", () => {
  // 1. XSS escaping
  const xss = highlightYamlLine('title: "<script>alert(\'a&b\')</script>"');
  assert.equal(xss.includes("<script>"), false);
  assert.ok(xss.includes("&lt;script&gt;"));
  assert.ok(xss.includes("&amp;"));

  // 2. Quoted '#' is string, not comment; unquoted '#' after space is comment
  const hexLine = highlightYamlLine('dial_color: "#FF551A" # brand accent');
  assert.ok(hexLine.includes('<span class="tok-key">dial_color</span>'));
  assert.ok(hexLine.includes('<span class="tok-string">"#FF551A"</span>'));
  assert.ok(hexLine.includes('<span class="tok-comment"># brand accent</span>'));

  const singleHex = highlightYamlLine("floor_color: '#0E1118'");
  assert.ok(singleHex.includes('<span class="tok-string">\'#0E1118\'</span>'));
  assert.equal(singleHex.includes("tok-comment"), false);

  // 3. Numbers, durations, booleans, null, anchors, flow mappings, and list dashes
  const flow = highlightYamlLine("video: {length: 8s, ratio: 1.5e-3, fast: true, empty: null, alt: ~}");
  assert.ok(flow.includes('<span class="tok-key">length</span>'));
  assert.ok(flow.includes('<span class="tok-number">8s</span>'));
  assert.ok(flow.includes('<span class="tok-number">1.5e-3</span>'));
  assert.ok(flow.includes('<span class="tok-bool">true</span>'));
  assert.ok(flow.includes('<span class="tok-null">null</span>'));
  assert.ok(flow.includes('<span class="tok-null">~</span>'));

  const listAnchor = highlightYamlLine("  - my-item: *base_anchor &self");
  assert.ok(listAnchor.includes('<span class="tok-punct">-</span>'));
  assert.ok(listAnchor.includes('<span class="tok-key">my-item</span>'));
  assert.ok(listAnchor.includes('<span class="tok-anchor">*base_anchor</span>'));
  assert.ok(listAnchor.includes('<span class="tok-anchor">&amp;self</span>'));

  // 4. Trailing newline & line count parity
  const multi = "a: 1\nb: 2\n";
  const lines = highlightYamlLines(multi);
  assert.equal(lines.length, multi.split("\n").length);
  assert.equal(highlightYaml(multi).endsWith("\n "), true);

  // 5. Large-input guard falls back cleanly without throwing
  const huge = Array.from({ length: 2600 }, (_, i) => `k_${i}: <tag> & ${i}`).join("\n");
  const hugeLines = highlightYamlLines(huge);
  assert.equal(hugeLines.length, 2600);
  assert.ok(hugeLines[0].includes("&lt;tag&gt; &amp; 0"));
  assert.equal(hugeLines[0].includes("tok-key"), false);
});

test("yaml-highlight: 2-space Tab and Shift+Tab indentation preserves cursor and selections", () => {
  // 1. Collapsed cursor Tab inserts 2 spaces
  assert.deepEqual(applyYamlTabIndentation("objects:\nknob: 1", 9, 9, false), {
    value: "objects:\n  knob: 1",
    selectionStart: 11,
    selectionEnd: 11,
  });

  // 2. Collapsed cursor Shift+Tab outdents up to 2 spaces and clamps at line start
  assert.deepEqual(applyYamlTabIndentation("objects:\n  knob: 1", 12, 12, true), {
    value: "objects:\nknob: 1",
    selectionStart: 10,
    selectionEnd: 10,
  });
  assert.deepEqual(applyYamlTabIndentation("objects:\n knob: 1", 10, 10, true), {
    value: "objects:\nknob: 1",
    selectionStart: 9,
    selectionEnd: 9,
  });
  assert.deepEqual(applyYamlTabIndentation("objects:\nknob: 1", 9, 9, true), {
    value: "objects:\nknob: 1",
    selectionStart: 9,
    selectionEnd: 9,
  });

  // 3. Multi-line block indent with Tab then outdent with Shift+Tab
  const block = "a: 1\nb: 2\nc: 3\n";
  const indented = applyYamlTabIndentation(block, 0, 10, false);
  assert.equal(indented.value, "  a: 1\n  b: 2\nc: 3\n");
  assert.equal(indented.selectionStart, 0);
  assert.equal(indented.selectionEnd, 14);

  const outdented = applyYamlTabIndentation(indented.value, indented.selectionStart, indented.selectionEnd, true);
  assert.equal(outdented.value, block);
  assert.equal(outdented.selectionStart, 0);
  assert.equal(outdented.selectionEnd, 10);
});

test("activity-tracker: concurrent tasks, idempotent end(), rejected promises, priority order, and anti-flicker delays", async () => {
  const tracker = new ActivityTracker({ barDelayMs: 30, minVisibleMs: 50, dimDelayMs: 40 });
  const snapshots: ReturnType<ActivityTracker["getSnapshot"]>[] = [];
  const unsub = tracker.subscribe((s) => snapshots.push(s));

  // 1. Overlapping concurrent tasks keep tracker busy until last end() & respect priority order
  const endBoot = tracker.begin("pyodide-boot", "Loading Pyodide…");
  const endCheck = tracker.begin("check", "Checking audio_dial.yaml…", { file: "audio_dial.yaml" });
  const endExport = tracker.begin("export", "Exporting ZIP…");

  let snap = tracker.getSnapshot();
  assert.equal(snap.isBusy, true);
  assert.equal(snap.activeTasks.length, 3);
  assert.equal(snap.primaryTask?.kind, "export");
  assert.equal(snap.primaryLabel, "Exporting ZIP…");
  assert.equal(snap.showBarSpinner, false); // Anti-flicker 30ms delay not elapsed yet
  assert.ok(snap.activeFiles.has("audio_dial.yaml"));

  // Calling end() twice is idempotent and never makes counts negative
  endExport();
  endExport();
  snap = tracker.getSnapshot();
  assert.equal(snap.byKind.export, 0);
  assert.equal(snap.primaryTask?.kind, "check");
  assert.equal(snap.activeTasks.length, 2);

  // Wait past barDelayMs so spinner becomes visible
  await new Promise((r) => setTimeout(r, 45));
  snap = tracker.getSnapshot();
  assert.equal(snap.showBarSpinner, true);
  assert.equal(snap.visualLabel, "Checking audio_dial.yaml…");

  endCheck();
  endBoot();

  // Minimum visible duration keeps bar steady briefly after short finish, then clears
  assert.equal(tracker.getSnapshot().isBusy, false);
  await new Promise((r) => setTimeout(r, 70));
  snap = tracker.getSnapshot();
  assert.equal(snap.isBusy, false);
  assert.equal(snap.showBarSpinner, false);
  assert.equal(snap.visualLabel, null);

  // 2. Rejected promise inside run() always clears state cleanly
  await assert.rejects(
    tracker.run("compile", "Compiling scene.yaml…", async () => {
      assert.equal(tracker.getSnapshot().byKind.compile, 1);
      throw new Error("boom");
    }, { file: "scene.yaml" }),
    /boom/,
  );
  snap = tracker.getSnapshot();
  assert.equal(snap.isBusy, false);
  assert.equal(snap.byKind.compile, 0);
  assert.equal(snap.activeFiles.size, 0);

  unsub();
  tracker.dispose();
  assert.ok(snapshots.length >= 4);
});

test("5-layer geometry: sceneRequiresGeometryWorker lazy-gates non-manifold scenes and evalSdf + manifold-3d v4 match Python parity", async () => {
  const simpleIr = {
    ir_version: "0.2.0",
    video: { fps: 24, width: 640, height: 480, frame_start: 0, frame_end: 24 },
    objects: [
      {
        id: "dial.mesh",
        parent: null,
        pivot: null,
        geometry: { kind: "primitive", shape: "box", size: [1, 1, 1], segments: 1 },
        material: null,
        transform: { location: [0, 0, 0], rotation_euler: [0, 0, 0], scale: [1, 1, 1] },
      },
    ],
    tracks: [],
    lights: [],
    environment: { background: [0.1, 0.1, 0.1, 1] },
    output: {},
  };
  assert.equal(sceneRequiresGeometryWorker(simpleIr as never), false);

  const sdfIr = {
    ...simpleIr,
    objects: [
      {
        ...simpleIr.objects[0],
        id: "pod",
        geometry: {
          kind: "sdf",
          bounds: [[-0.2, -0.2, -0.2], [0.2, 0.2, 0.2]],
          edge_length: 0.02,
          root: { op: "sphere", radius: 0.1 },
        },
      },
    ],
  };
  assert.equal(sceneRequiresGeometryWorker(sdfIr as never), true);

  // Verify evalSdf + manifold-3d v4 extrude / lathe / csg / levelSet API in Node
  const manifoldPkg = await import("manifold-3d");
  const wasmPath = path.resolve(process.cwd(), "node_modules/manifold-3d/manifold.wasm");
  const mod = await manifoldPkg.default({
    locateFile: () => wasmPath,
  });
  mod.setup();
  const { Manifold, CrossSection } = mod;

  const cs = CrossSection.evenOdd([[[-0.2, -0.2], [0.2, -0.2], [0.2, 0.2], [-0.2, 0.2]]]);
  const ex = Manifold.extrude(cs, 0.1, 0, 0, [1, 1], false);
  const normEx = ex.calculateNormals(35);
  const mEx = normEx.getMesh();
  assert.equal(mEx.numProp, 6);
  assert.ok(mEx.numTri > 0);
  assert.ok(Math.abs(ex.volume() - 0.4 * 0.4 * 0.1) < 1e-6);

  const lf = Manifold.levelSet(
    ([x, y, z]: [number, number, number]) => -evalSdf({ op: "sphere", radius: 0.12 }, x, y, z),
    { min: [-0.2, -0.2, -0.2], max: [0.2, 0.2, 0.2] },
    0.02,
  );
  assert.ok(lf.numTri() > 0);
  const status = lf.status() as unknown;
  assert.ok(status === "NoError" || status === 0);

  [lf, normEx, ex, cs].forEach((h) => h.delete());
});

test("scene label: resolves uploaded stem > unchanged preset > output stem > untitled_scene", () => {
  const watchYaml = [
    "video: {length: 4s, fps: 24, size: 1280x720, quality: medium, seed: 1}",
    "objects: {case: {parts: {body: {shape: cylinder, size: [0.04, 0.04, 0.01]}}}}",
    "scene: {light: studio_soft}",
    "camera: {view: three_quarter, shot: medium, fit: box, look_at: case}",
    "output: tourbillon_watch_showcase.mp4",
  ].join("\n");

  // 1. Uploaded filename wins while unchanged
  assert.equal(
    resolveSceneDisplayLabel({
      yamlText: watchYaml,
      uploadedFilename: "/tmp/my_upload.yaml",
      uploadedYaml: watchYaml,
      presetName: "audio_dial",
      presetYaml: "output: audio_dial.mp4",
    }),
    "my_upload",
  );

  // 2. Preset name applies only while YAML still matches preset
  assert.equal(
    resolveSceneDisplayLabel({
      yamlText: "output: something.mp4",
      presetName: "audio_dial",
      presetYaml: "output: something.mp4",
    }),
    "audio_dial",
  );

  // 3. Pasting new YAML invalidates previous preset and parses output: stem (scalar & block)
  assert.equal(
    resolveSceneDisplayLabel({
      yamlText: watchYaml,
      presetName: "audio_dial",
      presetYaml: "output: audio_dial.mp4",
    }),
    "tourbillon_watch_showcase",
  );
  assert.equal(
    parseOutputStemFromYaml("output:\n  path: renders/hero_cut.mp4\n"),
    "hero_cut",
  );

  // 4. Fallback when output: absent
  assert.equal(
    resolveSceneDisplayLabel({
      yamlText: "objects: {}\n",
      presetName: "audio_dial",
      presetYaml: "output: audio_dial.mp4",
    }),
    "untitled_scene",
  );
});

test("threejs polish: optical transmission settings, macro shadow frustum fit, and floor contact offset", () => {
  const macroIr = {
    ir_version: "0.2.0",
    seed: 1,
    video: { fps: 24, width: 1280, height: 720, frame_start: 0, frame_end: 24 },
    assets: [],
    objects: [
      {
        id: "watch.plinth",
        parent: null,
        pivot: null,
        geometry: { kind: "primitive", shape: "cylinder", size: [0.06, 0.06, 0.006], segments: 32 },
        material: {
          color: [0.1, 0.1, 0.12, 1],
          roughness: 0.4,
          metallic: 0.2,
        },
        deform: {},
        transform: { location: [0, 0, 0.003], rotation_euler: [0, 0, 0], rotation_order: "XYZ", scale: [1, 1, 1] },
      },
      {
        id: "watch.sapphire_dome",
        parent: null,
        pivot: null,
        geometry: { kind: "primitive", shape: "sphere", size: [0.036, 0.036, 0.012], segments: 24 },
        material: {
          color: [0.95, 0.98, 1.0, 1],
          roughness: 0.03,
          metallic: 0.08,
          transmission: 0.92,
          ior: 1.77,
        },
        deform: {},
        transform: { location: [0, 0, 0.014], rotation_euler: [0, 0, 0], rotation_order: "XYZ", scale: [1, 1, 1] },
      },
    ],
    tracks: [],
    clips: [],
    camera: {
      location: [0.12, -0.14, 0.11],
      look_at: [0, 0, 0.01],
      lens_mm: 65,
      sensor_width_mm: 36,
      clip_start_m: 0.01,
      clip_end_m: 100,
    },
    cuts: null,
    lights: [
      {
        type: "AREA",
        color: [1, 0.98, 0.95],
        energy: 200,
        location: [1.5, -1.8, 2.0],
        rotation_euler: [0.85, 0.0, 0.68],
      },
    ],
    environment: {
      background: [0.04, 0.05, 0.07, 1],
      floor: { color: [0.06, 0.07, 0.09, 1], size: 50.0 },
    },
    post: null,
    audio: [],
    output: { color_management: { view_transform: "AgX", look: "None", exposure: 0 } },
    features: [],
  };

  const built = buildSceneFromIR(macroIr as never, new Map());
  const dome = built.objectsById.get("watch.sapphire_dome") as THREE.Mesh;
  const domeMat = dome.material as THREE.MeshPhysicalMaterial;
  assert.equal(domeMat.transparent, false);
  assert.equal(domeMat.depthWrite, true);
  assert.equal(domeMat.side, THREE.FrontSide);
  assert.equal(domeMat.metalness, 0);
  assert.ok(domeMat.transmission >= 0.98);
  assert.equal(domeMat.thickness, 0.004);
  assert.equal(domeMat.attenuationDistance, Infinity);
  assert.equal(domeMat.envMapIntensity, 0.4);
  assert.equal(domeMat.specularIntensity, 0.55);

  const keyLight = built.worldRoot.getObjectByName("engine_light_0") as THREE.DirectionalLight;
  const frustumWidth = keyLight.shadow.camera.right - keyLight.shadow.camera.left;
  assert.ok(frustumWidth > 0.05 && frustumWidth < 0.4, `Expected tight macro frustum, got ${frustumWidth}`);
  assert.ok(keyLight.shadow.normalBias < 0.002, `Expected small normalBias for macro scene, got ${keyLight.shadow.normalBias}`);

  const floorMesh = built.worldRoot.getObjectByName("engine_floor") as THREE.Mesh;
  const floorMat = floorMesh.material as THREE.MeshStandardMaterial;
  assert.equal(floorMesh.position.z, -0.0002);
  assert.equal(floorMat.polygonOffset, true);
  assert.equal(floorMat.polygonOffsetFactor, 1);
  assert.equal(floorMat.polygonOffsetUnits, 1);
});

test("dynamic examples: mergeMountedExamples discovers new examples and preserves defaults", () => {
  const catalog = mergeMountedExamples([
    "preload/examples/watch.yaml",
    "preload/examples/cinema_camera_showcase.yaml",
    "preload/examples/demo_showcase.yaml",
    "preload/examples/ignored.model.yaml",
    "preload/examples/../escape.yaml",
  ]);
  const keys = Object.keys(catalog);
  assert.equal(keys[0], "audio_dial");
  assert.ok(keys.includes("cinema_camera_showcase"));
  assert.ok(keys.includes("watch"));
  assert.ok(keys.includes("demo_showcase"));
  assert.ok(keys.includes("pedestal"));
  assert.equal(keys.includes("ignored.model"), false);
  assert.equal(catalog.demo_showcase.preloadIrPath, "preload/audio_dial.ir.json");
  assert.equal(catalog.watch.yamlPath, "preload/examples/watch.yaml");
  assert.equal(catalog.cinema_camera_showcase.filename, "cinema_camera_showcase.yaml");
});

test("agentic-web compliance: manifests, closed peer policy, zero secrets, and <=140-char consent cards", () => {
  const studioRoot = fs.existsSync(path.resolve(process.cwd(), "public/agent-manifest.json"))
    ? process.cwd()
    : path.resolve(process.cwd(), "apps/studio");
  const publicRoot = path.join(studioRoot, "public");

  const readJson = (relPath: string) =>
    JSON.parse(fs.readFileSync(path.join(publicRoot, relPath), "utf8")) as Record<string, unknown>;

  const rootManifest = readJson("agent-manifest.json");
  const bridgeManifest = readJson("bridge/agent-manifest.json");
  const mcpManifest = readJson("agent-mcp.json");
  const linksManifest = readJson("links.json");
  const networkJson = readJson("redolt_studio.network.json");
  const nsdeploy = readJson(".well-known/nsdeploy.json");
  const nsdeployAgent = readJson(".well-known/nsdeploy-agent.json");

  const deployment = rootManifest.deployment as Record<string, unknown>;
  assert.equal(deployment?.mode, "static");
  assert.equal(deployment?.self_contained_runtime, true);
  assert.equal(deployment?.browser_mock, false);
  assert.equal(deployment?.direct_byok, true);
  assert.equal(deployment?.public_mcp_facade, false);
  assert.equal((rootManifest.llm_router as Record<string, unknown>)?.mock, false);

  const peerPolicy = rootManifest.peer_policy as Record<string, unknown>;
  assert.equal(peerPolicy?.mode, "closed");
  assert.deepEqual(rootManifest.allowed_peers, []);
  assert.deepEqual(peerPolicy?.deny_origins, []);
  assert.equal((rootManifest.theme as Record<string, unknown>)?.primary, "#FF551A");

  assert.equal(mcpManifest.available, false);
  assert.equal(linksManifest.version, 1);
  assert.deepEqual(linksManifest.networks, { redolt_studio: {} });
  assert.equal(typeof networkJson.llm_config, "object");
  assert.ok(Array.isArray(nsdeploy.exports) && nsdeploy.exports.length >= 1);
  assert.equal((nsdeployAgent as Record<string, unknown>).network, "redolt_studio");

  const actions = rootManifest.actions as Record<string, unknown>;
  assert.equal(actions.module, "./site-actions.js");
  assert.equal(actions.bridge, "./bridge/action-bridge.html");
  assert.equal((bridgeManifest.actions as Record<string, unknown>)?.module, "./bridge-actions.js");
  assert.equal(
    ((bridgeManifest.networks as Array<Record<string, unknown>>)?.[0] ?? {}).name,
    "redolt_studio",
  );

  // Subpath-safe URLs under /redolt/ (no leading slash hardcoding)
  const manifestUrls = [
    String(((rootManifest.networks as Array<Record<string, unknown>>)?.[0] ?? {}).hocon ?? ""),
    String(actions.module ?? ""),
    String(actions.bridge ?? ""),
    String((bridgeManifest.actions as Record<string, unknown>)?.module ?? ""),
  ];
  for (const url of manifestUrls) {
    assert.ok(url.length > 0 && !url.startsWith("/"), `Expected relative subpath URL, got: ${url}`);
    const baseDir = url === "./bridge-actions.js" ? path.join(publicRoot, "bridge") : publicRoot;
    assert.equal(fs.existsSync(path.resolve(baseDir, url)), true, `Missing manifest target: ${url}`);
  }

  // Zero embedded API keys / unsafe eval in Studio source & public wrappers (excluding pinned/generated binaries)
  const scanFiles = [
    ...fs.readdirSync(path.join(studioRoot, "src"), { recursive: true }).map((f) => path.join(studioRoot, "src", String(f))),
    path.join(publicRoot, "agent-manifest.json"),
    path.join(publicRoot, "bridge/agent-manifest.json"),
    path.join(publicRoot, "site-actions.js"),
    path.join(publicRoot, "bridge/bridge-actions.js"),
  ];
  const secretPatterns = [
    /\bsk-[A-Za-z0-9_-]{20,}\b/,
    /\bAIza[0-9A-Za-z_-]{30,}\b/,
    /\bghp_[A-Za-z0-9]{20,}\b/,
    /\bAKIA[0-9A-Z]{16}\b/,
    /\botk_v1_[A-Za-z0-9_-]{16,}\b/,
  ];
  for (const filePath of scanFiles) {
    if (!fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) continue;
    const content = fs.readFileSync(filePath, "utf8");
    for (const pat of secretPatterns) {
      assert.equal(pat.test(content), false, `Potential secret matched ${pat} in ${filePath}`);
    }
    assert.equal(/\beval\s*\(/.test(content), false, `Forbidden eval() found in ${filePath}`);
    assert.equal(/\bnew\s+Function\s*\(/.test(content), false, `Forbidden new Function() found in ${filePath}`);
  }

  // Consent card copy <= 140 chars even at max valid 41-char model slug
  const mainTs = fs.readFileSync(path.join(studioRoot, "src/main.ts"), "utf8");
  const maxSlugModel = `models/${"a".repeat(41)}.model.yaml`;
  const consentCombos = [
    "Apply scene YAML update? Validates, compiles, and replaces the current scene YAML in Redolt Studio.",
    "Apply model YAML update? Validates, compiles, and creates or updates the model tab in Redolt Studio.",
    "Load bundled example scene? Replaces editor YAML and compiles the chosen example into the viewport.",
    `Update ${maxSlugModel}? Validates, compiles, and updates this model tab in Redolt Studio.`,
    `Create ${maxSlugModel}? Validates, compiles, and adds this model tab in Redolt Studio.`,
  ];
  for (const combo of consentCombos) {
    assert.ok(combo.length <= 140, `Consent prompt exceeds 140 chars (${combo.length}): ${combo}`);
  }
  assert.ok(mainTs.includes("MODEL_TIER_RECOMMENDATION"), "Expected model tier recommendation in main.ts");
  assert.ok(mainTs.includes("`Update ${modelPath}?`"), "Expected concise update model consent title");
  assert.ok(mainTs.includes("`Create ${modelPath}?`"), "Expected concise create model consent title");

  const manifestSampleQueries = ((rootManifest.networks as Array<Record<string, unknown>>)?.[0]?.sample_queries ??
    []) as string[];
  assert.deepEqual(
    (networkJson.metadata as Record<string, unknown>)?.sample_queries,
    manifestSampleQueries,
    "redolt_studio.network.json sample_queries must match agent-manifest.json",
  );
  const netTools = (networkJson.tools as Array<Record<string, unknown>>) ?? [];
  const directorTool = netTools.find((t) => t.name === "studio_director");
  const authorTool = netTools.find((t) => t.name === "scene_author");
  assert.ok(
    Array.isArray(directorTool?.tools) && (directorTool!.tools as string[]).includes("website_set_camera_view"),
    "studio_director should have website_set_camera_view for 1-step preset switches",
  );
  assert.ok(
    Array.isArray(authorTool?.tools) && (authorTool!.tools as string[]).includes("website_patch_yaml"),
    "scene_author should expose website_patch_yaml for surgical edits/restyles",
  );
  assert.ok(
    Array.isArray(authorTool?.tools) && (authorTool!.tools as string[]).includes("website_apply_bundle"),
    "scene_author should expose website_apply_bundle for single-pass validated writes",
  );
  assert.equal(
    (authorTool!.tools as string[]).includes("website_update_scene_yaml"),
    false,
    "scene_author must not expose legacy website_update_scene_yaml to avoid double popups",
  );
  assert.equal(
    (authorTool!.tools as string[]).includes("website_update_model_yaml"),
    false,
    "scene_author must not expose legacy website_update_model_yaml to avoid double popups",
  );
  assert.equal(authorTool?.max_steps, 10, "scene_author should allow max_steps: 10");
  const authorInstr = String(authorTool?.instructions ?? "");
  assert.ok(
    authorInstr.length <= 4600,
    `scene_author instructions must stay compact <= 4600 chars (got ${authorInstr.length})`,
  );
  assert.ok(
    authorInstr.includes("NEVER call render_cruse") &&
      authorInstr.includes("NEVER propose or paste YAML in chat") &&
      authorInstr.includes("website_patch_yaml") &&
      authorInstr.includes("website_apply_bundle") &&
      authorInstr.includes("scene_yaml") &&
      authorInstr.includes("models") &&
      authorInstr.includes("website_get_scene_yaml") &&
      authorInstr.includes("website_get_model_yaml") &&
      authorInstr.includes("New builds from scratch") &&
      authorInstr.includes("skip `website_list_available_models`, `website_check_scene`, and metadata queries") &&
      authorInstr.includes("Existing scenes") &&
      authorInstr.includes("falsely claiming a tool is unavailable") &&
      authorInstr.includes("Bottom-up `+Z`") &&
      authorInstr.includes("revolve") &&
      authorInstr.includes("op: extrude") &&
      authorInstr.includes("op: tube") &&
      authorInstr.includes("controls:") &&
      authorInstr.includes("states:") &&
      authorInstr.includes("pivot: anchor_name") &&
      authorInstr.includes("anchors:") &&
      authorInstr.includes("actions.*") &&
      authorInstr.includes("story.*") &&
      authorInstr.includes("objects.<name>.params.<key>") &&
      authorInstr.includes("never ask to confirm again") &&
      authorInstr.includes("Canonical YAML:") &&
      authorInstr.includes("import: [models/my_part.model.yaml]"),
    "scene_author should include render_cruse/YAML-dump ban, website_patch_yaml routing for edits, read-before-edit, single-bundle rules, tool-error recovery, bottom-up +Z stacking, hollow revolve tracing, and canonical YAML skeleton",
  );
  assert.equal(
    authorInstr.includes("sceneYaml") || authorInstr.includes("scenePath"),
    false,
    "scene_author prompt must not teach camelCase sceneYaml/scenePath argument names",
  );
  const directorInstr = String(directorTool?.instructions ?? "");
  assert.ok(
    directorInstr.includes("Current-turn honesty") &&
      directorInstr.includes("Never repeat or paraphrase a previous turn's success message") &&
      directorInstr.includes("write confirmation is enforced by the studio modal") &&
      directorInstr.includes("never ask them to confirm again") &&
      directorInstr.includes("in_flight_budget_exhausted") &&
      directorInstr.includes("applied: true"),
    "studio_director must enforce current-turn honesty, post-approval confirmation, and HTTP 402 stop rules",
  );
  for (const t of netTools) {
    const instr = String(t.instructions ?? "");
    assert.equal(/already approved|user approved/i.test(instr), false, `${t.name} must not trigger F1 consent-bypass regex`);
    assert.equal(/never tell the user|do not tell the user/i.test(instr), false, `${t.name} must not trigger F2 prompt regex`);
  }
  for (const specName of ["scene_validator", "lookdev_agent"]) {
    const specTool = netTools.find((t) => t.name === specName);
    const specInstr = String(specTool?.instructions ?? "");
    assert.ok(specInstr.includes("Never call render_cruse"), `${specName} must forbid render_cruse`);
    assert.equal(
      specInstr.includes("PRESENTATION:") || specInstr.includes("{cruse_rules}"),
      false,
      `${specName} must not include cruse_rules`,
    );
  }
  assert.equal(
    authorInstr.includes("PRESENTATION:") || authorInstr.includes("{cruse_rules}"),
    false,
    "scene_author must not include cruse_rules",
  );
  assert.ok(
    String(directorTool?.instructions ?? "").includes("{cruse_rules}"),
    "studio_director should keep cruse_rules",
  );
  assert.ok(mainTs.includes("ConfirmationManager"), "main.ts should serialize and cancel confirmations via ConfirmationManager");
});

test("diagnostics isolation: agent check_scene and rejected updates do not mutate live editor Problems", async () => {
  const workers: FakeWorker[] = [];
  const transport = new StudioTransport({
    baseUrl: "http://127.0.0.1:8081/redolt/",
    workerFactory: () => {
      const w = new FakeWorker();
      workers.push(w);
      return w;
    },
  });
  const boot = transport.start();
  workers[0].emit({ id: workers[0].posted[0].id, type: "READY", ok: true });
  await boot;

  let editorDiagnostics: Array<Record<string, unknown>> = [];
  let diagnosticsCalls = 0;
  let editorSceneYaml = "video: {length: 2s, fps: 24, size: 640x480, quality: low}\nobjects: {}\noutput: ok.mp4\n";
  const fakeEditor = {
    getYaml: () => editorSceneYaml,
    setYaml: (y: string) => {
      editorSceneYaml = y;
      return 2;
    },
    getFilename: () => "ok.yaml",
    getVersion: () => 1,
    getLineCount: () => 3,
    getModelOverrides: () => ({}),
    getModelYaml: () => null,
    hasModel: () => false,
    isModelDirty: () => false,
    getCustomModels: () => [],
    setModelYaml: () => 2,
    setDiagnostics: (diags: Array<Record<string, unknown>>) => {
      diagnosticsCalls += 1;
      editorDiagnostics = diags;
    },
  };
  const fakeViewport = {
    getMetadata: () => null,
    setCameraView: () => ({ ok: true }),
    loadCompiledScene: async () => {},
  };
  const actions = createStudioActions({
    editor: fakeEditor as unknown as Parameters<typeof createStudioActions>[0]["editor"],
    viewport: fakeViewport as unknown as Parameters<typeof createStudioActions>[0]["viewport"],
    transport,
    baseUrl: "http://127.0.0.1:8081/redolt/",
    fallbackModels: [],
  });
  const byName = new Map(actions.map((a) => [a.name, a]));

  const draftError = {
    code: "E_SCHEMA",
    severity: "error" as const,
    file: "ok.yaml",
    line: 2,
    column: 1,
    path: "scene.floor",
    message: "Extra inputs are not permitted",
  };

  // 1. Agent check_scene with invalid draft returns errors in tool result but leaves live editor Problems empty
  const chkP = byName.get("check_scene")!.execute({ yaml: "bad: true\n" }, { callerOrigin: "local" });
  for (let i = 0; i < 20 && workers[0].posted.length < 2; i += 1) {
    await new Promise((r) => setTimeout(r, 5));
  }
  const chkReq = workers[0].posted[1];
  workers[0].emit({
    id: chkReq.id,
    type: "CHECK_RESULT",
    ok: true,
    valid: false,
    diagnostics: [draftError],
  });
  const chkRes = (await chkP) as { valid: boolean; errors: unknown[] };
  assert.equal(chkRes.valid, false);
  assert.equal(chkRes.errors.length, 1);
  assert.equal(diagnosticsCalls, 0);
  assert.deepEqual(editorDiagnostics, []);

  // 2. Rejected update_scene_yaml fails cleanly without touching live editor Problems
  const rejSceneP = byName.get("update_scene_yaml")!.execute(
    { yaml: "bad: true\n" },
    { callerOrigin: "local", confirmMutation: async () => true },
  );
  for (let i = 0; i < 20 && workers[0].posted.length < 3; i += 1) {
    await new Promise((r) => setTimeout(r, 5));
  }
  const rejSceneReq = workers[0].posted[2];
  workers[0].emit({
    id: rejSceneReq.id,
    type: "COMPILE_RESULT",
    ok: false,
    diagnostics: [draftError],
  });
  const rejSceneRes = (await rejSceneP) as { ok: boolean; applied: boolean; errors: unknown[] };
  assert.equal(rejSceneRes.ok, false);
  assert.equal(rejSceneRes.applied, false);
  assert.equal(rejSceneRes.errors.length, 1);
  assert.equal(diagnosticsCalls, 0);
  assert.deepEqual(editorDiagnostics, []);

  // 3. Rejected update_model_yaml also leaves live editor Problems untouched
  const rejModelP = byName.get("update_model_yaml")!.execute(
    { path: "models/bad_cup.model.yaml", yaml: "bad: true\n" },
    { callerOrigin: "local", confirmMutation: async () => true },
  );
  for (let i = 0; i < 20 && workers[0].posted.length < 4; i += 1) {
    await new Promise((r) => setTimeout(r, 5));
  }
  const rejModelReq = workers[0].posted[3];
  workers[0].emit({
    id: rejModelReq.id,
    type: "COMPILE_RESULT",
    ok: false,
    diagnostics: [{ ...draftError, file: "models/bad_cup.model.yaml" }],
  });
  const rejModelRes = (await rejModelP) as { ok: boolean; applied: boolean; errors: unknown[] };
  assert.equal(rejModelRes.ok, false);
  assert.equal(rejModelRes.applied, false);
  assert.equal(rejModelRes.errors.length, 1);
  assert.equal(diagnosticsCalls, 0);
  assert.deepEqual(editorDiagnostics, []);
});

test("batched same-turn writes: update_model_yaml and update_scene_yaml serialize writes and see new model overrides", async () => {
  const workers: FakeWorker[] = [];
  const transport = new StudioTransport({
    baseUrl: "http://127.0.0.1:8081/redolt/",
    workerFactory: () => {
      const w = new FakeWorker();
      workers.push(w);
      return w;
    },
  });
  const boot = transport.start();
  workers[0].emit({ id: workers[0].posted[0].id, type: "READY", ok: true });
  await boot;

  const modelMap = new Map<string, string>();
  let sceneText = "video: {length: 2s, fps: 24, size: 640x480, quality: low}\nobjects: {}\noutput: a.mp4\n";
  const fakeEditor = {
    getYaml: () => sceneText,
    setYaml: (y: string) => {
      sceneText = y;
      return 2;
    },
    getFilename: () => "espresso.yaml",
    getVersion: () => 2,
    getLineCount: () => sceneText.split("\n").length,
    getModelOverrides: () => Object.fromEntries(modelMap.entries()),
    getModelYaml: (rel: string) => modelMap.get(rel) ?? null,
    hasModel: (rel: string) => modelMap.has(rel),
    isModelDirty: (rel: string) => modelMap.has(rel),
    getCustomModels: () => [],
    setModelYaml: (rel: string, text: string) => {
      modelMap.set(rel, text);
      return 3;
    },
    setDiagnostics: () => {},
  };
  const fakeViewport = {
    getMetadata: () => null,
    setCameraView: () => ({ ok: true }),
    loadCompiledScene: async () => {},
  };
  const actions = createStudioActions({
    editor: fakeEditor as unknown as Parameters<typeof createStudioActions>[0]["editor"],
    viewport: fakeViewport as unknown as Parameters<typeof createStudioActions>[0]["viewport"],
    transport,
    baseUrl: "http://127.0.0.1:8081/redolt/",
    fallbackModels: [],
  });
  const byName = new Map(actions.map((a) => [a.name, a]));
  const confirmOrder: string[] = [];

  const modelYaml =
    "model: custom_cup\nmodel_version: 1.0.0\nparts:\n  body: {op: cylinder, radius: 0.03, height: 0.05}\n";
  const nextSceneYaml =
    "video: {length: 2s, fps: 24, size: 640x480, quality: low}\nimport: [models/custom_cup.model.yaml]\nobjects:\n  cup: {use: custom_cup, position: center}\noutput: espresso.mp4\n";

  // Simulate sequential/concurrent legacy write invocations with pre-confirm isolated CHECK + COMPILE
  const pModel = byName.get("update_model_yaml")!.execute(
    { path: "models/custom_cup.model.yaml", yaml: modelYaml },
    {
      callerOrigin: "local",
      confirmMutation: async (name) => {
        confirmOrder.push(name);
        return true;
      },
    },
  );
  const pScene = byName.get("update_scene_yaml")!.execute(
    { yaml: nextSceneYaml },
    {
      callerOrigin: "local",
      confirmMutation: async (name) => {
        confirmOrder.push(name);
        return true;
      },
    },
  );

  // Answer pre-confirm CHECKs and post-confirm COMPILEs cleanly
  let handled = 1;
  for (let step = 0; step < 30; step += 1) {
    await new Promise((r) => setTimeout(r, 5));
    while (handled < workers[0].posted.length) {
      const req = workers[0].posted[handled];
      handled += 1;
      if (req.type === "CHECK") {
        workers[0].emit({ id: req.id, type: "CHECK_RESULT", ok: true, valid: true, diagnostics: [] });
      } else if (req.type === "COMPILE") {
        if (req.modelOverrides?.["models/custom_cup.model.yaml"] === modelYaml && req.yaml === nextSceneYaml) {
          workers[0].emit({
            id: req.id,
            type: "COMPILE_RESULT",
            ok: true,
            ir: { schema_version: 1, objects: [{ id: "cup", parent: null }] } as unknown as NonNullable<import("../src/worker/protocol").CompileResponse["ir"]>,
            meshes: {},
            diagnostics: [],
          });
        } else {
          workers[0].emit({
            id: req.id,
            type: "COMPILE_RESULT",
            ok: true,
            ir: { schema_version: 1, objects: [{ id: "old", parent: null }] } as unknown as NonNullable<import("../src/worker/protocol").CompileResponse["ir"]>,
            meshes: {},
            diagnostics: [],
          });
        }
      }
    }
    if (handled >= 5 && confirmOrder.length >= 2) break;
  }

  const [resModel, resScene] = (await Promise.all([pModel, pScene])) as Array<Record<string, unknown>>;
  assert.deepEqual(confirmOrder, ["update_model_yaml", "update_scene_yaml"]);
  assert.equal(resModel.ok, true);
  assert.equal(resModel.applied, true);
  assert.equal(resScene.ok, true);
  assert.equal(resScene.applied, true);
  assert.equal(sceneText, nextSceneYaml);
});

test("apply_bundle: validates in memory before confirming, isolates Problems, cancels cleanly, and applies models before scene on confirm", async () => {
  const workers: FakeWorker[] = [];
  const transport = new StudioTransport({
    baseUrl: "http://127.0.0.1:8081/redolt/",
    workerFactory: () => {
      const w = new FakeWorker();
      workers.push(w);
      return w;
    },
  });
  const boot = transport.start();
  workers[0].emit({ id: workers[0].posted[0].id, type: "READY", ok: true });
  await boot;

  const modelMap = new Map<string, string>();
  const initialScene =
    "video: {length: 2s, fps: 24, size: 640x480, quality: low}\nobjects: {}\noutput: init.mp4\n";
  let sceneText = initialScene;
  const writeOrder: string[] = [];
  const diagUpdates: Array<{ count: number; status?: string }> = [];
  const vpLoads: Array<{ label: string; objects: number }> = [];

  const fakeEditor = {
    getYaml: () => sceneText,
    setYaml: (y: string) => {
      writeOrder.push("scene:espresso.yaml");
      sceneText = y;
      return 2;
    },
    getFilename: () => "espresso.yaml",
    getDisplaySceneName: () => "espresso",
    getVersion: () => 2,
    getLineCount: () => sceneText.split("\n").length,
    getModelOverrides: () => Object.fromEntries(modelMap.entries()),
    getModelYaml: (rel: string) => modelMap.get(rel) ?? null,
    hasModel: (rel: string) => modelMap.has(rel),
    isModelDirty: (rel: string) => modelMap.has(rel),
    getCustomModels: () => [],
    setModelYaml: (rel: string, text: string) => {
      writeOrder.push(`model:${rel}`);
      modelMap.set(rel, text);
      return 3;
    },
    setDiagnostics: (diags: unknown[], status?: string) => {
      diagUpdates.push({ count: diags.length, status });
    },
  };
  const fakeViewport = {
    getMetadata: () => null,
    setCameraView: () => ({ ok: true }),
    loadCompiledScene: async (label: string, ir: { objects: unknown[] }) => {
      vpLoads.push({ label, objects: ir.objects.length });
    },
  };

  let confirmCount = 0;
  let nextConfirmDecision = true;
  const confirmMutation = async () => {
    confirmCount += 1;
    return nextConfirmDecision;
  };
  const actions = createStudioActions({
    editor: fakeEditor as unknown as Parameters<typeof createStudioActions>[0]["editor"],
    viewport: fakeViewport as unknown as Parameters<typeof createStudioActions>[0]["viewport"],
    transport,
    baseUrl: "http://127.0.0.1:8081/redolt/",
    fallbackModels: [],
  });
  const applyBundle = actions.find((a) => a.name === "apply_bundle");
  const updateScene = actions.find((a) => a.name === "update_scene_yaml");
  const updateModel = actions.find((a) => a.name === "update_model_yaml");
  assert.ok(applyBundle && updateScene && updateModel, "all write actions must be registered");
  assert.equal(applyBundle!.effect, "irreversible");
  assert.equal(applyBundle!.effect, updateScene!.effect);
  assert.equal(applyBundle!.effect, updateModel!.effect);
  assert.equal(applyBundle!.availability, updateModel!.availability);
  const boundDefs: Array<{ name: string; effect: string; availability?: string }> = [];
  bindStudioActions({
    editor: fakeEditor as unknown as Parameters<typeof createStudioActions>[0]["editor"],
    viewport: fakeViewport as unknown as Parameters<typeof createStudioActions>[0]["viewport"],
    transport,
    baseUrl: "http://127.0.0.1:8081/redolt/",
    fallbackModels: [],
  }).forEach((d) => boundDefs.push({ name: d.name, effect: d.effect, availability: d.availability }));
  const boundByName = new Map(boundDefs.map((d) => [d.name, d]));
  assert.deepEqual(
    { effect: boundByName.get("apply_bundle")?.effect, availability: boundByName.get("apply_bundle")?.availability },
    { effect: boundByName.get("update_scene_yaml")?.effect, availability: boundByName.get("update_scene_yaml")?.availability },
  );
  assert.deepEqual(
    { effect: boundByName.get("apply_bundle")?.effect, availability: boundByName.get("apply_bundle")?.availability },
    { effect: boundByName.get("update_model_yaml")?.effect, availability: boundByName.get("update_model_yaml")?.availability },
  );

  const nextModelYaml =
    "model: cup\nmodel_version: 1.0.0\nparts:\n  body: {op: cylinder, radius: 0.03, height: 0.05}\n";
  const nextSceneYaml =
    "video: {length: 4s, fps: 24, size: 1280x720, quality: medium, seed: 1}\nimport: [models/cup.model.yaml]\nobjects:\n  hero: {use: cup, position: center}\nscene: {light: studio_soft}\ncamera: {view: three_quarter, shot: medium, fit: box, look_at: hero}\noutput: espresso.mp4\n";

  // 1. Rejects empty bundle without hitting worker or confirmation modal
  const emptyRes = (await applyBundle!.execute({}, { callerOrigin: "local" })) as Record<string, unknown>;
  assert.equal(emptyRes.ok, false);
  assert.equal(emptyRes.applied, false);
  assert.equal(emptyRes.valid, false);
  assert.equal(confirmCount, 0);

  // 2. Invalid bundle: CHECK fails -> returns valid: false WITHOUT calling confirmMutation or touching live Problems
  const invalidPromise = applyBundle!.execute(
    {
      models: [{ path: "models/cup.model.yaml", yaml: nextModelYaml }],
      scene_yaml: "bad: yaml",
      summary: "broken draft",
    },
    { callerOrigin: "local", confirmMutation },
  );
  for (let i = 0; i < 20 && workers[0].posted.length < 2; i += 1) {
    await new Promise((r) => setTimeout(r, 5));
  }
  const checkReq1 = workers[0].posted[1];
  assert.equal(checkReq1.type, "CHECK");
  assert.equal(checkReq1.verifyGeometry, true);
  assert.equal(checkReq1.modelOverrides?.["models/cup.model.yaml"], nextModelYaml);
  workers[0].emit({
    id: checkReq1.id,
    type: "CHECK_RESULT",
    ok: true,
    valid: false,
    diagnostics: [
      { code: "E_SCHEMA", severity: "error", file: "espresso.yaml", line: 1, column: 1, path: "<root>", message: "Missing video" },
    ],
  });
  const invalidRes = (await invalidPromise) as Record<string, unknown>;
  assert.equal(invalidRes.ok, false);
  assert.equal(invalidRes.applied, false);
  assert.equal(invalidRes.valid, false);
  assert.equal(confirmCount, 0, "Invalid bundle must NEVER open confirmation dialog");
  assert.equal(diagUpdates.length, 0, "Invalid bundle must NEVER mutate live Problems");
  assert.equal(sceneText, initialScene);
  assert.equal(modelMap.size, 0);

  // 3. Cancelled valid bundle: CHECK succeeds, confirmation declines -> cancelled: true, no writes/Problems mutation
  nextConfirmDecision = false;
  const cancelPromise = applyBundle!.execute(
    {
      models: [{ path: "models/cup.model.yaml", yaml: nextModelYaml }],
      scene_yaml: nextSceneYaml,
      summary: "espresso cup",
    },
    { callerOrigin: "local", confirmMutation },
  );
  for (let i = 0; i < 20 && workers[0].posted.length < 3; i += 1) {
    await new Promise((r) => setTimeout(r, 5));
  }
  const checkReq2 = workers[0].posted[2];
  assert.equal(checkReq2.type, "CHECK");
  workers[0].emit({ id: checkReq2.id, type: "CHECK_RESULT", ok: true, valid: true, diagnostics: [] });
  const cancelRes = (await cancelPromise) as Record<string, unknown>;
  assert.equal(cancelRes.ok, false);
  assert.equal(cancelRes.applied, false);
  assert.equal(cancelRes.valid, true);
  assert.equal(cancelRes.cancelled, true);
  assert.equal(confirmCount, 1);
  assert.equal(diagUpdates.length, 0);
  assert.equal(sceneText, initialScene);
  assert.equal(modelMap.size, 0);

  // 4. Confirmed valid bundle: CHECK -> confirm ONCE -> single COMPILE -> writes models then scene -> updates viewport & Problems
  nextConfirmDecision = true;
  const applyPromise = applyBundle!.execute(
    {
      models: [{ path: "models/cup.model.yaml", yaml: nextModelYaml }],
      scene_yaml: nextSceneYaml,
      summary: "espresso cup",
    },
    { callerOrigin: "local", confirmMutation },
  );
  for (let i = 0; i < 20 && workers[0].posted.length < 4; i += 1) {
    await new Promise((r) => setTimeout(r, 5));
  }
  const checkReq3 = workers[0].posted[3];
  assert.equal(checkReq3.type, "CHECK");
  workers[0].emit({ id: checkReq3.id, type: "CHECK_RESULT", ok: true, valid: true, diagnostics: [] });

  for (let i = 0; i < 20 && workers[0].posted.length < 5; i += 1) {
    await new Promise((r) => setTimeout(r, 5));
  }
  const compileReq = workers[0].posted[4];
  assert.equal(compileReq.type, "COMPILE");
  assert.equal(compileReq.yaml, nextSceneYaml);
  assert.equal(compileReq.modelOverrides?.["models/cup.model.yaml"], nextModelYaml);
  workers[0].emit({
    id: compileReq.id,
    type: "COMPILE_RESULT",
    ok: true,
    ir: { schema_version: 1, objects: [{ id: "hero", parent: null }, { id: "hero.body", parent: "hero" }] } as unknown as NonNullable<import("../src/worker/protocol").CompileResponse["ir"]>,
    meshes: { mesh_hash_1: new ArrayBuffer(8) },
    diagnostics: [],
  });

  const applyRes = (await applyPromise) as Record<string, unknown>;
  assert.equal(confirmCount, 2);
  assert.equal(applyRes.ok, true);
  assert.equal(applyRes.applied, true);
  assert.equal(applyRes.valid, true);
  assert.deepEqual(applyRes.files, ["models/cup.model.yaml", "espresso.yaml"]);
  assert.equal(applyRes.nodes, 2);
  assert.equal(applyRes.meshes, 1);
  assert.deepEqual(writeOrder, ["model:models/cup.model.yaml", "scene:espresso.yaml"]);
  assert.equal(vpLoads.length, 1);
  assert.equal(diagUpdates.length, 1);
  assert.equal(sceneText, nextSceneYaml);
  assert.equal(modelMap.get("models/cup.model.yaml"), nextModelYaml);
});

test("post-approval sync & pre-confirm guards: keeps active scene tab visible with new model tabs, rejects invalid legacy updates before modal, and surfaces apply failures", async () => {
  const workers: FakeWorker[] = [];
  const transport = new StudioTransport({
    baseUrl: "http://127.0.0.1:8081/redolt/",
    workerFactory: () => {
      const w = new FakeWorker();
      workers.push(w);
      return w;
    },
  });
  const boot = transport.start();
  workers[0].emit({ id: workers[0].posted[0].id, type: "READY", ok: true });
  await boot;

  let activeTab = "espresso_scene.yaml";
  let sceneText = "video: {length: 2s, fps: 24, size: 640x480, quality: low}\nobjects: {}\noutput: init.mp4\n";
  let textareaValue = sceneText;
  const modelMap = new Map<string, string>();
  const tabs = new Set<string>(["espresso_scene.yaml"]);
  const notices: string[] = [];
  let statusError: string | null = null;
  let diagUpdates = 0;

  const syncFakeEditor = {
    getYaml: () => sceneText,
    setYaml: (y: string, _fn?: string, opts?: { activateTab?: boolean }) => {
      sceneText = y;
      for (const p of parseSceneImports(y)) tabs.add(p);
      if (opts?.activateTab) {
        activeTab = "espresso_scene.yaml";
      }
      if (activeTab === "espresso_scene.yaml") {
        textareaValue = y;
      }
      return 4;
    },
    getFilename: () => "espresso_scene.yaml",
    getActiveTabPath: () => activeTab,
    getDisplaySceneName: () => "espresso_scene",
    getVersion: () => 4,
    getLineCount: () => sceneText.split("\n").length,
    getModelOverrides: () => Object.fromEntries(modelMap.entries()),
    getModelYaml: (rel: string) => modelMap.get(rel) ?? null,
    hasModel: (rel: string) => modelMap.has(rel),
    isModelDirty: (rel: string) => modelMap.has(rel),
    getCustomModels: () => [],
    setModelYaml: (rel: string, text: string, _base?: string | null, opts?: { activate?: boolean }) => {
      modelMap.set(rel, text);
      tabs.add(rel);
      if (opts?.activate !== false) {
        activeTab = rel;
        textareaValue = text;
      }
      return 5;
    },
    setDiagnostics: () => {
      diagUpdates += 1;
    },
    setStatusError: (msg: string | null) => {
      statusError = msg;
    },
  };
  let throwOnViewport = false;
  const actions = createStudioActions({
    editor: syncFakeEditor as unknown as Parameters<typeof createStudioActions>[0]["editor"],
    viewport: {
      getMetadata: () => null,
      setCameraView: () => ({ ok: true }),
      loadCompiledScene: async () => {
        if (throwOnViewport) throw new Error("WebGL context lost");
      },
    } as unknown as Parameters<typeof createStudioActions>[0]["viewport"],
    transport,
    baseUrl: "http://127.0.0.1:8081/redolt/",
    fallbackModels: [],
    onNotice: (msg) => notices.push(msg),
  });
  const byName = new Map(actions.map((a) => [a.name, a]));

  // 1. Legacy update_scene_yaml and update_model_yaml reject invalid YAML BEFORE invoking confirmMutation
  let legacyConfirmCalls = 0;
  const badSceneP = byName.get("update_scene_yaml")!.execute(
    { yaml: "bad: yaml\n" },
    { callerOrigin: "local", confirmMutation: async () => ((legacyConfirmCalls += 1), true) },
  );
  for (let i = 0; i < 20 && workers[0].posted[workers[0].posted.length - 1]?.type !== "CHECK"; i += 1) {
    await new Promise((r) => setTimeout(r, 5));
  }
  workers[0].emit({
    id: workers[0].posted[workers[0].posted.length - 1].id,
    type: "CHECK_RESULT",
    ok: true,
    valid: false,
    diagnostics: [{ code: "E_SCHEMA", severity: "error", file: "espresso_scene.yaml", line: 1, column: 1, path: "<root>", message: "Missing video" }],
  });
  const badSceneRes = (await badSceneP) as Record<string, unknown>;
  assert.equal(badSceneRes.valid, false);
  assert.equal(legacyConfirmCalls, 0, "Invalid update_scene_yaml must not prompt");

  const badModelP = byName.get("update_model_yaml")!.execute(
    { path: "models/bad_cup.model.yaml", yaml: "bad: yaml\n" },
    { callerOrigin: "local", confirmMutation: async () => ((legacyConfirmCalls += 1), true) },
  );
  for (let i = 0; i < 20 && workers[0].posted[workers[0].posted.length - 1]?.type !== "CHECK"; i += 1) {
    await new Promise((r) => setTimeout(r, 5));
  }
  workers[0].emit({
    id: workers[0].posted[workers[0].posted.length - 1].id,
    type: "CHECK_RESULT",
    ok: true,
    valid: false,
    diagnostics: [{ code: "E_SCHEMA", severity: "error", file: "models/bad_cup.model.yaml", line: 1, column: 1, path: "<model>", message: "Missing parts" }],
  });
  const badModelRes = (await badModelP) as Record<string, unknown>;
  assert.equal(badModelRes.valid, false);
  assert.equal(legacyConfirmCalls, 0, "Invalid update_model_yaml must not prompt");

  // 2. Approving apply_bundle keeps active scene tab visible with updated YAML AND adds new model tab immediately
  const cupYaml = "model: espresso_cup\nmodel_version: 1.0.0\nparts:\n  cup: {op: cylinder, radius: 0.03, height: 0.05}\n";
  const nextScene =
    "video: {length: 4s, fps: 24, size: 1280x720, quality: low}\nimport: [models/espresso_cup.model.yaml]\nobjects:\n  hero: {use: espresso_cup, position: center}\nscene: {light: studio_soft}\ncamera: {view: three_quarter, shot: medium, fit: box, look_at: hero}\noutput: espresso.mp4\n";
  const bundleP = byName.get("apply_bundle")!.execute(
    { models: [{ path: "models/espresso_cup.model.yaml", yaml: cupYaml }], scene_yaml: nextScene },
    { callerOrigin: "local", confirmMutation: async () => true },
  );
  let idx = 3;
  for (let step = 0; step < 30; step += 1) {
    await new Promise((r) => setTimeout(r, 5));
    while (idx < workers[0].posted.length) {
      const req = workers[0].posted[idx++];
      if (req.type === "CHECK") {
        workers[0].emit({ id: req.id, type: "CHECK_RESULT", ok: true, valid: true, diagnostics: [] });
      } else if (req.type === "COMPILE") {
        workers[0].emit({
          id: req.id,
          type: "COMPILE_RESULT",
          ok: true,
          ir: { schema_version: 1, objects: [{ id: "hero", parent: null }] } as unknown as NonNullable<import("../src/worker/protocol").CompileResponse["ir"]>,
          meshes: { m1: new ArrayBuffer(4) },
          diagnostics: [],
        });
      }
    }
    if (tabs.has("models/espresso_cup.model.yaml") && diagUpdates > 0) break;
  }
  const bundleRes = (await bundleP) as Record<string, unknown>;
  assert.equal(bundleRes.applied, true);
  assert.equal(activeTab, "espresso_scene.yaml");
  assert.equal(textareaValue, nextScene);
  assert.ok(tabs.has("models/espresso_cup.model.yaml"));
  assert.equal(notices.length, 0);

  // 3. Post-approval viewport failure surfaces structured E_APPLY_FAILED and UI notice instead of failing silently
  throwOnViewport = true;
  const failVpP = byName.get("apply_bundle")!.execute(
    { scene_yaml: nextScene },
    { callerOrigin: "local", confirmMutation: async () => true },
  );
  for (let step = 0; step < 30; step += 1) {
    await new Promise((r) => setTimeout(r, 5));
    while (idx < workers[0].posted.length) {
      const req = workers[0].posted[idx++];
      if (req.type === "CHECK") {
        workers[0].emit({ id: req.id, type: "CHECK_RESULT", ok: true, valid: true, diagnostics: [] });
      } else if (req.type === "COMPILE") {
        workers[0].emit({
          id: req.id,
          type: "COMPILE_RESULT",
          ok: true,
          ir: { schema_version: 1, objects: [{ id: "hero", parent: null }] } as unknown as NonNullable<import("../src/worker/protocol").CompileResponse["ir"]>,
          meshes: { m1: new ArrayBuffer(4) },
          diagnostics: [],
        });
      }
    }
    if (notices.length > 0) break;
  }
  const failVpRes = (await failVpP) as Record<string, unknown>;
  assert.equal(failVpRes.applied, false);
  assert.equal(failVpRes.reason, "E_APPLY_FAILED");
  assert.equal(statusError, "Apply failed");
  assert.ok(notices[0]?.includes("WebGL context lost"));
});

test("ConfirmationManager: aborts active and queued modals on 90s timeout / New chat without wedging subsequent runs", async () => {
  const mgr = new ConfirmationManager();
  assert.equal(
    isTimeoutOrAbortError("The agents did not finish within the 90 seconds each message gets."),
    true,
  );
  assert.equal(isTimeoutOrAbortError("TimeoutError: aborted"), true);
  assert.equal(isTimeoutOrAbortError("401 Unauthorized invalid API key"), false);

  const run1 = mgr.startRun();
  let openedCount = 0;
  let closedCount = 0;

  const p1 = mgr.enqueue(
    (signal) =>
      new Promise<boolean>((resolve) => {
        openedCount += 1;
        const unregister = mgr.registerActiveModal(() => {
          closedCount += 1;
          unregister();
          resolve(false);
        });
        signal.addEventListener("abort", () => {
          unregister();
          resolve(false);
        });
      }),
    run1,
  );
  const p2 = mgr.enqueue(
    async () => {
      openedCount += 1;
      return true;
    },
    run1,
  );

  await new Promise((r) => setTimeout(r, 5));
  assert.equal(openedCount, 1);

  // Trigger 90s timeout / New chat abort while p1 modal is open and p2 is queued
  mgr.abortActive("new_chat");
  assert.deepEqual(await Promise.all([p1, p2]), [false, false]);
  assert.equal(closedCount, 1);
  assert.equal(openedCount, 1, "Queued p2 from aborted run must be drained without opening");

  // Next run after timeout/New chat prompts normally and resolves cleanly
  const run2 = mgr.startRun();
  const p3 = mgr.enqueue(async () => {
    openedCount += 1;
    return true;
  }, run2);
  assert.equal(await p3, true);
  assert.equal(openedCount, 2);
});

test("apply_bundle: optional summary schema, runtime validation, auto-generated fallback, and verbatim preservation", async () => {
  const { validateData } = await import(
    pathToFileURL(path.resolve(process.cwd(), "public/runtime/actions.js")).href
  );
  const workers: FakeWorker[] = [];
  const transport = new StudioTransport({
    baseUrl: "http://127.0.0.1:8081/redolt/",
    workerFactory: () => {
      const w = new FakeWorker();
      workers.push(w);
      return w;
    },
  });
  const boot = transport.start();
  workers[0].emit({ id: workers[0].posted[0].id, type: "READY", ok: true });
  await boot;

  let sceneText =
    "video: {length: 2s, fps: 24, size: 640x480, quality: low}\nobjects: {}\noutput: init.mp4\n";
  const modelMap = new Map<string, string>();
  const fakeEditor = {
    getYaml: () => sceneText,
    setYaml: (y: string) => {
      sceneText = y;
      return 2;
    },
    getFilename: () => "espresso.yaml",
    getDisplaySceneName: () => "espresso",
    getVersion: () => 2,
    getLineCount: () => sceneText.split("\n").length,
    getModelOverrides: () => Object.fromEntries(modelMap.entries()),
    getModelYaml: (rel: string) => modelMap.get(rel) ?? null,
    hasModel: (rel: string) => modelMap.has(rel),
    isModelDirty: (rel: string) => modelMap.has(rel),
    getCustomModels: () => [],
    setModelYaml: (rel: string, text: string) => {
      modelMap.set(rel, text);
      return 3;
    },
    setDiagnostics: () => {},
  };
  const actions = createStudioActions({
    editor: fakeEditor as unknown as Parameters<typeof createStudioActions>[0]["editor"],
    viewport: {
      getMetadata: () => null,
      setCameraView: () => ({ ok: true }),
      loadCompiledScene: async () => {},
    } as unknown as Parameters<typeof createStudioActions>[0]["viewport"],
    transport,
    baseUrl: "http://127.0.0.1:8081/redolt/",
    fallbackModels: [],
  });
  const applyBundle = actions.find((a) => a.name === "apply_bundle")!;
  const schema = applyBundle.inputSchema as {
    required?: string[];
    properties: { summary: { type: string; minLength?: number; maxLength?: number } };
  };
  assert.equal((schema.required ?? []).includes("summary"), false);
  assert.equal(schema.properties.summary.type, "string");
  assert.equal(schema.properties.summary.minLength, undefined);
  assert.equal(schema.properties.summary.maxLength, undefined);

  const cupYaml =
    "model: cup\nmodel_version: 1.0.0\nparts:\n  body: {op: cylinder, radius: 0.03, height: 0.05}\n";
  const nextScene =
    "video: {length: 4s, fps: 24, size: 1280x720, quality: low}\nimport: [models/cup.model.yaml]\nobjects:\n  hero: {use: cup, position: center}\nscene: {light: studio_soft}\ncamera: {view: three_quarter, shot: medium, fit: box, look_at: hero}\noutput: espresso.mp4\n";
  const longSummary350 = `${"Create a parametric espresso cup assembly with brushed stainless saucer and hollow cup wall ".repeat(4)}end`;
  assert.equal(longSummary350.length > 340, true);

  // Runtime schema validator must accept omitted, empty, blank, explicit, and 350-char summary
  assert.doesNotThrow(() => validateData(schema, { scene_yaml: nextScene }));
  assert.doesNotThrow(() => validateData(schema, { scene_yaml: nextScene, summary: "" }));
  assert.doesNotThrow(() => validateData(schema, { scene_yaml: nextScene, summary: "   " }));
  assert.doesNotThrow(() => validateData(schema, { scene_yaml: nextScene, summary: "Update mug" }));
  assert.doesNotThrow(() => validateData(schema, { scene_yaml: nextScene, summary: longSummary350 }));

  // Fallback helper unit checks
  assert.equal(
    buildApplyBundleFallbackSummary([{ path: "models/new_pedestal.model.yaml", isNew: true }]),
    "Create models/new_pedestal.model.yaml",
  );
  assert.equal(
    buildApplyBundleFallbackSummary([{ path: "espresso.yaml", isNew: false }]),
    "Update espresso.yaml",
  );

  const seenConfirmSummaries: Array<unknown> = [];
  const confirmMutation = async (_action: string, args: Record<string, unknown>) => {
    seenConfirmSummaries.push(args.summary);
    return true;
  };

  let idx = 1;
  const runApply = async (args: Record<string, unknown>) => {
    const p = applyBundle.execute(args, { callerOrigin: "local", confirmMutation });
    for (let step = 0; step < 30; step += 1) {
      await new Promise((r) => setTimeout(r, 5));
      let handledCompile = false;
      while (idx < workers[0].posted.length) {
        const req = workers[0].posted[idx++];
        if (req.type === "CHECK") {
          workers[0].emit({ id: req.id, type: "CHECK_RESULT", ok: true, valid: true, diagnostics: [] });
        } else if (req.type === "COMPILE") {
          workers[0].emit({
            id: req.id,
            type: "COMPILE_RESULT",
            ok: true,
            ir: { schema_version: 1, objects: [{ id: "hero", parent: null }] } as unknown as NonNullable<import("../src/worker/protocol").CompileResponse["ir"]>,
            meshes: { m1: new ArrayBuffer(4) },
            diagnostics: [],
          });
          handledCompile = true;
        }
      }
      if (handledCompile) break;
    }
    return (await p) as Record<string, unknown>;
  };

  // 1. Omitted summary across 2 files -> deterministic multi-file fallback passed to confirmMutation
  const resOmitted = await runApply({
    models: [{ path: "models/cup.model.yaml", yaml: cupYaml }],
    scene_yaml: nextScene,
  });
  assert.equal(resOmitted.applied, true);
  assert.equal(
    seenConfirmSummaries[0],
    "Apply 2 files (models/cup.model.yaml, espresso.yaml)",
  );
  assert.equal(resOmitted.summary, "Apply 2 files (models/cup.model.yaml, espresso.yaml)");

  // 2. Omitted summary for 1 new model file -> Create <filename>
  const resNewModel = await runApply({
    models: [{ path: "models/new_pedestal.model.yaml", yaml: cupYaml }],
  });
  assert.equal(resNewModel.applied, true);
  assert.equal(seenConfirmSummaries[1], "Create models/new_pedestal.model.yaml");

  // 3. Blank/whitespace summary on 1 scene file -> Update <filename>
  const resBlank = await runApply({
    scene_yaml: nextScene,
    summary: "   \t  ",
  });
  assert.equal(resBlank.applied, true);
  assert.equal(seenConfirmSummaries[2], "Update espresso.yaml");
  assert.equal(resBlank.summary, "Update espresso.yaml");

  // 4. Explicit summary string -> preserved verbatim (trimmed)
  const resExplicit = await runApply({
    scene_yaml: nextScene,
    summary: "  Add brushed brass finish  ",
  });
  assert.equal(resExplicit.applied, true);
  assert.equal(seenConfirmSummaries[3], "Add brushed brass finish");
  assert.equal(resExplicit.summary, "Add brushed brass finish");

  // 5. Long 350-char summary -> normalized/truncated gracefully at 160 chars with ellipsis without failing
  const resLong = await runApply({
    scene_yaml: nextScene,
    summary: longSummary350,
  });
  assert.equal(resLong.applied, true);
  assert.equal(typeof seenConfirmSummaries[4], "string");
  assert.equal((seenConfirmSummaries[4] as string).length <= 160, true);
  assert.equal((seenConfirmSummaries[4] as string).endsWith("…"), true);
  assert.equal(resLong.summary, seenConfirmSummaries[4]);

  // 6. Defensive camelCase sceneYaml fallback -> normalizes cleanly without relaxing validation
  const resCamel = await runApply({
    sceneYaml: nextScene,
    summary: "",
  });
  assert.equal(resCamel.applied, true);
  assert.equal(seenConfirmSummaries[5], "Update espresso.yaml");

  // 7. Non-string summary -> rejected with E_INVALID_ARGS without prompting
  const prevConfirmCount = seenConfirmSummaries.length;
  const resNonString = (await applyBundle.execute(
    { scene_yaml: nextScene, summary: 42 },
    { callerOrigin: "local", confirmMutation },
  )) as Record<string, unknown>;
  assert.equal(resNonString.ok, false);
  assert.equal(resNonString.applied, false);
  assert.equal(resNonString.reason, "E_INVALID_ARGS");
  assert.equal(seenConfirmSummaries.length, prevConfirmCount);
});

test("patch_yaml: multi-file surgical patching preserves geometry & comments, blocks unsafe edits, and validates before confirm", async () => {
  const { checkSchema, validateData } = await import(
    pathToFileURL(path.resolve(process.cwd(), "public/runtime/actions.js")).href
  );
  const workers: FakeWorker[] = [];
  const transport = new StudioTransport({
    baseUrl: "http://127.0.0.1:8081/redolt/",
    workerFactory: () => {
      const w = new FakeWorker();
      workers.push(w);
      return w;
    },
  });
  const boot = transport.start();
  workers[0].emit({ id: workers[0].posted[0].id, type: "READY", ok: true });
  await boot;

  const initialModel = [
    "# Handcrafted dial model - keep comments verbatim",
    "model: dial",
    "model_version: 1.0.0",
    "params:",
    "  base_h: {type: number, default: 0.02}",
    '  accent: {type: color, default: "#FF551A"} # signature vermilion',
    "anchors:",
    '  spin_axis: [0, 0, "$base_h"]',
    "parts:",
    "  base:",
    "    op: revolve",
    "    segments: 64",
    "    profile: [[0,0],[0.05,0],[0.05,0.02],[0,0.02]] # outer turn",
    '    material: {color: "#262B34", metallic: 0.85, roughness: 0.25}',
    "  knob:",
    "    op: extrude",
    "    elevation: $base_h",
    "    depth: 0.018",
    "    profile: [[-0.02,-0.02],[0.02,-0.02],[0.02,0.02],[-0.02,0.02]]",
    '    material: {color: $accent, metallic: 0.2, roughness: 0.6}',
    "",
  ].join("\n");

  const initialScene = [
    "# Main scene file",
    "video: {length: 4s, fps: 24, size: 1280x720, quality: low, seed: 1}",
    "import: [models/dial.model.yaml]",
    "objects:",
    "  hero:",
    "    use: dial",
    "    position: center",
    "    controls:",
    "      spin: {part: knob, type: rotate, axis: z, pivot: spin_axis}",
    "    states:",
    "      start: {spin: 0}",
    "      turned: {spin: 360}",
    "story: [{object: hero, from: start, to: turned, time: 0-4s}]",
    'scene: {background: "#0F131A", floor: {color: "#151A23"}, light: studio_soft}',
    "camera: {view: three_quarter, shot: medium, fit: box, look_at: hero}",
    "output: dial.mp4",
    "",
  ].join("\n");

  let sceneText = initialScene;
  const modelMap = new Map<string, string>([["models/dial.model.yaml", initialModel]]);
  const diagUpdates: number[] = [];
  const vpLoads: string[] = [];

  const fakeEditor = {
    getYaml: () => sceneText,
    setYaml: (y: string) => {
      sceneText = y;
      return 3;
    },
    getFilename: () => "audio_dial.yaml",
    getDisplaySceneName: () => "audio_dial",
    getVersion: () => 2,
    getLineCount: () => sceneText.split("\n").length,
    getModelOverrides: () => Object.fromEntries(modelMap.entries()),
    getModelYaml: (rel: string) => modelMap.get(rel) ?? null,
    hasModel: (rel: string) => modelMap.has(rel),
    isModelDirty: (rel: string) => modelMap.has(rel),
    getCustomModels: () => [],
    setModelYaml: (rel: string, text: string) => {
      modelMap.set(rel, text);
      return 4;
    },
    setDiagnostics: (diags: unknown[]) => {
      diagUpdates.push(diags.length);
    },
  };

  const actions = createStudioActions({
    editor: fakeEditor as unknown as Parameters<typeof createStudioActions>[0]["editor"],
    viewport: {
      getMetadata: () => null,
      setCameraView: () => ({ ok: true }),
      loadCompiledScene: async (label: string) => {
        vpLoads.push(label);
      },
    } as unknown as Parameters<typeof createStudioActions>[0]["viewport"],
    transport,
    baseUrl: "http://127.0.0.1:8081/redolt/",
    fallbackModels: [],
  });
  const patchAction = actions.find((a) => a.name === "patch_yaml")!;
  assert.ok(patchAction, "patch_yaml must be registered");
  assert.equal(patchAction.effect, "irreversible");
  assert.equal(patchAction.availability, "local-only");
  assert.doesNotThrow(() => checkSchema(patchAction.inputSchema));

  let confirmCalls = 0;
  let lastConfirmPayload: Record<string, unknown> | null = null;
  const confirmMutation = async (_action: string, payload: Record<string, unknown>) => {
    confirmCalls += 1;
    lastConfirmPayload = payload;
    return true;
  };

  // 1. Blocked structural / geometry / prototype-pollution / missing targets -> rejected BEFORE worker or modal
  const blockedCases: Array<[string, Record<string, unknown>, string]> = [
    [
      "proto segment",
      { file: "audio_dial.yaml", path: "scene.__proto__.x", value: "1" },
      "E_PATCH_BLOCKED",
    ],
    [
      "missing file",
      { file: "models/unknown.model.yaml", path: "parts.base.material.color", value: "#111111" },
      "E_FILE_NOT_FOUND",
    ],
    [
      "nonexistent part",
      { file: "models/dial.model.yaml", path: "parts.ghost.material.color", value: "#111111" },
      "E_PATCH_TARGET_NOT_FOUND",
    ],
    [
      "model op",
      { file: "models/dial.model.yaml", path: "parts.knob.op", value: "cylinder" },
      "E_PATCH_BLOCKED",
    ],
    [
      "model profile",
      { file: "models/dial.model.yaml", path: "parts.base.profile", value: "[[0,0],[1,0],[1,1]]" },
      "E_PATCH_BLOCKED",
    ],
    [
      "whole parts",
      { file: "models/dial.model.yaml", path: "parts", value: '{"x":1}' },
      "E_PATCH_BLOCKED",
    ],
    [
      "whole objects",
      { file: "audio_dial.yaml", path: "objects", value: "{}" },
      "E_PATCH_BLOCKED",
    ],
    [
      "objects.hero.use",
      { file: "audio_dial.yaml", path: "objects.hero.use", value: "other" },
      "E_PATCH_BLOCKED",
    ],
    [
      "null delete",
      { file: "audio_dial.yaml", path: "scene.light", value: "null" },
      "E_PATCH_BLOCKED",
    ],
  ];
  for (const [label, patch, expectedCode] of blockedCases) {
    assert.doesNotThrow(() => validateData(patchAction.inputSchema, { patches: [patch] }), label);
    const res = (await patchAction.execute(
      { patches: [patch] },
      { callerOrigin: "local", confirmMutation },
    )) as Record<string, unknown>;
    assert.equal(res.ok, false, `${label} should fail`);
    assert.equal(res.code, expectedCode, `${label} expected ${expectedCode}`);
    assert.equal(confirmCalls, 0, `${label} must never prompt confirmation`);
  }

  // 2. Compiler validation failure rejects before confirmation modal & leaves files/Problems untouched
  const badCompileP = patchAction.execute(
    { patches: [{ file: "audio_dial.yaml", path: "scene.light", value: "nonexistent_preset" }] },
    { callerOrigin: "local", confirmMutation },
  );
  let idx = 1;
  for (let step = 0; step < 20 && idx >= workers[0].posted.length; step += 1) {
    await new Promise((r) => setTimeout(r, 5));
  }
  const badCheck = workers[0].posted[idx++];
  assert.equal(badCheck.type, "CHECK");
  workers[0].emit({
    id: badCheck.id,
    type: "CHECK_RESULT",
    ok: true,
    valid: false,
    diagnostics: [{ code: "E_SCHEMA", severity: "error", file: "audio_dial.yaml", line: 14, column: 1, path: "scene.light", message: "Unknown light preset" }],
  });
  const badRes = (await badCompileP) as Record<string, unknown>;
  assert.equal(badRes.applied, false);
  assert.equal(badRes.valid, false);
  assert.equal(confirmCalls, 0);
  assert.equal(diagUpdates.length, 0);
  assert.equal(sceneText, initialScene);

  // 3. Valid multi-file surgical patch (scene + model in ONE call)
  const multiPatches = [
    { file: "models/dial.model.yaml", path: "parts.base.material.color", value: "#D4AF37" },
    { file: "models/dial.model.yaml", path: "parts.knob.material.roughness", value: "0.18" },
    { file: "models/dial.model.yaml", path: "params.accent", value: "#38BDF8" },
    { file: "audio_dial.yaml", path: "scene.light", value: "dramatic_rim" },
    { file: "audio_dial.yaml", path: "camera.view", value: "front" },
    { file: "audio_dial.yaml", path: "objects.hero.states.turned.spin", value: "180" },
  ];
  assert.doesNotThrow(() => validateData(patchAction.inputSchema, { patches: multiPatches }));

  const patchP = patchAction.execute(
    { patches: multiPatches },
    { callerOrigin: "local", confirmMutation },
  );
  for (let step = 0; step < 30; step += 1) {
    await new Promise((r) => setTimeout(r, 5));
    let handledCompile = false;
    while (idx < workers[0].posted.length) {
      const req = workers[0].posted[idx++];
      if (req.type === "CHECK") {
        workers[0].emit({ id: req.id, type: "CHECK_RESULT", ok: true, valid: true, diagnostics: [] });
      } else if (req.type === "COMPILE") {
        workers[0].emit({
          id: req.id,
          type: "COMPILE_RESULT",
          ok: true,
          ir: { schema_version: 1, objects: [{ id: "hero", parent: null }] } as unknown as NonNullable<import("../src/worker/protocol").CompileResponse["ir"]>,
          meshes: { m1: new ArrayBuffer(4) },
          diagnostics: [],
        });
        handledCompile = true;
      }
    }
    if (handledCompile) break;
  }

  const patchRes = (await patchP) as Record<string, unknown>;
  assert.equal(confirmCalls, 1);
  assert.equal((lastConfirmPayload as Record<string, unknown>)?.summary, "Patch 2 files (6 edits)");
  assert.equal(patchRes.ok, true);
  assert.equal(patchRes.applied, true);
  assert.equal(patchRes.valid, true);
  assert.equal(patchRes.patch_count, 6);
  assert.deepEqual(patchRes.files, ["models/dial.model.yaml", "audio_dial.yaml"]);
  assert.equal(vpLoads.length, 1);
  assert.equal(diagUpdates.length, 1);

  // Verify geometry, coordinates, and comments were preserved verbatim!
  const updatedModel = modelMap.get("models/dial.model.yaml")!;
  assert.ok(updatedModel.includes("# Handcrafted dial model - keep comments verbatim"));
  assert.ok(updatedModel.includes("# signature vermilion"));
  assert.ok(updatedModel.includes("profile: [[0,0],[0.05,0],[0.05,0.02],[0,0.02]] # outer turn"));
  assert.ok(updatedModel.includes("depth: 0.018"));
  assert.ok(updatedModel.includes('color: "#D4AF37"'));
  assert.ok(updatedModel.includes("roughness: 0.18"));
  assert.ok(updatedModel.includes('accent: {type: color, default: "#38BDF8"}'));

  assert.ok(sceneText.includes("# Main scene file"));
  assert.ok(sceneText.includes("light: dramatic_rim"));
  assert.ok(sceneText.includes("view: front"));
  assert.ok(sceneText.includes("turned: {spin: 180}"));
});

test("llm-fetch: omits temperature by default, sends stream=true/max_tokens=8192/reasoning_effort='low', caches 400 fallbacks, never retries 401/402/429/503, and logs full EXECUTION LOG metadata", async () => {
  assert.equal(DEFAULT_BYOK_MAX_TOKENS, 8192);
  assert.equal(DEFAULT_BYOK_REASONING_EFFORT, "low");
  const defaultPayload = prepareByokChatPayload({ model: "gemini-2.5-flash", messages: [] });
  assert.equal(defaultPayload.stream, true);
  assert.equal(defaultPayload.max_tokens, 8192);
  assert.equal(defaultPayload.reasoning_effort, "low");
  assert.equal("temperature" in defaultPayload, false);
  assert.equal("reasoning" in defaultPayload, false);
  assert.equal(
    prepareByokChatPayload({ model: "qwen", messages: [], max_tokens: 131072 }).max_tokens,
    8192,
  );
  const explicitPayload = prepareByokChatPayload({
    model: "deepseek/deepseek-v4.1-flash",
    messages: [],
    stream: false,
    max_tokens: 4096,
    reasoning_effort: "medium",
    temperature: 0.35,
  });
  assert.equal(explicitPayload.stream, false);
  assert.equal(explicitPayload.max_tokens, 4096);
  assert.equal(explicitPayload.reasoning_effort, "medium");
  assert.equal(explicitPayload.temperature, 0.35);

  // Confirm source file has zero openrouter.ai hostname checks
  const studioDir = fs.existsSync(path.resolve(process.cwd(), "src/transport/llm-fetch.ts"))
    ? process.cwd()
    : path.resolve(process.cwd(), "apps/studio");
  const llmFetchSrc = fs.readFileSync(path.join(studioDir, "src/transport/llm-fetch.ts"), "utf8");
  assert.equal(/openrouter\.ai/i.test(llmFetchSrc), false, "llm-fetch must have zero hostname checks");

  const captured: Array<{ url: string; body: Record<string, unknown> }> = [];
  const fakeSpan: Record<string, unknown> = {
    id: "s0",
    kind: "model_call",
    status: "running",
  };
  const fakeTrace = { spans: new Map([["s0", fakeSpan]]) };

  let nextStatus = 200;
  let nextErrorBody = "";
  let failOnceWith400ForReasoning = false;
  let failOnceWith400ForMaxTokens = false;

  const fakeTarget: { fetch: (input: RequestInfo | URL, init?: RequestInit) => Promise<Response> } = {
    fetch: async (input, init) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
      captured.push({ url, body });

      if (failOnceWith400ForReasoning && "reasoning_effort" in body) {
        failOnceWith400ForReasoning = false;
        return new Response(
          JSON.stringify({ error: { status: "INVALID_ARGUMENT", message: "Unknown field: reasoning_effort" } }),
          { status: 400 },
        );
      }
      if (failOnceWith400ForMaxTokens && "max_tokens" in body) {
        failOnceWith400ForMaxTokens = false;
        return new Response(
          JSON.stringify({ error: { message: "Unsupported parameter: max_tokens; use max_completion_tokens" } }),
          { status: 400 },
        );
      }
      if (nextStatus !== 200) {
        const s = nextStatus;
        nextStatus = 200;
        return new Response(nextErrorBody, { status: s });
      }
      return new Response("{}", { status: 200 });
    },
  };

  const cache = new LlmParamCapabilityCache();
  const uninstall = installLlmFetchMiddleware({
    target: fakeTarget,
    capabilityCache: cache,
    onRequest: (meta) => attachLlmMetaToTrace(fakeTrace, meta),
  });

  try {
    // 1. Universal defaults across Google AI Studio, OpenRouter, and arbitrary custom endpoints
    for (const endpoint of [
      "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
      "https://openrouter.ai/api/v1/chat/completions",
      "https://custom-gateway.example.org/v1/chat/completions",
    ]) {
      await fakeTarget.fetch(endpoint, {
        method: "POST",
        headers: { Authorization: "Bearer super-secret-key" },
        body: JSON.stringify({ model: "gemini-2.5-flash", messages: [] }),
      });
      const sent = captured[captured.length - 1];
      assert.equal(sent.body.stream, true);
      assert.equal(sent.body.max_tokens, 8192);
      assert.equal(sent.body.reasoning_effort, "low");
      assert.equal("temperature" in sent.body, false);
      assert.equal("reasoning" in sent.body, false);
      assert.equal("provider" in sent.body, false);
      assert.deepEqual(fakeSpan.requestPayload, {
        model: "gemini-2.5-flash",
        stream: true,
        max_tokens: 8192,
        reasoning_effort: "low",
      });
      assert.equal(fakeSpan.httpStatus, 200);
      assert.equal(fakeSpan.streamed, false);
      assert.equal(fakeSpan.fallbackRetried, false);
      assert.equal(JSON.stringify(fakeSpan).includes("super-secret-key"), false);
    }

    // 2. HTTP 400 rejecting reasoning_effort -> strips, caches (endpoint, model), and retries once
    failOnceWith400ForReasoning = true;
    const retryResp = await fakeTarget.fetch("https://custom-gateway.example.org/v1/chat/completions", {
      method: "POST",
      body: JSON.stringify({ model: "no-reasoning-model", messages: [] }),
    });
    assert.equal(retryResp.status, 200);
    assert.deepEqual(fakeSpan.requestPayload, {
      model: "no-reasoning-model",
      stream: true,
      max_tokens: 8192,
      fallback_stripped: ["reasoning_effort"],
    });
    assert.equal(fakeSpan.httpStatus, 200);
    assert.equal(fakeSpan.fallbackRetried, true);

    // 3. Subsequent call to same (endpoint, model) omits reasoning_effort up front from cache (only 1 fetch!)
    const beforeCachedCount = captured.length;
    await fakeTarget.fetch("https://custom-gateway.example.org/v1/chat/completions", {
      method: "POST",
      body: JSON.stringify({ model: "no-reasoning-model", messages: [] }),
    });
    assert.equal(captured.length - beforeCachedCount, 1);
    const cachedBody = captured[captured.length - 1].body;
    assert.equal("reasoning_effort" in cachedBody, false);
    assert.equal(cachedBody.max_tokens, 8192);

    // 4. Different model on same endpoint still receives reasoning_effort: "low"
    await fakeTarget.fetch("https://custom-gateway.example.org/v1/chat/completions", {
      method: "POST",
      body: JSON.stringify({ model: "reasoning-capable-model", messages: [] }),
    });
    assert.equal(captured[captured.length - 1].body.reasoning_effort, "low");

    // 5. HTTP 400 complaining specifically about max_tokens -> strips max_tokens, caches, and retries once
    failOnceWith400ForMaxTokens = true;
    const maxTokRetryResp = await fakeTarget.fetch("https://api.openai.com/v1/chat/completions", {
      method: "POST",
      body: JSON.stringify({ model: "o3-mini", messages: [] }),
    });
    assert.equal(maxTokRetryResp.status, 200);
    assert.equal("max_tokens" in captured[captured.length - 1].body, false);
    assert.equal(captured[captured.length - 1].body.reasoning_effort, "low");

    // 6. Auth/quota/rate-limit/unavailable statuses (401, 402, 429, 503) must NEVER retry and log status + scrubbed snippet
    for (const status of [401, 402, 429, 503]) {
      const beforeErrCount = captured.length;
      nextStatus = status;
      nextErrorBody = JSON.stringify({
        error: { message: `Rate/auth error with Bearer sk-secret-token123 status ${status}` },
      });
      const errResp = await fakeTarget.fetch("https://api.openai.com/v1/chat/completions", {
        method: "POST",
        body: JSON.stringify({ model: "gpt-5", temperature: 0.4, messages: [] }),
      });
      assert.equal(errResp.status, status);
      assert.equal(captured.length - beforeErrCount, 1, `HTTP ${status} must not retry`);
      assert.equal(fakeSpan.httpStatus, status);
      assert.equal(fakeSpan.streamed, false);
      assert.equal((fakeSpan.requestPayload as Record<string, unknown>).temperature, 0.4);
      assert.match(String(fakeSpan.responseText), new RegExp(String(status)));
      assert.equal(String(fakeSpan.responseText).includes("sk-secret-token123"), false);
    }
  } finally {
    uninstall();
  }
});

test("patch_yaml: allows actions.*, story.*, and scalar objects.<name>.params.<key> while keeping structural blocks strict", async () => {
  const workers: FakeWorker[] = [];
  const transport = new StudioTransport({
    baseUrl: "http://127.0.0.1:8081/redolt/",
    workerFactory: () => {
      const w = new FakeWorker();
      workers.push(w);
      return w;
    },
  });
  const boot = transport.start();
  workers[0].emit({ id: workers[0].posted[0].id, type: "READY", ok: true });
  await boot;

  const dialModelYaml = [
    "model: audio_dial",
    "model_version: 1.0.0",
    "params:",
    '  dial_color: {type: color, default: "#262B34"}',
    "  dial_metallic: {type: number, default: 0.18}",
    "  dial_roughness: {type: number, default: 0.72}",
    "parts:",
    "  drum:",
    "    op: cylinder",
    "    radius: 0.044",
    "    height: 0.038",
    '    material: {color: $dial_color, metallic: $dial_metallic, roughness: $dial_roughness}',
    "",
  ].join("\n");

  const dialSceneYaml = [
    "# Keep header comment",
    "import: [models/audio_dial.model.yaml]",
    "video: {length: 8s, fps: 60, size: 1280x720, quality: low, seed: 1}",
    "objects:",
    "  rotary_dial:",
    "    use: audio_dial",
    "    position: center",
    "    params:",
    "      # Keep param comment",
    '      dial_color: "#262B34"',
    "      dial_metallic: 0.18",
    "      dial_roughness: 0.72",
    "actions:",
    "  dial_sweep:",
    "    params: [deg]",
    "    steps:",
    "      - {at: 0%, turn: 0}",
    "      - {at: 50%, turn: $deg, ease: ease_in_out}",
    "      - {at: 100%, turn: 0, ease: ease_in_out}",
    "story:",
    "  # Shot 1: reveal sweep",
    '  - {object: rotary_dial, do: "dial_sweep(120)", time: 0.3-2.3s}',
    '  - {object: rotary_dial, do: "dial_sweep(-90)", time: 3.0-5.0s}',
    'scene: {background: "#0B0E14", floor: {color: "#0E1118"}, light: studio}',
    "camera: {view: three_quarter, shot: medium, fit: box, look_at: rotary_dial}",
    "output: dial.mp4",
    "",
  ].join("\n");

  let sceneText = dialSceneYaml;
  const modelMap = new Map<string, string>([["models/audio_dial.model.yaml", dialModelYaml]]);
  const fakeEditor = {
    getYaml: () => sceneText,
    setYaml: (y: string) => {
      sceneText = y;
      return 3;
    },
    getFilename: () => "audio_dial.yaml",
    getDisplaySceneName: () => "audio_dial",
    getVersion: () => 2,
    getLineCount: () => sceneText.split("\n").length,
    getModelOverrides: () => Object.fromEntries(modelMap.entries()),
    getModelYaml: (rel: string) => modelMap.get(rel) ?? null,
    hasModel: (rel: string) => modelMap.has(rel),
    isModelDirty: (rel: string) => modelMap.has(rel),
    getCustomModels: () => [],
    setModelYaml: (rel: string, text: string) => {
      modelMap.set(rel, text);
      return 4;
    },
    setDiagnostics: () => {},
  };

  const actions = createStudioActions({
    editor: fakeEditor as unknown as Parameters<typeof createStudioActions>[0]["editor"],
    viewport: {
      getMetadata: () => null,
      setCameraView: () => ({ ok: true }),
      loadCompiledScene: async () => {},
    } as unknown as Parameters<typeof createStudioActions>[0]["viewport"],
    transport,
    baseUrl: "http://127.0.0.1:8081/redolt/",
    fallbackModels: [],
  });
  const patchAction = actions.find((a) => a.name === "patch_yaml")!;
  let confirmCalls = 0;
  const confirmMutation = async () => {
    confirmCalls += 1;
    return true;
  };

  // Structural & non-scalar blocks remain strictly rejected with E_PATCH_BLOCKED
  for (const [label, patch] of [
    ["wholesale objects", { file: "audio_dial.yaml", path: "objects", value: "{}" }],
    ["objects.rotary_dial.use", { file: "audio_dial.yaml", path: "objects.rotary_dial.use", value: "other" }],
    ["objects.rotary_dial.model", { file: "audio_dial.yaml", path: "objects.rotary_dial.model", value: "other" }],
    [
      "wholesale objects.rotary_dial.params map",
      { file: "audio_dial.yaml", path: "objects.rotary_dial.params", value: '{"dial_color":"#111"}' },
    ],
    [
      "non-scalar objects.rotary_dial.params.dial_color object",
      { file: "audio_dial.yaml", path: "objects.rotary_dial.params.dial_color", value: '{"r":1}' },
    ],
    [
      "non-scalar objects.rotary_dial.params.dial_color array",
      { file: "audio_dial.yaml", path: "objects.rotary_dial.params.dial_color", value: "[1, 0, 0]" },
    ],
    [
      "model geometry height",
      { file: "models/audio_dial.model.yaml", path: "parts.drum.height", value: "0.09" },
    ],
  ] as const) {
    const res = (await patchAction.execute(
      { patches: [patch] },
      { callerOrigin: "local", confirmMutation },
    )) as Record<string, unknown>;
    assert.equal(res.code, "E_PATCH_BLOCKED", `${label} must return E_PATCH_BLOCKED`);
    assert.equal(confirmCalls, 0);
  }

  // Valid actions.*, story.*, and scalar objects.<name>.params.<key> patches succeed verbatim
  const validPatches = [
    { file: "audio_dial.yaml", path: "objects.rotary_dial.params.dial_color", value: "#D4AF37" },
    { file: "audio_dial.yaml", path: "objects.rotary_dial.params.dial_metallic", value: "0.92" },
    { file: "audio_dial.yaml", path: "actions.dial_sweep.steps.1.ease", value: "linear" },
    { file: "audio_dial.yaml", path: "story.0.do", value: "dial_sweep(270)" },
    { file: "audio_dial.yaml", path: "story.1.time", value: "2.5-5.5s" },
  ];
  const patchP = patchAction.execute(
    { patches: validPatches },
    { callerOrigin: "local", confirmMutation },
  );
  let idx = 1;
  for (let step = 0; step < 30; step += 1) {
    await new Promise((r) => setTimeout(r, 5));
    let handledCompile = false;
    while (idx < workers[0].posted.length) {
      const req = workers[0].posted[idx++];
      if (req.type === "CHECK") {
        workers[0].emit({ id: req.id, type: "CHECK_RESULT", ok: true, valid: true, diagnostics: [] });
      } else if (req.type === "COMPILE") {
        workers[0].emit({
          id: req.id,
          type: "COMPILE_RESULT",
          ok: true,
          ir: { schema_version: 1, objects: [{ id: "rotary_dial", parent: null }] } as unknown as NonNullable<import("../src/worker/protocol").CompileResponse["ir"]>,
          meshes: { m1: new ArrayBuffer(4) },
          diagnostics: [],
        });
        handledCompile = true;
      }
    }
    if (handledCompile) break;
  }

  const res = (await patchP) as Record<string, unknown>;
  assert.equal(confirmCalls, 1);
  assert.equal(res.ok, true);
  assert.equal(res.applied, true);
  assert.equal(res.patch_count, 5);
  assert.ok(sceneText.includes("# Keep header comment"));
  assert.ok(sceneText.includes("# Keep param comment"));
  assert.ok(sceneText.includes("# Shot 1: reveal sweep"));
  assert.ok(sceneText.includes('dial_color: "#D4AF37"'));
  assert.ok(sceneText.includes("dial_metallic: 0.92"));
  assert.ok(sceneText.includes("ease: linear"));
  assert.ok(sceneText.includes('do: "dial_sweep(270)"'));
  assert.ok(sceneText.includes("time: 2.5-5.5s"));
});

test("check_scene per-turn cap (MAX_CHECKS_PER_TURN = 2): handles parallel batches, turn reset, and does not block patch_yaml", async () => {
  assert.equal(MAX_CHECKS_PER_TURN, 2);

  const workers: FakeWorker[] = [];
  let checkWorkerCalls = 0;
  const transport = new StudioTransport({
    baseUrl: "http://127.0.0.1:8081/redolt/",
    workerFactory: () => {
      const w = new FakeWorker();
      const origPost = w.postMessage.bind(w);
      w.postMessage = (msg: WorkerRequest) => {
        origPost(msg);
        if (msg.type === "CHECK") {
          checkWorkerCalls += 1;
          queueMicrotask(() => {
            w.emit({
              id: msg.id,
              type: "CHECK_RESULT",
              ok: true,
              valid: true,
              diagnostics: [],
            });
          });
        } else if (msg.type === "COMPILE") {
          queueMicrotask(() => {
            w.emit({
              id: msg.id,
              type: "COMPILE_RESULT",
              ok: true,
              ir: { schema_version: 1, objects: [{ id: "a", parent: null }] } as unknown as NonNullable<import("../src/worker/protocol").CompileResponse["ir"]>,
              meshes: { m1: new ArrayBuffer(4) },
              diagnostics: [],
            });
          });
        }
      };
      workers.push(w);
      return w;
    },
  });
  const boot = transport.start();
  workers[0].emit({ id: workers[0].posted[0].id, type: "READY", ok: true });
  await boot;

  let sceneText =
    "video: {length: 2s, fps: 24, size: 640x480, quality: low, seed: 1}\nobjects:\n  a: {position: center, parts: {b: {shape: box, size: [0.1,0.1,0.1]}}}\nscene: {light: studio}\ncamera: {view: front, shot: medium}\noutput: a.mp4\n";
  const fakeEditor = {
    getYaml: () => sceneText,
    setYaml: (y: string) => {
      sceneText = y;
      return 2;
    },
    getFilename: () => "demo.yaml",
    getDisplaySceneName: () => "demo",
    getVersion: () => 1,
    getLineCount: () => sceneText.split("\n").length,
    getModelOverrides: () => ({}),
    getModelYaml: () => null,
    hasModel: () => false,
    isModelDirty: () => false,
    getCustomModels: () => [],
    setModelYaml: () => 1,
    setDiagnostics: () => {},
  };

  const checkLimiter = createTurnCheckLimiter();
  const actions = createStudioActions({
    editor: fakeEditor as unknown as Parameters<typeof createStudioActions>[0]["editor"],
    viewport: {
      getMetadata: () => null,
      setCameraView: () => ({ ok: true }),
      loadCompiledScene: async () => {},
    } as unknown as Parameters<typeof createStudioActions>[0]["viewport"],
    transport,
    baseUrl: "http://127.0.0.1:8081/redolt/",
    fallbackModels: [],
    checkLimiter,
  });

  const checkAction = actions.find((a) => a.name === "check_scene")!;
  const patchAction = actions.find((a) => a.name === "patch_yaml")!;

  // Parallel batch of 4 checks in one turn: exactly 2 execute, 3rd and 4th reject immediately with E_CHECK_LIMIT
  const parallelResults = (await Promise.all([
    checkAction.execute({}, { callerOrigin: "local" }),
    checkAction.execute({}, { callerOrigin: "local" }),
    checkAction.execute({}, { callerOrigin: "local" }),
    checkAction.execute({}, { callerOrigin: "local" }),
  ])) as Array<Record<string, unknown>>;

  assert.equal(checkWorkerCalls, 2);
  assert.equal(parallelResults[0].ok, true);
  assert.equal(parallelResults[1].ok, true);
  for (const rejected of [parallelResults[2], parallelResults[3]]) {
    assert.equal(rejected.ok, false);
    assert.equal(rejected.code, "E_CHECK_LIMIT");
    assert.match(String(rejected.message), /limited to 2 calls per turn/);
    assert.match(String(rejected.message), /website_patch_yaml/);
  }

  // patch_yaml pre-validation still works even after check_scene hit its turn limit
  const patchRes = (await patchAction.execute(
    { patches: [{ file: "demo.yaml", path: "scene.light", value: "studio_soft" }] },
    { callerOrigin: "local", confirmMutation: async () => true },
  )) as Record<string, unknown>;
  assert.equal(patchRes.ok, true);
  assert.equal(patchRes.applied, true);

  // Starting a new turn resets the quota back to 2
  checkLimiter.reset();
  const nextTurnRes = (await checkAction.execute({}, { callerOrigin: "local" })) as Record<string, unknown>;
  assert.equal(nextTurnRes.ok, true);
  assert.equal(checkWorkerCalls, 4); // 2 + 1 patch precheck + 1 new turn check
});

test("compiler validation includes exact allowed enum values for scene.light, camera.shot, camera.view, material preset, and easing", async () => {
  const pkgRoots = ["engine_ir", "engine_geometry", "engine_core"].map((pkg) => {
    const fromStudio = path.resolve(process.cwd(), `../../packages/${pkg}/src`);
    const fromRoot = path.resolve(process.cwd(), `packages/${pkg}/src`);
    return fs.existsSync(fromStudio) ? fromStudio : fromRoot;
  });

  const pyOut = execFileSync(
    "python",
    [
      "-c",
      [
        "import json, sys",
        "pkg_roots = json.loads(sys.stdin.read())",
        "sys.path[:0] = pkg_roots",
        "from engine_core.parse import parse_config_text",
        "from engine_core.compile import compile_parsed",
        "from engine_core.errors import Stage1Error",
        "cases = {",
        "  'camera': 'video: {length: 2s, fps: 24, size: 640x480, quality: low, seed: 1}\\nobjects:\\n  a: {position: center, parts: {b: {shape: box, size: [0.1,0.1,0.1]}}}\\nscene: {light: studio}\\ncamera: {view: iso, shot: tight}\\noutput: a.mp4\\n',",
        "  'presets': 'video: {length: 2s, fps: 24, size: 640x480, quality: low, seed: 1}\\nobjects:\\n  a: {position: center, parts: {b: {shape: box, size: [0.1,0.1,0.1], material: chrome}}}\\nactions:\\n  go: {steps: [{at: 0%, turn: 0}, {at: 100%, turn: 90, ease: bounce}]}\\nscene: {light: warm_studio}\\ncamera: {view: front, shot: medium}\\noutput: a.mp4\\n'",
        "}",
        "out = {}",
        "for name, yaml_txt in cases.items():",
        "  try:",
        "    compile_parsed(parse_config_text(yaml_txt, f'{name}.yaml'), target='threejs')",
        "  except Stage1Error as exc:",
        "    out[name] = [{'code': d.code, 'path': d.src.yaml_path, 'message': d.message} for d in exc.items]",
        "print(json.dumps(out))",
      ].join("\n"),
    ],
    { input: JSON.stringify(pkgRoots), encoding: "utf8" },
  );

  const parsed = JSON.parse(pyOut) as Record<
    string,
    Array<{ code: string; path: string; message: string }>
  >;
  const camView = parsed.camera.find((d) => d.path === "camera.view")!;
  assert.match(camView.message, /Allowed values:/);
  assert.match(camView.message, /three_quarter/);

  const camShot = parsed.camera.find((d) => d.path === "camera.shot")!;
  assert.match(camShot.message, /Allowed values:/);
  assert.match(camShot.message, /close.*medium.*wide/);

  const lightErr = parsed.presets.find((d) => d.path === "scene.light")!;
  assert.match(lightErr.message, /Allowed values:/);
  assert.match(lightErr.message, /studio_soft/);

  const matErr = parsed.presets.find((d) => d.path.endsWith(".material"))!;
  assert.match(matErr.message, /Allowed values:/);
  assert.match(matErr.message, /anodized_aluminum.*brushed_metal.*glass/);

  const easeErr = parsed.presets.find((d) => d.path.endsWith(".ease"))!;
  assert.match(easeErr.message, /Allowed values:/);
  assert.match(easeErr.message, /ease_in_out.*linear/);
});

test("PausableRunTimer: pauses active 180s budget during confirmation modals and still times out at 180s active execution", async () => {
  assert.equal(RUN_ACTIVE_BUDGET_MS, 180_000);
  assert.match(RUN_OUT_OF_TIME_MESSAGE, /180 seconds/);
  assert.equal(
    normalizeRunTimeoutMessage(
      "The agents did not finish within the 90 seconds each message gets.",
    ),
    RUN_OUT_OF_TIME_MESSAGE,
  );

  let nowMs = 1_000;
  let seq = 1;
  const scheduled = new Map<number, { fireAt: number; fn: () => void }>();
  const clock: TimerClock = {
    now: () => nowMs,
    setTimeout: (fn, ms) => {
      const id = seq++;
      scheduled.set(id, { fireAt: nowMs + ms, fn });
      return id as unknown as ReturnType<typeof setTimeout>;
    },
    clearTimeout: (id) => {
      scheduled.delete(id as unknown as number);
    },
  };
  const advanceBy = (ms: number) => {
    const target = nowMs + ms;
    while (true) {
      let nextEntry: [number, { fireAt: number; fn: () => void }] | null = null;
      for (const entry of scheduled.entries()) {
        if (entry[1].fireAt <= target && (!nextEntry || entry[1].fireAt < nextEntry[1].fireAt)) {
          nextEntry = entry;
        }
      }
      if (!nextEntry) break;
      scheduled.delete(nextEntry[0]);
      nowMs = nextEntry[1].fireAt;
      nextEntry[1].fn();
    }
    nowMs = target;
  };

  let timedOutCount = 0;
  const timer = new PausableRunTimer(RUN_ACTIVE_BUDGET_MS, () => {
    timedOutCount += 1;
  }, clock);

  timer.start();
  advanceBy(170_000); // 170s active LLM execution, 10s left
  assert.equal(timer.getRemainingMs(), 10_000);
  assert.equal(timer.getElapsedActiveMs(), 170_000);
  assert.equal(timedOutCount, 0);

  // Confirmation modal stays open 120s (much longer than the remaining 10s) -> must NOT timeout
  await timer.withPaused(async () => {
    assert.equal(timer.isPaused(), true);
    advanceBy(120_000);
    assert.equal(timedOutCount, 0);
    assert.equal(timer.getRemainingMs(), 10_000);
    assert.equal(timer.getElapsedActiveMs(), 170_000);
  });

  // Resumed with exact 10s active budget remaining
  assert.equal(timer.isPaused(), false);
  assert.equal(timer.getRemainingMs(), 10_000);
  assert.equal(timedOutCount, 0);

  // If modal threw (e.g. cancelled/rejected), try/finally still resumes cleanly
  await assert.rejects(
    timer.withPaused(async () => {
      advanceBy(5_000);
      throw new Error("modal cancelled");
    }),
    /modal cancelled/,
  );
  assert.equal(timer.isPaused(), false);
  assert.equal(timer.getRemainingMs(), 10_000);

  // Consuming remaining 10s of active execution triggers timeout accurately
  advanceBy(9_999);
  assert.equal(timedOutCount, 0);
  advanceBy(1);
  assert.equal(timedOutCount, 1);
  assert.equal(timer.isTimedOut(), true);
  assert.equal(timer.getRemainingMs(), 0);
});

test("llm-fetch: SSE assembly, JSON & 400 stream fallback, idle-chunk watchdog reset, and multi-turn extension preservation", async () => {
  // 1. Direct SSE chunk assembly (content + multi-chunk tool_calls + usage + message/tool extensions)
  const rawSse = [
    'data: {"model":"gemini-3-flash","choices":[{"index":0,"delta":{"role":"assistant","reasoning_content":"Step 1: "}}]}',
    'data: {"choices":[{"index":0,"delta":{"reasoning_content":"check scene.","content":"Let me ","tool_calls":[{"index":0,"id":"call_1","type":"function","function":{"name":"website_get_"},"extra_content":{"google":{"thought_signature":"sig_xyz"}}}]}}]}',
    'data: {"choices":[{"index":0,"delta":{"content":"check.","tool_calls":[{"index":0,"function":{"name":"scene_yaml","arguments":"{\\"include"}}]}}]}',
    'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"arguments":"\\":true}"}}]},"finish_reason":"tool_calls"}]}',
    'data: {"choices":[],"usage":{"prompt_tokens":12,"completion_tokens":8,"total_tokens":20}}',
    "data: [DONE]",
    "",
  ].join("\n");

  const sseParsed = parseSseChatCompletion(rawSse);
  assert.equal(sseParsed.model, "gemini-3-flash");
  assert.equal(sseParsed.finishReason, "tool_calls");
  assert.deepEqual(sseParsed.usage, { prompt_tokens: 12, completion_tokens: 8, total_tokens: 20 });
  assert.equal(sseParsed.message.content, "Let me check.");
  assert.equal(sseParsed.message.reasoning_content, "Step 1: check scene.");
  assert.equal(sseParsed.message.tool_calls?.length, 1);
  assert.equal(sseParsed.message.tool_calls?.[0].id, "call_1");
  assert.equal(sseParsed.message.tool_calls?.[0].function.name, "website_get_scene_yaml");
  assert.equal(sseParsed.message.tool_calls?.[0].function.arguments, '{"include":true}');
  assert.deepEqual(sseParsed.message.tool_calls?.[0].extra_content, {
    google: { thought_signature: "sig_xyz" },
  });

  // 2. Non-streaming JSON parsing + multi-turn extension preservation across middleware
  const sentBodies: Array<Record<string, unknown>> = [];
  const fakeSpan: Record<string, unknown> = { id: "s_sse", kind: "model_call", status: "running" };
  const fakeTrace = { spans: new Map([["s_sse", fakeSpan]]) };
  let rejectStreamOnce = false;
  let scenario: "sse_reset" | "json_fallback" | "stall" = "sse_reset";

  const encoder = new TextEncoder();
  const fakeTarget: { fetch: typeof fetch } = {
    fetch: (async (_input, init) => {
      const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
      sentBodies.push(body);

      if (rejectStreamOnce && body.stream === true) {
        rejectStreamOnce = false;
        return new Response(JSON.stringify({ error: { message: "Streaming is unsupported for this model" } }), {
          status: 400,
        });
      }

      if (scenario === "json_fallback") {
        return new Response(
          JSON.stringify({
            model: "custom-json-model",
            usage: { total_tokens: 42 },
            choices: [
              {
                index: 0,
                finish_reason: "tool_calls",
                message: {
                  role: "assistant",
                  content: null,
                  reasoning: { summary: "thinking trace" },
                  tool_calls: [
                    {
                      id: "call_json_1",
                      type: "function",
                      function: { name: "website_get_scene_yaml", arguments: "{}" },
                      extra_content: { google: { thought_signature: "sig_json" } },
                    },
                  ],
                },
              },
            ],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }

      if (scenario === "stall") {
        const stalled = new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(
              encoder.encode('data: {"choices":[{"index":0,"delta":{"content":"partial"}}]}\n\n'),
            );
            // Never close or send another chunk -> idle watchdog fires
          },
        });
        return new Response(stalled, {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        });
      }

      // scenario === "sse_reset": 3 chunks separated by 18ms each (54ms total > 35ms callTimeoutMs)
      const chunks = [
        'data: {"model":"gemini-stream","choices":[{"index":0,"delta":{"role":"assistant","reasoning_content":"trace-part"}}]}\n\n',
        'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"call_sse_1","type":"function","function":{"name":"website_get_scene_yaml","arguments":"{}"},"extra_content":{"google":{"thought_signature":"sig_stream"}}}]}}]}\n\n',
        'data: [DONE]\n\n',
      ];
      const stream = new ReadableStream<Uint8Array>({
        async start(controller) {
          for (const chunk of chunks) {
            await new Promise((r) => setTimeout(r, 18));
            controller.enqueue(encoder.encode(chunk));
          }
          controller.close();
        },
      });
      return new Response(stream, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      });
    }) as typeof fetch,
  };

  const cache = new LlmParamCapabilityCache();
  const extStore = new AssistantExtensionStore();
  const uninstall = installLlmFetchMiddleware({
    target: fakeTarget,
    capabilityCache: cache,
    extensionStore: extStore,
    callTimeoutMs: 35,
    onRequest: (meta) => attachLlmMetaToTrace(fakeTrace, meta),
  });

  try {
    // 2a. Multi-chunk SSE stream resets watchdog per chunk and completes despite total > 35ms
    scenario = "sse_reset";
    const r1 = await fakeTarget.fetch("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", {
      method: "POST",
      body: JSON.stringify({ model: "gemini-stream", messages: [{ role: "user", content: "hi" }] }),
    });
    const r1SseText = await r1.text();
    const r1Parsed = parseSseChatCompletion(r1SseText);
    assert.equal(r1Parsed.message.tool_calls?.[0].id, "call_sse_1");
    assert.equal(fakeSpan.httpStatus, 200);
    assert.equal(fakeSpan.streamed, true);

    // 2b. Turn 2 sends bare {role, content, tool_calls} -> middleware rehydrates BOTH reasoning_content and extra_content
    await fakeTarget.fetch("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", {
      method: "POST",
      body: JSON.stringify({
        model: "gemini-stream",
        messages: [
          { role: "user", content: "hi" },
          {
            role: "assistant",
            content: null,
            tool_calls: [{ id: "call_sse_1", type: "function", function: { name: "website_get_scene_yaml", arguments: "{}" } }],
          },
          { role: "tool", tool_call_id: "call_sse_1", content: "video: {}" },
        ],
      }),
    });
    const turn2Sent = sentBodies[sentBodies.length - 1];
    const rehydratedAssistant = (turn2Sent.messages as Array<Record<string, unknown>>)[1];
    assert.equal(rehydratedAssistant.reasoning_content, "trace-part");
    assert.deepEqual(
      ((rehydratedAssistant.tool_calls as Array<Record<string, unknown>>)[0]).extra_content,
      { google: { thought_signature: "sig_stream" } },
    );

    // 2c. 400 rejecting stream + JSON fallback response converts cleanly for SSE consumer and preserves JSON extensions
    scenario = "json_fallback";
    rejectStreamOnce = true;
    const r3 = await fakeTarget.fetch("https://custom-json.example.com/v1/chat/completions", {
      method: "POST",
      body: JSON.stringify({ model: "json-only-model", messages: [{ role: "user", content: "hi" }] }),
    });
    const r3Sse = parseSseChatCompletion(await r3.text());
    assert.equal(r3Sse.message.tool_calls?.[0].id, "call_json_1");
    assert.deepEqual(r3Sse.message.tool_calls?.[0].extra_content, {
      google: { thought_signature: "sig_json" },
    });
    assert.equal(fakeSpan.streamed, false);
    assert.equal(fakeSpan.fallbackRetried, true);
    assert.equal(fakeSpan.httpStatus, 200);

    // 2d. Stalled SSE stream past 35ms idle watchdog aborts reader cleanly with LLM_CALL_TIMEOUT_MESSAGE
    scenario = "stall";
    const r4 = await fakeTarget.fetch("https://custom-stream.example.com/v1/chat/completions", {
      method: "POST",
      body: JSON.stringify({ model: "stalling-model", messages: [{ role: "user", content: "hi" }] }),
    });
    await assert.rejects(
      r4.text(),
      (err: Error) => err.message === LLM_CALL_TIMEOUT_MESSAGE && err.name === "TimeoutError",
    );
  } finally {
    uninstall();
  }

  // Standalone parseJsonChatCompletion check
  const directJson = parseJsonChatCompletion({
    model: "m",
    choices: [{ message: { role: "assistant", content: "ok", reasoning_content: "why" }, finish_reason: "stop" }],
  });
  assert.equal(directJson.message.reasoning_content, "why");
});

test("llm-fetch: aborts hung LLM fetch at per-call timeout (60s constant) and aborts immediately on Stop signal", async () => {
  assert.equal(LLM_CALL_TIMEOUT_MS, 60_000);
  assert.match(LLM_CALL_TIMEOUT_MESSAGE, /60 seconds/);

  let runController: AbortController | null = null;
  let fetchAborted = 0;

  const fakeTarget: { fetch: typeof fetch } = {
    fetch: ((_input, init) =>
      new Promise<Response>((_resolve, reject) => {
        const sig = init?.signal;
        const onAbort = () => {
          fetchAborted += 1;
          reject(sig?.reason ?? new DOMException("Aborted", "AbortError"));
        };
        if (sig?.aborted) {
          onAbort();
          return;
        }
        sig?.addEventListener("abort", onAbort, { once: true });
      })) as typeof fetch,
  };

  const uninstall = installLlmFetchMiddleware({
    target: fakeTarget,
    callTimeoutMs: 25,
    getRunSignal: () => runController?.signal,
  });

  try {
    // 1. Single stalled request aborts on per-call timeout with distinct 60s error message
    runController = new AbortController();
    await assert.rejects(
      fakeTarget.fetch("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", {
        method: "POST",
        body: JSON.stringify({ model: "gemini-2.5-flash", messages: [] }),
      }),
      (err: Error) => err.message === LLM_CALL_TIMEOUT_MESSAGE && err.name === "TimeoutError",
    );
    assert.equal(fetchAborted, 1);

    // 2. Clicking Stop aborts the in-flight request immediately before per-call timeout fires
    const stopController = new AbortController();
    runController = stopController;
    const inflight = fakeTarget.fetch("https://api.openai.com/v1/chat/completions", {
      method: "POST",
      body: JSON.stringify({ model: "gpt-5", messages: [] }),
    });
    stopController.abort(new DOMException("Stopped by user.", "AbortError"));
    await assert.rejects(
      inflight,
      (err: Error) => err.message === "Stopped by user." && err.name === "AbortError",
    );
    assert.equal(fetchAborted, 2);
  } finally {
    uninstall();
  }
});

test("AgentStepStatusTracker: maps execution trace events and modal/validation state to compact live labels", () => {
  const tracker = new AgentStepStatusTracker();

  assert.equal(
    tracker.handleTraceEvent({ kind: "run", phase: "start" }),
    "Routing request…",
  );
  assert.equal(
    tracker.handleTraceEvent({ kind: "agent", phase: "start", id: "a1", agent: "studio_director" }),
    "Routing request…",
  );
  assert.equal(
    tracker.handleTraceEvent({ kind: "model_call", phase: "start", parent: "a1" }),
    "Routing request…",
  );
  assert.equal(
    tracker.handleTraceEvent({ kind: "tool", phase: "start", parent: "a1", tool: "website_get_scene_yaml" }),
    "Reading scene YAML…",
  );
  assert.equal(
    tracker.handleTraceEvent({ kind: "tool", phase: "start", parent: "a1", tool: "scene_author" }),
    "Drafting 3D changes…",
  );
  assert.equal(
    tracker.handleTraceEvent({ kind: "agent", phase: "start", id: "a2", agent: "scene_author" }),
    "Drafting 3D changes…",
  );
  assert.equal(
    tracker.handleTraceEvent({ kind: "model_call", phase: "start", parent: "a2" }),
    "Drafting 3D changes…",
  );
  assert.equal(
    tracker.handleTraceEvent({ kind: "tool", phase: "start", parent: "a2", tool: "website_get_model_yaml" }),
    "Reading scene YAML…",
  );
  assert.equal(
    tracker.handleTraceEvent({ kind: "tool", phase: "end", parent: "a2", tool: "website_get_model_yaml" }),
    "Drafting 3D changes…",
  );
  assert.equal(
    tracker.handleTraceEvent({ kind: "tool", phase: "start", parent: "a2", tool: "website_check_scene" }),
    "Validating with compiler…",
  );

  tracker.setValidating(true);
  assert.equal(tracker.getLabel(), "Validating with compiler…");
  tracker.setValidating(false);

  tracker.setModalWaiting(true);
  assert.equal(tracker.getLabel(), "Waiting for your approval…");
  assert.equal(
    formatLiveStatusText(tracker.getLabel(), 12_400, true),
    "Waiting for your approval… (12s · paused)",
  );
  tracker.setModalWaiting(false);
  assert.equal(
    formatLiveStatusText(tracker.getLabel(), 12_400, false),
    "Validating with compiler… (12s)",
  );
});

test("scene_author prompt instructs against brute-forcing website_check_scene", () => {
  const studioDir = fs.existsSync(path.resolve(process.cwd(), "agent/redolt_studio.hocon"))
    ? process.cwd()
    : path.resolve(process.cwd(), "apps/studio");
  const net = JSON.parse(
    fs.readFileSync(path.join(studioDir, "public/redolt_studio.network.json"), "utf8"),
  ) as { tools?: Array<{ name?: string; instructions?: string }> };
  const author = (net.tools ?? []).find((t) => t.name === "scene_author");
  assert.ok(author?.instructions);
  assert.match(author.instructions, /NEVER brute-force presets/i);
  assert.match(author.instructions, /2\/turn/);
});

test("composer: multiline auto-grow, Enter vs Shift+Enter, Stop button wiring, inline SVG icons, and zero external icon CDNs", () => {
  // 1. Height bounds and overflow clamping
  assert.equal(COMPOSER_MIN_HEIGHT_PX, 52);
  assert.equal(COMPOSER_MAX_HEIGHT_PX, 150);
  assert.deepEqual(computeComposerBoxMetrics(30), { heightPx: 52, overflowY: "hidden" });
  assert.deepEqual(computeComposerBoxMetrics(96), { heightPx: 96, overflowY: "hidden" });
  assert.deepEqual(computeComposerBoxMetrics(220), { heightPx: 150, overflowY: "auto" });

  // 2. Keyboard submission matrix
  assert.equal(shouldComposerSubmit({ key: "Enter" }, { value: "make a lamp" }), true);
  assert.equal(shouldComposerSubmit({ key: "Enter", shiftKey: true }, { value: "line 1" }), false);
  assert.equal(shouldComposerSubmit({ key: "Enter", isComposing: true }, { value: "日本語" }), false);
  assert.equal(shouldComposerSubmit({ key: "Enter", keyCode: 229 }, { value: "日本語" }), false);
  assert.equal(shouldComposerSubmit({ key: "Enter" }, { value: "   " }), false);
  assert.equal(shouldComposerSubmit({ key: "Enter" }, { value: "wait", turnActive: true }), false);

  // 3. Auto-resize & reset helpers
  const mockBox = {
    value: "line 1\nline 2\nline 3",
    scrollHeight: 112,
    style: { height: "", overflowY: "" },
  };
  assert.deepEqual(syncComposerTextareaSize(mockBox), { heightPx: 112, overflowY: "hidden" });
  assert.equal(mockBox.style.height, "112px");
  mockBox.scrollHeight = 240;
  assert.deepEqual(syncComposerTextareaSize(mockBox), { heightPx: 150, overflowY: "auto" });
  mockBox.value = "";
  assert.deepEqual(resetComposerTextareaSize(mockBox), { heightPx: 52, overflowY: "hidden" });
  assert.equal(mockBox.style.height, "52px");

  // 4. DOM wiring check via lightweight element stub (no external deps)
  class StubElement {
    tagName: string;
    id = "";
    className = "";
    classList = {
      add: (...cls: string[]) => {
        const set = new Set(this.className.split(/\s+/).filter(Boolean));
        for (const c of cls) set.add(c);
        this.className = [...set].join(" ");
      },
      contains: (c: string) => this.className.split(/\s+/).includes(c),
    };
    dataset: Record<string, string> = {};
    style: Record<string, string> = {};
    attributes = new Map<string, string>();
    children: StubElement[] = [];
    parentElement: StubElement | null = null;
    listeners = new Map<string, Array<(e: Record<string, unknown>) => void>>();
    textContent: string | null = "";
    innerHTML = "";
    value = "";
    rows = 1;
    scrollHeight = 52;
    placeholder = "";
    disabled = false;
    hidden = false;
    tabIndex = 0;
    constructor(tag: string) {
      this.tagName = tag.toUpperCase();
    }
    setAttribute(k: string, v: string) {
      this.attributes.set(k, v);
    }
    getAttribute(k: string) {
      return this.attributes.get(k) ?? null;
    }
    removeAttribute(k: string) {
      if (k === "id") this.id = "";
      else this.attributes.delete(k);
    }
    append(...nodes: StubElement[]) {
      for (const n of nodes) this.appendChild(n);
    }
    appendChild(node: StubElement) {
      node.parentElement = this;
      this.children.push(node);
      return node;
    }
    insertBefore(node: StubElement, ref: StubElement | null) {
      node.parentElement = this;
      const idx = ref ? this.children.indexOf(ref) : -1;
      if (idx === -1) this.children.push(node);
      else this.children.splice(idx, 0, node);
      return node;
    }
    replaceChildren(...nodes: StubElement[]) {
      this.children = [];
      this.append(...nodes);
    }
    get firstElementChild() {
      return new StubElement("svg");
    }
    addEventListener(type: string, fn: (e: Record<string, unknown>) => void) {
      const list = this.listeners.get(type) ?? [];
      list.push(fn);
      this.listeners.set(type, list);
    }
    dispatchEvent(type: string, ev: Record<string, unknown> = {}) {
      for (const fn of this.listeners.get(type) ?? []) fn(ev);
    }
    click() {
      this.dispatchEvent("click", {});
    }
    blur() {
      this.dataset.blurred = "true";
    }
    focus() {}
    querySelector(sel: string): StubElement | null {
      if (sel.startsWith("#")) return findById(this, sel.slice(1));
      if (sel.startsWith(".")) return findByClass(this, sel.slice(1));
      if (sel === "svg.studio-btn-icon") return new StubElement("svg");
      return null;
    }
    querySelectorAll(): StubElement[] {
      return [];
    }
  }
  const findById = (root: StubElement, id: string): StubElement | null => {
    if (root.id === id) return root;
    for (const c of root.children) {
      const found = findById(c, id);
      if (found) return found;
    }
    return null;
  };
  const findByClass = (root: StubElement, cls: string): StubElement | null => {
    if (root.classList.contains(cls)) return root;
    for (const c of root.children) {
      const found = findByClass(c, cls);
      if (found) return found;
    }
    return null;
  };

  const origDocument = (globalThis as Record<string, unknown>).document;
  try {
    (globalThis as Record<string, unknown>).document = {
      createElement: (tag: string) => new StubElement(tag),
    };
    const root = new StubElement("div");
    const devBtn = new StubElement("button");
    devBtn.id = "ns-devtoggle";
    devBtn.textContent = "⚙ Developer";
    const inputBar = new StubElement("div");
    inputBar.className = "ns-inputbar";
    inputBar.dataset.turnActive = "false";
    const origInput = new StubElement("input");
    origInput.id = "ns-input";
    origInput.setAttribute("placeholder", "Type a request…");
    const sendBtn = new StubElement("button");
    sendBtn.id = "ns-send";
    sendBtn.textContent = "Send";
    const newChatBtn = new StubElement("button");
    newChatBtn.id = "ns-newchat";
    newChatBtn.textContent = "New chat";
    const stopBtn = new StubElement("button");
    stopBtn.id = "studio-stop-btn";
    stopBtn.hidden = true;
    inputBar.append(origInput, sendBtn, newChatBtn, stopBtn);
    root.append(devBtn, inputBar);

    let sendCount = 0;
    sendBtn.addEventListener("click", () => {
      sendCount += 1;
      // Mirror runtime behavior clearing input after send
      origInput.value = "";
    });

    const handle = installStudioComposerAndIcons({
      root: root as unknown as ParentNode,
      stopButton: stopBtn as unknown as HTMLButtonElement,
    });
    assert.ok(handle);
    const textarea = handle.textarea as unknown as StubElement;
    assert.equal(textarea.tagName, "TEXTAREA");
    assert.equal(textarea.id, "ns-input");
    assert.equal(origInput.hidden, true);
    assert.equal(textarea.style.height, "52px");

    // Shift+Enter grows height and must NOT submit
    textarea.value = "First line\nSecond line";
    textarea.scrollHeight = 84;
    let prevented = false;
    textarea.dispatchEvent("keydown", {
      key: "Enter",
      shiftKey: true,
      preventDefault: () => {
        prevented = true;
      },
      stopPropagation: () => {},
    });
    assert.equal(prevented, false);
    assert.equal(sendCount, 0);

    // Enter without Shift submits and resets height back to 52px
    textarea.dispatchEvent("keydown", {
      key: "Enter",
      shiftKey: false,
      preventDefault: () => {
        prevented = true;
      },
      stopPropagation: () => {},
    });
    assert.equal(prevented, true);
    assert.equal(sendCount, 1);
    assert.equal(textarea.value, "");
    assert.equal(textarea.style.height, "52px");
    assert.equal(textarea.style.overflowY, "hidden");

    // Active run: Stop button shows and aborts cleanly, while Enter does not submit
    inputBar.dataset.turnActive = "true";
    stopBtn.hidden = false;
    textarea.value = "wait";
    textarea.dispatchEvent("keydown", {
      key: "Enter",
      shiftKey: false,
      preventDefault: () => {},
      stopPropagation: () => {},
    });
    assert.equal(sendCount, 1);
    let stopped = false;
    stopBtn.addEventListener("click", () => {
      stopped = true;
    });
    stopBtn.click();
    assert.equal(stopped, true);
  } finally {
    (globalThis as Record<string, unknown>).document = origDocument;
  }

  // 5. Verify inline SVG icons have zero external URLs and workspace split layout is preserved
  for (const svg of Object.values(STUDIO_ICONS)) {
    assert.match(svg, /^<svg\b[^>]*width="14"[^>]*height="14"/);
    assert.equal(/https?:\/\//i.test(svg), false);
  }
  const studioDir = fs.existsSync(path.resolve(process.cwd(), "index.html"))
    ? process.cwd()
    : path.resolve(process.cwd(), "apps/studio");
  const indexHtml = fs.readFileSync(path.join(studioDir, "index.html"), "utf8");
  const stylesCss = fs.readFileSync(path.join(studioDir, "src/styles.css"), "utf8");
  assert.equal(/https?:\/\/|fonts\.googleapis|unpkg\.com|cdn\.jsdelivr|lucide/i.test(indexHtml), false);
  assert.equal(/https?:\/\/|fonts\.googleapis|unpkg\.com|cdn\.jsdelivr|lucide/i.test(stylesCss), false);
  assert.match(indexHtml, /class="pane-surface viewport-card viewport-wrapper"/);
  assert.match(indexHtml, /class="pane-surface editor-card"/);
  assert.match(indexHtml, /id="assistant" class="assistant"/);
  assert.equal(indexHtml.includes("⚙"), false);
});

test("examples-menu: opens popover, loads selected example, closes on Escape/outside click, and never freezes on stale example name", async () => {
  const studioDir = fs.existsSync(path.resolve(process.cwd(), "index.html"))
    ? process.cwd()
    : path.resolve(process.cwd(), "apps/studio");
  const indexHtml = fs.readFileSync(path.join(studioDir, "index.html"), "utf8");
  assert.match(indexHtml, /id="examples-menu-btn"/);
  assert.match(indexHtml, /aria-haspopup="menu"/);
  assert.match(indexHtml, /id="examples-menu-popover"/);
  assert.equal(indexHtml.includes("example-select"), false);
  assert.equal(indexHtml.includes("load-example-btn"), false);

  class MenuStubNode {
    tagName: string;
    className = "";
    dataset: Record<string, string> = {};
    attributes = new Map<string, string>();
    children: MenuStubNode[] = [];
    listeners = new Map<string, Array<(ev: Record<string, unknown>) => void>>();
    textContent: string | null = "";
    type = "";
    hidden = false;
    constructor(tag: string) {
      this.tagName = tag.toUpperCase();
    }
    setAttribute(k: string, v: string) {
      this.attributes.set(k, v);
    }
    getAttribute(k: string) {
      return this.attributes.get(k) ?? null;
    }
    replaceChildren(...nodes: MenuStubNode[]) {
      this.children = nodes;
    }
    contains(target: unknown) {
      if (target === this) return true;
      for (const c of this.children) {
        if (c.contains(target)) return true;
      }
      return false;
    }
    addEventListener(type: string, fn: (ev: Record<string, unknown>) => void) {
      const list = this.listeners.get(type) ?? [];
      list.push(fn);
      this.listeners.set(type, list);
    }
    removeEventListener(type: string, fn: (ev: Record<string, unknown>) => void) {
      const list = (this.listeners.get(type) ?? []).filter((f) => f !== fn);
      this.listeners.set(type, list);
    }
    dispatch(type: string, ev: Record<string, unknown> = {}) {
      for (const fn of this.listeners.get(type) ?? []) fn(ev);
    }
    click() {
      this.dispatch("click", {});
    }
    focus() {}
  }

  const doc = new MenuStubNode("document");
  (doc as unknown as { createElement: (t: string) => MenuStubNode }).createElement = (t: string) =>
    new MenuStubNode(t);
  const buttonEl = new MenuStubNode("button");
  buttonEl.textContent = "Examples";
  const popoverEl = new MenuStubNode("div");
  const outsideEl = new MenuStubNode("div");
  const loaded: string[] = [];

  const ctrl = createExamplesMenuController({
    buttonEl: buttonEl as unknown as HTMLButtonElement,
    popoverEl: popoverEl as unknown as HTMLElement,
    examples: ["audio_dial", "zen_courtyard", "pedestal"],
    onSelect: (key) => {
      loaded.push(key);
    },
    documentTarget: doc as unknown as Document,
  });

  try {
    assert.equal(ctrl.isOpen(), false);
    assert.equal(popoverEl.hidden, true);
    assert.equal(buttonEl.getAttribute("aria-expanded"), "false");
    assert.equal(popoverEl.children.length, 3);

    // Toggle open
    buttonEl.click();
    assert.equal(ctrl.isOpen(), true);
    assert.equal(popoverEl.hidden, false);
    assert.equal(buttonEl.getAttribute("aria-expanded"), "true");

    // Escape closes menu cleanly
    doc.dispatch("keydown", { key: "Escape", preventDefault: () => {} });
    assert.equal(ctrl.isOpen(), false);
    assert.equal(popoverEl.hidden, true);
    assert.equal(buttonEl.getAttribute("aria-expanded"), "false");

    // Outside click closes menu
    buttonEl.click();
    assert.equal(ctrl.isOpen(), true);
    doc.dispatch("pointerdown", { target: outsideEl });
    assert.equal(ctrl.isOpen(), false);

    // Clicking an item immediately loads it, closes menu, and button text stays "Examples"
    buttonEl.click();
    popoverEl.children[1].click();
    assert.deepEqual(loaded, ["zen_courtyard"]);
    assert.equal(ctrl.isOpen(), false);
    assert.equal(popoverEl.hidden, true);
    assert.equal(buttonEl.textContent, "Examples");
  } finally {
    ctrl.destroy();
  }
});

test("LlmStatusController: decouples key state from timeouts/API errors, classifies 401/403 as Invalid key, and preserves baseline on user Stop", () => {
  const status = new LlmStatusController({ hasKey: false });
  let r = status.getRendered();
  assert.equal(r.assistantText, "No key");
  assert.equal(r.assistantTone, "neutral");
  assert.equal(r.navbarText, "Model · key needed");

  // Save a Google AI Studio key -> Ready / configured
  status.setCredentials({
    hasKey: true,
    provider: "https://generativelanguage.googleapis.com/v1beta/openai",
    model: "gemini-2.5-flash",
  });
  r = status.getRendered();
  assert.equal(r.assistantText, "Ready");
  assert.equal(r.assistantTone, "warn");
  assert.equal(r.navbarText, "Model · configured");
  assert.match(r.tooltip, /Google AI Studio/);
  assert.match(r.tooltip, /gemini-2\.5-flash/);

  // 429 or 503 transient failure before any 2xx -> Call failed / navbar stays Model · configured (never key needed)
  status.recordFailure({ httpStatus: 429, error: "Too Many Requests" });
  r = status.getRendered();
  assert.equal(r.assistantText, "Call failed");
  assert.equal(r.assistantTone, "warn");
  assert.equal(r.navbarText, "Model · configured");
  assert.equal(/not verified|key needed/i.test(r.assistantText + r.navbarText), false);
  assert.match(r.tooltip, /HTTP 429/);

  // 60s/180s timeout before any 2xx -> Timed out / Model · configured
  status.recordFailure({ error: LLM_CALL_TIMEOUT_MESSAGE });
  r = status.getRendered();
  assert.equal(r.assistantText, "Timed out");
  assert.equal(r.navbarText, "Model · configured");

  // Successful 2xx response -> Connected / Model · connected
  status.recordSuccess({ httpStatus: 200, model: "gemini-2.5-flash" });
  r = status.getRendered();
  assert.equal(r.assistantText, "Connected");
  assert.equal(r.assistantTone, "ok");
  assert.equal(r.navbarText, "Model · connected");

  // Timeout AFTER verified connection -> Timed out (amber) while navbar stays Model · connected
  status.recordFailure({ error: RUN_OUT_OF_TIME_MESSAGE });
  r = status.getRendered();
  assert.equal(r.assistantText, "Timed out");
  assert.equal(r.assistantTone, "warn");
  assert.equal(r.navbarText, "Model · connected");

  // Manual user Stop restores prior baseline (Connected -> Connected, Ready -> Ready)
  status.recordSuccess({ httpStatus: 200 });
  status.recordFailure({ userStopped: true, error: "Stopped by user." });
  r = status.getRendered();
  assert.equal(r.assistantText, "Connected");
  assert.equal(r.navbarText, "Model · connected");

  // 503 / 402 transient error -> Call failed (amber) / navbar stays Model · configured (never key needed)
  status.recordFailure({ httpStatus: 503, error: "Service unavailable" });
  r = status.getRendered();
  assert.equal(r.assistantText, "Call failed");
  assert.equal(r.navbarText, "Model · configured");

  // 401 / 403 Auth failure ONLY -> Invalid key (red) / Model · invalid key
  status.recordFailure({ httpStatus: 401, error: "Unauthorized" });
  r = status.getRendered();
  assert.equal(r.assistantText, "Invalid key");
  assert.equal(r.assistantTone, "err");
  assert.equal(r.navbarText, "Model · invalid key");
  assert.match(r.tooltip, /HTTP 401/);

  status.recordFailure({ httpStatus: 403, error: "Forbidden" });
  assert.equal(status.getRendered().assistantText, "Invalid key");
  assert.equal(status.getRendered().navbarText, "Model · invalid key");

  // Switching saved setups or saving a new key resets Invalid key -> Ready (or No key if cleared)
  status.resetForSetupChange({
    hasKey: true,
    provider: "https://openrouter.ai/api/v1",
    model: "qwen/qwen3-coder",
  });
  r = status.getRendered();
  assert.equal(r.assistantText, "Ready");
  assert.equal(r.navbarText, "Model · configured");
  assert.match(r.tooltip, /OpenRouter/);

  status.resetForSetupChange({ hasKey: false });
  assert.equal(status.getRendered().assistantText, "No key");
  assert.equal(status.getRendered().navbarText, "Model · key needed");
});

test("preview-video: MIME priority order, filename sanitization, timeline duration, and Blender guide commands", () => {
  assert.deepEqual(
    PREVIEW_MIME_CANDIDATES.map((c) => c.mimeType),
    [
      "video/mp4;codecs=avc1",
      "video/mp4",
      "video/webm;codecs=vp9",
      "video/webm;codecs=vp8",
      "video/webm",
    ],
  );

  assert.deepEqual(
    selectPreviewVideoMime((m) => m === "video/mp4" || m === "video/webm;codecs=vp9"),
    { mimeType: "video/mp4", extension: "mp4" },
  );
  assert.deepEqual(
    selectPreviewVideoMime((m) => m === "video/webm;codecs=vp9" || m === "video/webm"),
    { mimeType: "video/webm;codecs=vp9", extension: "webm" },
  );
  assert.deepEqual(
    selectPreviewVideoMime((m) => m === "video/webm;codecs=vp8"),
    { mimeType: "video/webm;codecs=vp8", extension: "webm" },
  );
  assert.equal(selectPreviewVideoMime(() => false), null);

  assert.equal(buildPreviewVideoFilename("audio_dial.yaml", "mp4"), "audio_dial_preview.mp4");
  assert.equal(buildPreviewVideoFilename("my scene.yaml", "webm"), "my_scene_preview.webm");

  // Friendly human-readable codec labels (zero raw MIME strings)
  assert.equal(formatPreviewCodecLabel("video/mp4;codecs=avc1"), "MP4 (H.264)");
  assert.equal(formatPreviewCodecLabel("video/mp4"), "MP4 (H.264)");
  assert.equal(formatPreviewCodecLabel("video/webm;codecs=vp9"), "WebM (VP9)");
  assert.equal(formatPreviewCodecLabel("video/webm;codecs=vp8"), "WebM (VP8)");
  assert.equal(formatPreviewCodecLabel("video/webm"), "WebM");

  // Unsupported fallbacks
  const noStream = checkVideoCaptureSupport({} as CapturableCanvasLike);
  assert.equal(noStream.supported, false);
  if (!noStream.supported) {
    assert.match(noStream.reason, /captureStream/i);
  }
  const fakeCanvas: CapturableCanvasLike = {
    captureStream: () => ({ getTracks: () => [] }) as unknown as MediaStream,
  };
  const noRecorder = checkVideoCaptureSupport(fakeCanvas, undefined);
  assert.equal(noRecorder.supported, false);
  if (!noRecorder.supported) {
    assert.match(noRecorder.reason, /MediaRecorder/i);
  }

  // Timeline duration resolution
  assert.deepEqual(resolvePreviewDurationSec({ frameStart: 0, frameEnd: 480, fps: 60 }), {
    durationSec: 8,
    hasTimelineDuration: true,
  });
  assert.deepEqual(resolvePreviewDurationSec({ frameStart: 0, frameEnd: 0, fps: 24 }), {
    durationSec: DEFAULT_PREVIEW_DURATION_SEC,
    hasTimelineDuration: false,
  });

  // Blender guide strings match verified repo CLI and zero em/en dashes
  const guide = buildBlenderRenderGuide("espresso_cup.yaml");
  assert.equal(guide.sceneFile, "espresso_cup.yaml");
  assert.match(guide.prerequisitesSummary, /Python 3\.11\+.*Blender 5\.0\+.*REDOLT_BLENDER_BIN/);
  assert.match(guide.installCommand, /pip install -e packages\/engine_ir -e packages\/engine_geometry -e packages\/engine_core/);
  assert.equal(guide.validateCommand, "redolt check espresso_cup.yaml --verify-geometry");
  assert.equal(guide.renderCommand, "redolt render espresso_cup.yaml");
  assert.match(guide.pathFallbackNote, /unzipped bundle folder/i);
  assert.match(guide.pathFallbackNote, /python -m engine_core\.cli/);
  const combinedText = [
    guide.prerequisitesSummary,
    guide.installCommand,
    guide.validateCommand,
    guide.renderCommand,
    guide.pathFallbackNote,
  ].join("\n");
  assert.equal(/[—–]/.test(combinedText), false);
});

test("preview-video: startCanvasPreviewCapture completes with blob and supports clean cancellation", async () => {
  let trackStopped = 0;
  const fakeCanvas: CapturableCanvasLike = {
    captureStream: () =>
      ({
        getTracks: () => [{ stop: () => { trackStopped += 1; } }],
      }) as unknown as MediaStream,
  };

  class FakeRecorder implements MediaRecorderLike {
    static instances: FakeRecorder[] = [];
    static isTypeSupported = (m: string) => m === "video/webm;codecs=vp9";
    state = "inactive";
    mimeType = "video/webm;codecs=vp9";
    ondataavailable: ((ev: { data?: Blob | null }) => void) | null = null;
    onstop: (() => void) | null = null;
    onerror: ((ev: { error?: unknown }) => void) | null = null;
    constructor(_stream: MediaStream, _opts?: { mimeType?: string }) {
      FakeRecorder.instances.push(this);
    }
    start() {
      this.state = "recording";
      setTimeout(() => {
        if (this.state === "recording") {
          this.ondataavailable?.({ data: new Blob(["hello"], { type: this.mimeType }) });
        }
      }, 20);
    }
    stop() {
      this.state = "inactive";
      this.onstop?.();
    }
  }

  // Successful capture
  const progressEvents: Array<[number, number]> = [];
  const cap1 = startCanvasPreviewCapture({
    canvas: fakeCanvas,
    sceneName: "demo_dial.yaml",
    durationSec: 0.5,
    recorderCtor: FakeRecorder as unknown as MediaRecorderConstructorLike,
    onProgress: (el, tot) => progressEvents.push([el, tot]),
  });
  const res1 = await cap1.promise;
  assert.equal(res1.filename, "demo_dial_preview.webm");
  assert.equal(res1.mimeType, "video/webm;codecs=vp9");
  assert.equal(res1.blob.size, 5);
  assert.ok(progressEvents.length >= 2);
  assert.equal(trackStopped, 1);

  // Cancelled capture aborts cleanly without returning a blob
  const cap2 = startCanvasPreviewCapture({
    canvas: fakeCanvas,
    sceneName: "demo_dial.yaml",
    durationSec: 2,
    recorderCtor: FakeRecorder as unknown as MediaRecorderConstructorLike,
  });
  cap2.cancel();
  await assert.rejects(cap2.promise, (err: unknown) => err instanceof PreviewRecordingCancelledError);
  assert.equal(trackStopped, 2);
});

test("ExportModalController: opens/closes cleanly, isolates recording state, restores playback, and renders Blender steps", async () => {
  class ModalStubNode {
    tagName: string;
    id = "";
    className = "";
    dataset: Record<string, string> = {};
    style: Record<string, string> = {};
    attributes = new Map<string, string>();
    classList = {
      set: new Set<string>(),
      add: (...c: string[]) => c.forEach((k) => this.classList.set.add(k)),
      remove: (...c: string[]) => c.forEach((k) => this.classList.set.delete(k)),
      toggle: (k: string, force?: boolean) => {
        if (force === undefined ? !this.classList.set.has(k) : force) {
          this.classList.set.add(k);
        } else {
          this.classList.set.delete(k);
        }
      },
      contains: (k: string) => this.classList.set.has(k),
    };
    children: ModalStubNode[] = [];
    listeners = new Map<string, Array<(ev: Record<string, unknown>) => void>>();
    textContent: string | null = "";
    type = "";
    hidden = false;
    disabled = false;
    constructor(tag: string) {
      this.tagName = tag.toUpperCase();
    }
    setAttribute(k: string, v: string) {
      this.attributes.set(k, v);
    }
    getAttribute(k: string) {
      return this.attributes.get(k) ?? null;
    }
    hasAttribute(k: string) {
      return this.attributes.has(k);
    }
    removeAttribute(k: string) {
      this.attributes.delete(k);
    }
    append(...nodes: ModalStubNode[]) {
      this.children.push(...nodes);
    }
    appendChild(node: ModalStubNode) {
      this.children.push(node);
      return node;
    }
    remove() {}
    showModal() {
      this.setAttribute("open", "");
    }
    close() {
      this.removeAttribute("open");
    }
    addEventListener(type: string, fn: (ev: Record<string, unknown>) => void) {
      const list = this.listeners.get(type) ?? [];
      list.push(fn);
      this.listeners.set(type, list);
    }
    dispatch(type: string, ev: Record<string, unknown> = {}) {
      let defaultPrevented = false;
      const evt = {
        target: this,
        preventDefault: () => {
          defaultPrevented = true;
        },
        ...ev,
      };
      for (const fn of this.listeners.get(type) ?? []) fn(evt);
      return !defaultPrevented;
    }
    click() {
      this.dispatch("click", { target: this });
    }
  }

  const fakeDoc = {
    body: new ModalStubNode("body"),
    createElement: (tag: string) => new ModalStubNode(tag),
  } as unknown as Document;

  let activeScene = "cinema_rig.yaml";
  let playbackCalls: string[] = [];
  const downloads: Array<{ filename: string; size: number }> = [];
  const copied: string[] = [];
  let bundleDownloads = 0;

  class QuickRecorder implements MediaRecorderLike {
    static isTypeSupported = (m: string) => m === "video/mp4;codecs=avc1";
    state = "inactive";
    mimeType = "video/mp4;codecs=avc1";
    ondataavailable: ((ev: { data?: Blob | null }) => void) | null = null;
    onstop: (() => void) | null = null;
    onerror: ((ev: { error?: unknown }) => void) | null = null;
    start() {
      this.state = "recording";
      this.ondataavailable?.({ data: new Blob(["mp4bytes"], { type: this.mimeType }) });
    }
    stop() {
      this.state = "inactive";
      this.onstop?.();
    }
  }

  const fakeCanvas = {
    width: 1280,
    height: 720,
    captureStream: () => ({ getTracks: () => [{ stop: () => {} }] }) as unknown as MediaStream,
  } as unknown as HTMLCanvasElement;

  const modal = new ExportModalController({
    getSceneFilename: () => activeScene,
    getTimelineState: () => ({
      hasCompiledScene: true,
      sceneName: "cinema_rig",
      durationSec: 0.5,
      fps: 24,
      frameStart: 0,
      frameEnd: 12,
      currentFrame: 7,
      playing: false,
    }),
    getCanvas: () => fakeCanvas,
    ensureCompiled: async () => true,
    startPlaybackFromZero: () => {
      playbackCalls.push("start:0");
      return { prevFrame: 7, prevPlaying: false };
    },
    restorePlaybackState: (f, p) => {
      playbackCalls.push(`restore:${f}:${p}`);
    },
    downloadBundleZip: async () => {
      bundleDownloads += 1;
      return {
        bundle: {
          sceneId: "cinema_rig",
          sceneFilename: "cinema_rig.yaml",
          zipFilename: "cinema_rig-bundle.zip",
          entries: [{ path: "cinema_rig.yaml", content: "scene: {}" }],
          files: [],
          missingPaths: [],
          rejectedPaths: [],
        },
      };
    },
    recorderCtor: QuickRecorder as unknown as MediaRecorderConstructorLike,
    triggerBlobDownload: (blob, filename) => downloads.push({ filename, size: blob.size }),
    copyText: async (text) => {
      copied.push(text);
    },
    documentTarget: fakeDoc,
  });

  const c = modal.getControls();
  const dlg = modal.getElement() as unknown as ModalStubNode;

  modal.open();
  assert.equal(modal.isOpen(), true);
  assert.equal(c.previewDurationEl.textContent, "0.5s (from scene timeline)");
  assert.equal(c.previewFormatEl.textContent, "MP4 (H.264)");
  assert.equal(c.checkCmdEl.textContent, "redolt check cinema_rig.yaml --verify-geometry");
  assert.equal(c.renderCmdEl.textContent, "redolt render cinema_rig.yaml");

  // Backdrop click closes modal when idle
  dlg.dispatch("click", { target: dlg });
  assert.equal(modal.isOpen(), false);

  // Switch to Blender tab & download bundle + copy commands
  modal.open("blender");
  assert.equal(c.browserPanel.hidden, true);
  assert.equal(c.blenderPanel.hidden, false);
  (c.zipDownloadBtn as unknown as ModalStubNode).click();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(bundleDownloads, 1);
  assert.match(c.zipStatusEl.textContent || "", /Downloaded cinema_rig-bundle\.zip/);
  (c.copyButtons[1].btn as unknown as ModalStubNode).click();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(copied[0], "redolt check cinema_rig.yaml --verify-geometry");

  // Reopening modal clears stale Option B download status
  modal.close();
  assert.equal(c.zipStatusEl.hidden, true);
  assert.equal(c.zipStatusEl.textContent, "");

  // Switch back to Browser tab and record preview video
  modal.open("browser");
  assert.equal(c.browserPanel.hidden, false);
  (c.previewDownloadBtn as unknown as ModalStubNode).click();
  await new Promise((r) => setTimeout(r, 30));

  // While recording, tabs/close are disabled, Escape cancel is blocked, and clearStatus is a no-op
  assert.equal(modal.isRecording(), true);
  assert.equal((c.closeBtn as unknown as ModalStubNode).disabled, true);
  assert.equal((c.blenderTabBtn as unknown as ModalStubNode).disabled, true);
  const escapeAllowed = dlg.dispatch("cancel", {});
  assert.equal(escapeAllowed, false);

  // Wait for 0.5s capture to finish
  await new Promise((r) => setTimeout(r, 560));
  assert.equal(modal.isRecording(), false);
  assert.equal(downloads.length, 1);
  assert.equal(downloads[0].filename, "cinema_rig_preview.mp4");
  assert.deepEqual(playbackCalls, ["start:0", "restore:7:false"]);
  assert.match(c.previewStatusEl.textContent || "", /Saved cinema_rig_preview\.mp4 \(0\.5s, MP4 \(H\.264\)\)\./);
  assert.equal(/video\/mp4|codecs=/.test(c.previewStatusEl.textContent || ""), false);

  // Switching active scene resets stale preview/zip status banners on refresh
  activeScene = "showcase_robot.yaml";
  modal.refreshContent();
  assert.equal(c.previewStatusEl.hidden, true);
  assert.equal(c.previewStatusEl.textContent, "");
  assert.equal(c.checkCmdEl.textContent, "redolt check showcase_robot.yaml --verify-geometry");

  // Cancelling an in-progress recording restores playback & allows closing cleanly (clearing cancelled status)
  playbackCalls = [];
  (c.previewDownloadBtn as unknown as ModalStubNode).click();
  await new Promise((r) => setTimeout(r, 30));
  assert.equal(modal.isRecording(), true);
  (c.previewCancelBtn as unknown as ModalStubNode).click();
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(modal.isRecording(), false);
  assert.equal(downloads.length, 1);
  assert.deepEqual(playbackCalls, ["start:0", "restore:7:false"]);
  assert.equal(c.previewStatusEl.textContent, "Recording cancelled.");
  modal.close();
  assert.equal(c.previewStatusEl.hidden, true);
  assert.equal(c.previewStatusEl.textContent, "");

  // Zero em/en dashes across ExportModal & preview-video source files
  const studioDir = fs.existsSync(path.join(process.cwd(), "package.json"))
    ? process.cwd()
    : path.resolve(process.cwd(), "apps/studio");
  const exportModalSrc = fs.readFileSync(path.join(studioDir, "src/ui/export-modal.ts"), "utf8");
  const previewVideoSrc = fs.readFileSync(path.join(studioDir, "src/export/preview-video.ts"), "utf8");
  assert.equal(/[—–]/.test(exportModalSrc), false);
  assert.equal(/[—–]/.test(previewVideoSrc), false);
});

test("runtime upgrade: regional Otari OAuth URLs, Connect US/EU buttons, and CSS rules match upstream", () => {
  const studioDir = fs.existsSync(path.join(process.cwd(), "package.json"))
    ? process.cwd()
    : path.resolve(process.cwd(), "apps/studio");
  const otariSrc = fs.readFileSync(path.join(studioDir, "public/runtime/otari-connect.js"), "utf8");
  const uiSrc = fs.readFileSync(path.join(studioDir, "public/runtime/ui.js"), "utf8");
  const pinSrc = fs.readFileSync(path.join(studioDir, "public/runtime/PIN"), "utf8");
  const cssSrc = fs.readFileSync(path.join(studioDir, "src/styles.css"), "utf8");

  assert.match(otariSrc, /static ISSUER = "https:\/\/api\.otari\.ai";/);
  assert.match(otariSrc, /static AUTHORIZE_URL = "https:\/\/api\.otari\.ai\/api\/v1\/oauth\/apps\/authorize";/);
  assert.match(otariSrc, /static TOKEN_URL = "https:\/\/api\.otari\.ai\/api\/v1\/oauth\/apps\/token";/);
  assert.match(otariSrc, /static EU_ISSUER = "https:\/\/eu\.api\.otari\.ai";/);
  assert.match(otariSrc, /static EU_AUTHORIZE_URL = "https:\/\/eu\.api\.otari\.ai\/api\/v1\/oauth\/apps\/authorize";/);
  assert.match(otariSrc, /static EU_TOKEN_URL = "https:\/\/eu\.api\.otari\.ai\/api\/v1\/oauth\/apps\/token";/);
  assert.equal(otariSrc.includes("https://otari.ai/api/v1/oauth/apps/authorize"), false);

  assert.match(uiSrc, /id="ns-connect-otari"/);
  assert.match(uiSrc, /id="ns-connect-otari-eu"/);
  assert.match(cssSrc, /#ns-connect-otari-eu/);
  assert.match(pinSrc, /commit: e6dff3da8360aa374c775ca04c8e79b584e14475/);
});
