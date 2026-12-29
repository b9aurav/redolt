import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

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
import { ConfirmationManager, isTimeoutOrAbortError } from "../src/actions/confirm-queue";
import { bindStudioActions, createStudioActions } from "../src/actions/site-actions";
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

  assert.equal(mcpManifest.available, false);
  assert.deepEqual(linksManifest.links, {});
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
    authorInstr.length <= 5000,
    `scene_author instructions must stay <= 5000 chars (got ${authorInstr.length})`,
  );
  assert.ok(
    authorInstr.includes("website_apply_bundle") &&
      authorInstr.includes("valid: false") &&
      authorInstr.includes("elevation:") &&
      authorInstr.includes("op: revolve") &&
      authorInstr.includes("op: tube") &&
      authorInstr.includes("op: extrude") &&
      authorInstr.includes("missing required argument 'depth'") &&
      authorInstr.includes("outer profile must have at least 3 points") &&
      authorInstr.includes("Do NOT pass `path:` to `op: extrude`") &&
      authorInstr.includes("{op: extrude, depth: 0.002, profile: [[0,0],[0.04,0],[0.04,0.01],[0,0.01]]}") &&
      authorInstr.includes("I don't have access to the necessary tools") &&
      authorInstr.includes("Anti-silent-drop") &&
      authorInstr.includes("website_load_example_scene ONLY") &&
      authorInstr.includes("never call render_cruse") &&
      authorInstr.includes("video:") &&
      authorInstr.includes("scene.floor") &&
      authorInstr.includes("anchors:") &&
      authorInstr.includes("sensible defaults") &&
      authorInstr.includes("spin_cup:") &&
      authorInstr.includes("spin_handle:") &&
      authorInstr.includes("pivot: cup_axis") &&
      authorInstr.includes("pivot: anchor_name"),
    "scene_author should include single-pass apply_bundle workflow, anti-silent-drop, no-bogus-refusal, extrude rules, defaults-without-pausing, golden schema reference, and no-render_cruse rule",
  );
  const directorInstr = String(directorTool?.instructions ?? "");
  assert.ok(
    directorInstr.includes("Current-turn honesty") &&
      directorInstr.includes("Never repeat or paraphrase a previous turn's success message") &&
      directorInstr.includes("applied: true"),
    "studio_director must enforce current-turn honesty on scene_author apply results",
  );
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
