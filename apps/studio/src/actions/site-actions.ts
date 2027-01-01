import type { ActivityTracker } from "../activity-tracker";
import { mergeSpatialMetadata } from "../catalog/metadata";
import {
  BUNDLED_EXAMPLES,
  type BundledExampleEntry,
  loadBundledModelSource,
  parseModelParams,
  parseOutputStemFromYaml,
  parseSceneImports,
  resolveSceneDisplayLabel,
} from "../catalog/models";
import {
  applyYamlPatchesToDocument,
  type YamlPatchDiff,
  type YamlPatchErrorCode,
} from "../catalog/yaml-patch";
export { BUNDLED_EXAMPLES, type BundledExampleEntry };
import { StudioTransport } from "../transport/studio-transport";
import type { StudioEditor } from "../ui/editor";
import type { CameraViewPreset, StudioViewport } from "../ui/viewport";
import {
  parseModelOverrides,
  validateModelOverridePath,
  validateScenePayloadLimits,
  validateYamlLimits,
} from "../worker/limits";
import type { Diagnostic, ModelInfo } from "../worker/protocol";

export type ModelCatalogEntry = ModelInfo;

export const MAX_CHECKS_PER_TURN = 2;

export interface TurnCheckLimiter {
  tryConsume: () => boolean;
  reset: () => void;
  getCount: () => number;
}

export function createTurnCheckLimiter(limit = MAX_CHECKS_PER_TURN): TurnCheckLimiter {
  let count = 0;
  return {
    tryConsume: () => {
      if (count >= limit) return false;
      count += 1;
      return true;
    },
    reset: () => {
      count = 0;
    },
    getCount: () => count,
  };
}

export interface StudioActionContext {
  editor: StudioEditor;
  viewport: StudioViewport;
  transport: StudioTransport;
  baseUrl: string;
  fallbackModels: ModelCatalogEntry[];
  examplesCatalog?: Record<string, BundledExampleEntry>;
  activity?: ActivityTracker;
  checkLimiter?: TurnCheckLimiter;
  onSceneLoaded?: (name: string) => void;
  onNotice?: (message: string, variant?: "warning" | "info") => void;
}

export interface ActionExecutionContext {
  callerOrigin?: string;
  confirmMutation?: (action: string, args: Record<string, unknown>) => Promise<boolean>;
}

export interface ActionDefinition {
  name: string;
  description: string;
  effect: "read" | "write" | "irreversible";
  availability?: "local-only" | "bridge";
  inputSchema: Record<string, unknown>;
  execute: (args: Record<string, unknown>, context?: ActionExecutionContext) => unknown | Promise<unknown>;
}

export interface ActionRegistryFacade {
  register: (definition: ActionDefinition) => void;
}

const CAMERA_PRESETS: CameraViewPreset[] = [
  "front",
  "back",
  "left",
  "right",
  "top",
  "three_quarter",
  "close",
  "medium",
  "wide",
  "reset",
];

function formatActionDiags(diags: Diagnostic[], defaultFile: string) {
  return diags.map((d) => ({
    ...d,
    file: d.file ?? defaultFile,
    col: d.column,
  }));
}

type DraftValidationResult =
  | {
      ok: true;
      valid: true;
      warnings: ReturnType<typeof formatActionDiags>;
      diagnostics: ReturnType<typeof formatActionDiags>;
      spatialSummary?: unknown;
    }
  | {
      ok: false;
      applied: false;
      valid: false;
      reason: string;
      retry_after_ms?: number;
      message: string;
      errors: ReturnType<typeof formatActionDiags>;
      warnings: ReturnType<typeof formatActionDiags>;
      diagnostics: ReturnType<typeof formatActionDiags>;
    };

async function runIsolatedDraftValidation(
  ctx: StudioActionContext,
  opts: {
    targetSceneYaml: string;
    hasSceneYaml: boolean;
    sceneFilename: string;
    modelEntries: Array<{ path: string; yaml: string }>;
    candidateOverrides: Record<string, string>;
    caller: string;
  },
): Promise<DraftValidationResult> {
  const limitCheck = validateScenePayloadLimits(opts.targetSceneYaml, opts.candidateOverrides);
  if (!limitCheck.ok) {
    const msg = limitCheck.detail ?? limitCheck.message ?? "Bundle exceeds Studio limits.";
    return {
      ok: false,
      applied: false,
      valid: false,
      reason: limitCheck.reason ?? "E_LIMIT_EXCEEDED",
      message: msg,
      errors: [
        {
          code: "E_LIMIT_EXCEEDED",
          severity: "error",
          file: opts.sceneFilename,
          line: 1,
          column: 1,
          col: 1,
          path: "<root>",
          message: msg,
        },
      ],
      warnings: [],
      diagnostics: [],
    };
  }

  const runIsolatedCheck = async (yamlToCheck: string, fileLabel: string) => {
    const fn = () =>
      ctx.transport.check(yamlToCheck, {
        verifyGeometry: true,
        fileLabel,
        caller: opts.caller,
        modelOverrides: Object.keys(opts.candidateOverrides).length > 0 ? opts.candidateOverrides : undefined,
      });
    return ctx.activity
      ? await ctx.activity.run("check", `Checking ${fileLabel}…`, fn, { file: fileLabel })
      : await fn();
  };

  const importedPaths = new Set(
    parseSceneImports(opts.targetSceneYaml).map((p) => p.trim().replace(/^\.\//, "")),
  );
  const unimportedModels = opts.modelEntries.filter((entry) => !importedPaths.has(entry.path));

  const allErrors: ReturnType<typeof formatActionDiags> = [];
  const allWarnings: ReturnType<typeof formatActionDiags> = [];
  const allDiagnostics: ReturnType<typeof formatActionDiags> = [];
  let checkFailedReason: string | undefined;
  let retryAfterMs: number | undefined;
  let checkDetail: string | undefined;
  let lastSpatialSummary: unknown;

  const collectResult = (res: Awaited<ReturnType<typeof runIsolatedCheck>>, fileLabel: string) => {
    const formatted = formatActionDiags(res.diagnostics, fileLabel);
    allDiagnostics.push(...formatted);
    allErrors.push(...formatted.filter((d) => d.severity === "error"));
    allWarnings.push(...formatted.filter((d) => d.severity === "warning"));
    if (res.spatialSummary !== undefined) {
      lastSpatialSummary = res.spatialSummary;
    }
    if (!res.ok) {
      checkFailedReason = checkFailedReason ?? res.reason ?? "E_INTERNAL";
      retryAfterMs = retryAfterMs ?? res.retry_after_ms;
      checkDetail = checkDetail ?? res.detail;
    } else if (!res.valid && !checkFailedReason) {
      checkFailedReason = res.reason ?? "E_SCHEMA";
      checkDetail = checkDetail ?? res.detail;
    }
  };

  if (opts.hasSceneYaml || unimportedModels.length < opts.modelEntries.length || opts.modelEntries.length === 0) {
    const mainRes = await runIsolatedCheck(opts.targetSceneYaml, opts.sceneFilename);
    collectResult(mainRes, opts.sceneFilename);
  }

  if (unimportedModels.length > 0 && !checkFailedReason) {
    const probeImports = unimportedModels.map((m) => `  - ${m.path}`).join("\n");
    const probeObjects = unimportedModels
      .map((m, idx) => {
        const declared = m.yaml.match(/^\s*model:\s*([A-Za-z0-9_-]+)/m)?.[1];
        const modelId = declared ?? m.path.slice("models/".length, -".model.yaml".length);
        return `  probe_${idx}: {use: ${modelId}, position: [${idx * 2}, 0, 0]}`;
      })
      .join("\n");
    const probeYaml = [
      "video: {length: 2s, fps: 24, size: 640x480, quality: low, seed: 1}",
      "import:",
      probeImports,
      "objects:",
      probeObjects,
      "scene: {light: studio_soft}",
      "camera: {view: three_quarter, shot: medium, fit: box, look_at: probe_0}",
      "output: probe.mp4",
      "",
    ].join("\n");
    const probeRes = await runIsolatedCheck(probeYaml, unimportedModels[0].path);
    collectResult(probeRes, unimportedModels[0].path);
  }

  if (checkFailedReason || allErrors.length > 0) {
    return {
      ok: false,
      applied: false,
      valid: false,
      reason: checkFailedReason ?? "E_SCHEMA",
      retry_after_ms: retryAfterMs,
      message:
        checkDetail ??
        allErrors[0]?.message ??
        allDiagnostics[0]?.message ??
        "YAML failed validation.",
      errors: allErrors,
      warnings: allWarnings,
      diagnostics: allDiagnostics,
    };
  }

  return {
    ok: true,
    valid: true,
    warnings: allWarnings,
    diagnostics: allDiagnostics,
    spatialSummary: lastSpatialSummary,
  };
}

const MAX_APPLY_BUNDLE_SUMMARY_CHARS = 160;

export function buildApplyBundleFallbackSummary(
  files: Array<{ path: string; isNew?: boolean }>,
): string {
  if (files.length === 0) {
    return "Apply bundle update";
  }
  if (files.length === 1) {
    const file = files[0];
    return `${file.isNew ? "Create" : "Update"} ${file.path}`;
  }
  return `Apply ${files.length} files (${files.map((f) => f.path).join(", ")})`;
}

export function normalizeApplyBundleSummary(
  rawSummary: unknown,
  files: Array<{ path: string; isNew?: boolean }>,
): string {
  const trimmed = typeof rawSummary === "string" ? rawSummary.trim() : "";
  if (!trimmed) {
    return buildApplyBundleFallbackSummary(files);
  }
  if (trimmed.length <= MAX_APPLY_BUNDLE_SUMMARY_CHARS) {
    return trimmed;
  }
  return `${trimmed.slice(0, MAX_APPLY_BUNDLE_SUMMARY_CHARS - 1).trimEnd()}…`;
}

export function pickSceneYamlArg(
  args: Record<string, unknown>,
): { ok: true; value: string | undefined } | { ok: false; message: string } {
  const raw = args.scene_yaml !== undefined ? args.scene_yaml : args.sceneYaml;
  if (raw !== undefined && typeof raw !== "string") {
    return { ok: false, message: "scene_yaml must be a string when provided." };
  }
  return { ok: true, value: raw };
}

export function buildPatchSummary(fileCount: number, patchCount: number): string {
  const fileLabel = fileCount === 1 ? "file" : "files";
  const editLabel = patchCount === 1 ? "edit" : "edits";
  return `Patch ${fileCount} ${fileLabel} (${patchCount} ${editLabel})`;
}

export interface PatchPreviewFailure {
  ok: false;
  applied: false;
  valid: false;
  code: YamlPatchErrorCode;
  reason: YamlPatchErrorCode;
  file: string;
  path: string;
  message: string;
  errors: Array<Record<string, unknown>>;
  warnings: Array<Record<string, unknown>>;
  diagnostics: Array<Record<string, unknown>>;
}

export interface SyncPatchPreviewSuccess {
  ok: true;
  sceneFilename: string;
  hasScenePatch: boolean;
  nextSceneYaml: string;
  patchedModels: Array<{ path: string; yaml: string }>;
  patchedFiles: string[];
  diffs: YamlPatchDiff[];
  summary: string;
  patchCount: number;
}

function patchFailureResult(
  code: YamlPatchErrorCode,
  file: string,
  path: string,
  message: string,
): PatchPreviewFailure {
  return {
    ok: false,
    applied: false,
    valid: false,
    code,
    reason: code,
    file,
    path,
    message,
    errors: [],
    warnings: [],
    diagnostics: [],
  };
}

function normalizePatchTargetFile(
  rawFile: unknown,
  sceneFilename: string,
):
  | { ok: true; kind: "scene" | "model"; canonical: string }
  | { ok: false; code: YamlPatchErrorCode; file: string; message: string } {
  if (typeof rawFile !== "string" || !rawFile.trim()) {
    return {
      ok: false,
      code: "E_INVALID_ARGS",
      file: String(rawFile ?? ""),
      message: "Each patch requires a non-empty target 'file'.",
    };
  }
  const rawTrimmed = rawFile.trim();
  if (rawTrimmed.startsWith("/") || rawTrimmed.includes("\\") || rawTrimmed.includes("..")) {
    return {
      ok: false,
      code: "E_INVALID_PATH",
      file: rawTrimmed,
      message: `Invalid target file path '${rawTrimmed}'.`,
    };
  }
  const cleaned = rawTrimmed.replace(/^\.\//, "");
  if (cleaned === sceneFilename) {
    return { ok: true, kind: "scene", canonical: sceneFilename };
  }
  const modelCheck = validateModelOverridePath(cleaned);
  if (modelCheck.ok) {
    return { ok: true, kind: "model", canonical: modelCheck.normalized };
  }
  return {
    ok: false,
    code: "E_FILE_NOT_FOUND",
    file: cleaned,
    message: `Target file '${cleaned}' was not found in the active workspace.`,
  };
}

export function previewYamlPatchesSync(
  snapshot: {
    sceneFilename: string;
    sceneYaml: string;
    getModelYaml: (relPath: string) => string | null;
    hasWorkspaceModel?: (relPath: string) => boolean;
  },
  rawPatches: unknown,
): SyncPatchPreviewSuccess | PatchPreviewFailure {
  if (!Array.isArray(rawPatches) || rawPatches.length === 0) {
    return patchFailureResult(
      "E_INVALID_ARGS",
      snapshot.sceneFilename,
      "<patches>",
      "patches must be a non-empty array of { file, path, value } objects.",
    );
  }
  if (rawPatches.length > 40) {
    return patchFailureResult(
      "E_INVALID_ARGS",
      snapshot.sceneFilename,
      "<patches>",
      "Too many patches in one call (maximum 40).",
    );
  }

  const importedModels = new Set(parseSceneImports(snapshot.sceneYaml));
  const grouped = new Map<
    string,
    { kind: "scene" | "model"; ops: Array<{ path: string; value: unknown }> }
  >();

  for (const item of rawPatches) {
    if (!item || typeof item !== "object" || Array.isArray(item)) {
      return patchFailureResult(
        "E_INVALID_ARGS",
        snapshot.sceneFilename,
        "<patches>",
        "Each patch entry must be an object with { file, path, value }.",
      );
    }
    const rec = item as Record<string, unknown>;
    const target = normalizePatchTargetFile(rec.file, snapshot.sceneFilename);
    if (!target.ok) {
      return patchFailureResult(target.code, target.file, String(rec.path ?? ""), target.message);
    }
    if (typeof rec.path !== "string" || !rec.path.trim()) {
      return patchFailureResult(
        "E_INVALID_PATH",
        target.canonical,
        String(rec.path ?? ""),
        "Each patch requires a non-empty dot-separated 'path'.",
      );
    }
    if (!Object.hasOwn(rec, "value")) {
      return patchFailureResult(
        "E_INVALID_ARGS",
        target.canonical,
        rec.path.trim(),
        "Each patch requires a 'value' field.",
      );
    }
    if (target.kind === "model") {
      const inWorkspace =
        importedModels.has(target.canonical) ||
        snapshot.getModelYaml(target.canonical) !== null ||
        Boolean(snapshot.hasWorkspaceModel?.(target.canonical));
      if (!inWorkspace) {
        return patchFailureResult(
          "E_FILE_NOT_FOUND",
          target.canonical,
          rec.path.trim(),
          `Model '${target.canonical}' is not loaded or imported in the active workspace.`,
        );
      }
    }

    let bucket = grouped.get(target.canonical);
    if (!bucket) {
      bucket = { kind: target.kind, ops: [] };
      grouped.set(target.canonical, bucket);
    }
    bucket.ops.push({ path: rec.path.trim(), value: rec.value });
  }

  let hasScenePatch = false;
  let nextSceneYaml = snapshot.sceneYaml;
  const patchedModels: Array<{ path: string; yaml: string }> = [];
  const patchedFiles: string[] = [];
  const allDiffs: YamlPatchDiff[] = [];

  for (const [file, group] of grouped.entries()) {
    const initialYaml =
      group.kind === "scene" ? snapshot.sceneYaml : snapshot.getModelYaml(file);
    if (initialYaml === null) {
      return patchFailureResult(
        "E_FILE_NOT_FOUND",
        file,
        group.ops[0]?.path ?? "",
        `Target file '${file}' could not be read from the workspace.`,
      );
    }
    const applied = applyYamlPatchesToDocument(group.kind, file, initialYaml, group.ops);
    if (!applied.ok) {
      return patchFailureResult(applied.code, applied.file, applied.path, applied.message);
    }
    patchedFiles.push(file);
    allDiffs.push(...applied.diffs);
    if (group.kind === "scene") {
      hasScenePatch = true;
      nextSceneYaml = applied.yaml;
    } else {
      patchedModels.push({ path: file, yaml: applied.yaml });
    }
  }

  return {
    ok: true,
    sceneFilename: snapshot.sceneFilename,
    hasScenePatch,
    nextSceneYaml,
    patchedModels,
    patchedFiles,
    diffs: allDiffs,
    summary: buildPatchSummary(patchedFiles.length, rawPatches.length),
    patchCount: rawPatches.length,
  };
}

export function createStudioActions(ctx: StudioActionContext): ActionDefinition[] {
  const examplesCatalog = ctx.examplesCatalog ?? BUNDLED_EXAMPLES;
  const exampleEnum: string[] = Object.keys(examplesCatalog);
  const encoder = new TextEncoder();
  const checkLimiter = ctx.checkLimiter ?? createTurnCheckLimiter();
  let mutationLock: Promise<void> = Promise.resolve();
  const withMutationLock = async <T>(fn: () => Promise<T>): Promise<T> => {
    const prev = mutationLock;
    let release!: () => void;
    mutationLock = new Promise<void>((resolve) => {
      release = resolve;
    });
    await prev;
    try {
      return await fn();
    } finally {
      release();
    }
  };

  const getSceneYaml: ActionDefinition = {
    name: "get_scene_yaml",
    description:
      "Read the active scene YAML text, filename, version, line count, and byte length from the editor. Call this before editing YAML or answering questions about the current scene.",
    effect: "read",
    inputSchema: {
      type: "object",
      properties: {},
      additionalProperties: false,
    },
    execute: () => {
      const yaml = ctx.editor.getYaml();
      return {
        ok: true,
        filename: ctx.editor.getFilename(),
        version: ctx.editor.getVersion(),
        line_count: ctx.editor.getLineCount(),
        byte_length: encoder.encode(yaml).length,
        yaml,
      };
    },
  };

  const formatDiags = formatActionDiags;

  const reportApplyFailure = (err: unknown, fallbackMsg: string) => {
    const detail = err instanceof Error ? err.message : String(err || fallbackMsg);
    ctx.editor.setStatusError?.("Apply failed");
    ctx.onNotice?.(`Failed to update editor/viewport: ${detail}`, "warning");
    return {
      ok: false,
      applied: false,
      valid: true,
      reason: "E_APPLY_FAILED",
      message: detail || fallbackMsg,
    };
  };

  const runIsolatedBundleValidation = (opts: {
    targetSceneYaml: string;
    hasSceneYaml: boolean;
    sceneFilename: string;
    modelEntries: Array<{ path: string; yaml: string }>;
    candidateOverrides: Record<string, string>;
    caller: string;
  }) => runIsolatedDraftValidation(ctx, opts);

  const getModelYaml: ActionDefinition = {
    name: "get_model_yaml",
    description:
      "Read a parametric .model.yaml file (e.g. 'models/audio_console.model.yaml'). Returns unsaved editor tab buffer when modified locally, otherwise the bundled source text.",
    effect: "read",
    inputSchema: {
      type: "object",
      additionalProperties: false,
      required: ["path"],
      properties: {
        path: {
          type: "string",
          minLength: 1,
          maxLength: 160,
          description: "Relative model path under models/, e.g. 'models/audio_console.model.yaml'.",
        },
      },
    },
    execute: async (args) => {
      const pathCheck = validateModelOverridePath(String(args.path ?? ""));
      if (!pathCheck.ok) {
        return {
          ok: false,
          reason: "E_INVALID_PATH",
          message: pathCheck.detail,
        };
      }
      const normPath = pathCheck.normalized;
      let yaml = ctx.editor.getModelYaml(normPath);
      if (yaml === null) {
        yaml = await loadBundledModelSource(ctx.baseUrl, normPath);
      }
      if (yaml === null) {
        return {
          ok: false,
          reason: "E_MODEL_NOT_FOUND",
          message: `Model '${normPath}' was not found in active tabs or bundled models.`,
        };
      }
      const lines = yaml === "" ? 0 : yaml.split(/\r?\n/).length;
      return {
        ok: true,
        path: normPath,
        params: parseModelParams(yaml),
        dirty: ctx.editor.isModelDirty(normPath),
        line_count: lines,
        byte_length: encoder.encode(yaml).length,
        yaml,
      };
    },
  };

  const checkScene: ActionDefinition = {
    name: "check_scene",
    description:
      "Run deterministic Stage 1 Redolt YAML + spatial validation across scene YAML and optional model_overrides in one compiler pass (enforces 64 KB / 1,500-line / nesting limits). Does not modify editor or viewport state.",
    effect: "read",
    inputSchema: {
      type: "object",
      properties: {
        yaml: {
          type: "string",
          minLength: 1,
          maxLength: 65536,
          description: "Optional scene YAML text to validate. Defaults to the active editor scene YAML when omitted.",
        },
        model_overrides: {
          type: "array",
          minItems: 0,
          maxItems: 16,
          description:
            "Optional list of {path, yaml} model overrides ('models/<name>.model.yaml') to validate alongside the scene YAML in one pass.",
          items: {
            type: "object",
            additionalProperties: false,
            required: ["path", "yaml"],
            properties: {
              path: {
                type: "string",
                minLength: 1,
                maxLength: 160,
                description: "Relative model path under models/, e.g. 'models/audio_console.model.yaml'.",
              },
              yaml: {
                type: "string",
                minLength: 1,
                maxLength: 65536,
                description: "Full .model.yaml text for that path.",
              },
            },
          },
        },
        verify_geometry: {
          type: "boolean",
          description: "When true, also verify mesh_recipe manifold geometry.",
        },
      },
      additionalProperties: false,
    },
    execute: async (args, callCtx) => {
      // Increment synchronously before awaiting so parallel batches in one turn cannot bypass the cap.
      if (!checkLimiter.tryConsume()) {
        return {
          ok: false,
          applied: false,
          valid: false,
          code: "E_CHECK_LIMIT",
          reason: "E_CHECK_LIMIT",
          message:
            "website_check_scene is limited to 2 calls per turn. Stop re-checking and call website_patch_yaml or website_apply_bundle directly (both validate before opening the confirmation modal), or explain the blocker.",
          errors: [],
          warnings: [],
          diagnostics: [],
        };
      }
      const fileLabel = ctx.editor.getFilename();
      const candidate = typeof args.yaml === "string" ? args.yaml : ctx.editor.getYaml();
      const caller = callCtx?.callerOrigin || "local";

      const parsedOverrides = parseModelOverrides(args.model_overrides);
      if (!parsedOverrides.ok) {
        return {
          ok: false,
          valid: false,
          reason: parsedOverrides.reason,
          message: parsedOverrides.message,
          diagnostics: parsedOverrides.badKey
            ? [
                {
                  code: parsedOverrides.reason,
                  severity: "error",
                  file: parsedOverrides.badKey,
                  line: 1,
                  column: 1,
                  col: 1,
                  path: "model_overrides",
                  message: parsedOverrides.message,
                },
              ]
            : [],
        };
      }

      const mergedOverrides: Record<string, string> = {
        ...(caller === "local" ? ctx.editor.getModelOverrides() : {}),
        ...parsedOverrides.overrides,
      };

      const activeOverrides =
        Object.keys(mergedOverrides).length > 0 ? mergedOverrides : undefined;
      const limitCheck = activeOverrides
        ? validateScenePayloadLimits(candidate, activeOverrides)
        : validateYamlLimits(candidate);
      if (!limitCheck.ok) {
        const msg = limitCheck.detail ?? limitCheck.message ?? "YAML limit exceeded.";
        return {
          ok: false,
          valid: false,
          reason: limitCheck.reason ?? "E_LIMIT_EXCEEDED",
          message: msg,
          diagnostics: [
            {
              code: "E_LIMIT_EXCEEDED",
              severity: "error",
              file: fileLabel,
              line: 1,
              column: 1,
              col: 1,
              path: "<root>",
              message: msg,
            },
          ],
        };
      }

      const runCheck = () =>
        ctx.transport.check(candidate, {
          verifyGeometry: Boolean(args.verify_geometry),
          fileLabel,
          caller,
          modelOverrides: activeOverrides,
        });
      const res = ctx.activity
        ? await ctx.activity.run("check", `Checking ${fileLabel}…`, runCheck, { file: fileLabel })
        : await runCheck();

      if (!res.ok) {
        return {
          ok: false,
          valid: false,
          reason: res.reason ?? "E_INTERNAL",
          retry_after_ms: res.retry_after_ms,
          message: res.detail ?? res.diagnostics[0]?.message ?? "Check did not complete.",
          diagnostics: formatDiags(res.diagnostics, fileLabel),
        };
      }

      const formatted = formatDiags(res.diagnostics, fileLabel);
      return {
        ok: true,
        valid: Boolean(res.valid),
        errors: formatted.filter((d) => d.severity === "error"),
        warnings: formatted.filter((d) => d.severity === "warning"),
        diagnostics: formatted,
        spatial_summary: res.spatialSummary,
        elapsed_ms: res.elapsedMs,
      };
    },
  };

  const listAvailableModels: ActionDefinition = {
    name: "list_available_models",
    description:
      "List all bundled, custom in-session, and built-in parametric .model.yaml models available in Redolt Studio along with their configurable parameter names.",
    effect: "read",
    inputSchema: {
      type: "object",
      properties: {},
      additionalProperties: false,
    },
    execute: async () => {
      const overrides = ctx.editor.getModelOverrides();
      const customModels = ctx.editor.getCustomModels?.() ?? [];
      const baseModels =
        ctx.transport.getState() === "READY"
          ? await ctx.transport.listModels(overrides)
          : ctx.fallbackModels;
      const merged = new Map<string, ModelCatalogEntry>();
      for (const m of baseModels.length > 0 ? baseModels : ctx.fallbackModels) {
        merged.set(m.path, m);
      }
      for (const cm of customModels) {
        if (!merged.has(cm.path)) {
          merged.set(cm.path, cm);
        }
      }
      return {
        ok: true,
        models: Array.from(merged.values()),
      };
    },
  };

  const getSceneMetadata: ActionDefinition = {
    name: "get_scene_metadata",
    description:
      "Read active compiled scene metadata from the viewport: objects, bounding box extents in meters, cameras, active camera preset, lights, and video dimensions/fps.",
    effect: "read",
    inputSchema: {
      type: "object",
      properties: {},
      additionalProperties: false,
    },
    execute: () => {
      const meta = ctx.viewport.getMetadata();
      if (!meta) {
        return {
          ok: false,
          reason: "E_NOT_READY",
          retry_after_ms: 1000,
          message: "Scene IR is still loading.",
        };
      }
      return {
        ok: true,
        ...mergeSpatialMetadata(meta, ctx.transport.getLastSpatialSummary()),
      };
    },
  };

  const setCameraView: ActionDefinition = {
    name: "set_camera_view",
    description:
      "Switch the 3D preview camera preset (front, back, left, right, top, three_quarter, close, medium, wide, or reset). Reversible UI-only viewport operation; never modifies YAML.",
    effect: "write",
    inputSchema: {
      type: "object",
      additionalProperties: false,
      required: ["view"],
      properties: {
        view: {
          type: "string",
          enum: CAMERA_PRESETS,
          description: "Camera preset to apply or 'reset' to restore the shot camera.",
        },
      },
    },
    execute: (args) => {
      const view = String(args.view) as CameraViewPreset;
      if (!CAMERA_PRESETS.includes(view)) {
        return {
          ok: false,
          reason: "E_INVALID_VIEW",
          message: `Unsupported camera preset '${String(args.view)}'.`,
        };
      }
      return ctx.viewport.setCameraView(view);
    },
  };

  const updateSceneYaml: ActionDefinition = {
    name: "update_scene_yaml",
    description:
      "Validate, compile, and apply updated scene YAML to the editor and live 3D viewport after visitor confirmation. Enforces 64 KB / 1,500-line / nesting limits.",
    effect: "irreversible",
    inputSchema: {
      type: "object",
      additionalProperties: false,
      required: ["yaml"],
      properties: {
        yaml: {
          type: "string",
          minLength: 1,
          maxLength: 65536,
          description: "Full replacement YAML scene text.",
        },
        summary: {
          type: "string",
          minLength: 1,
          maxLength: 200,
          description: "Short plain-language summary of what changed.",
        },
      },
    },
    execute: async (args, callCtx) => {
      const nextYaml = String(args.yaml ?? "");
      const limitCheck = validateYamlLimits(nextYaml);
      if (!limitCheck.ok) {
        return {
          ok: false,
          reason: limitCheck.reason ?? "E_LIMIT_EXCEEDED",
          message: limitCheck.detail ?? limitCheck.message,
        };
      }

      const caller = callCtx?.callerOrigin || "local";
      const modelOverrides = caller === "local" ? ctx.editor.getModelOverrides() : {};
      const combinedLimit = validateScenePayloadLimits(nextYaml, modelOverrides);
      if (!combinedLimit.ok) {
        return {
          ok: false,
          applied: false,
          valid: false,
          reason: combinedLimit.reason ?? "E_LIMIT_EXCEEDED",
          message: combinedLimit.detail ?? combinedLimit.message,
        };
      }

      if (callCtx?.confirmMutation) {
        const precheck = await runIsolatedBundleValidation({
          targetSceneYaml: nextYaml,
          hasSceneYaml: true,
          sceneFilename: ctx.editor.getFilename(),
          modelEntries: [],
          candidateOverrides: modelOverrides,
          caller,
        });
        if (!precheck.ok) {
          return precheck;
        }
        const confirmed = await callCtx.confirmMutation("update_scene_yaml", args);
        if (!confirmed) {
          return {
            ok: false,
            applied: false,
            reason: "user_declined",
            message: "Visitor declined update_scene_yaml confirmation.",
          };
        }
      }

      return withMutationLock(async () => {
        const latestOverrides = caller === "local" ? ctx.editor.getModelOverrides() : undefined;
        const latestCombinedLimit = validateScenePayloadLimits(nextYaml, latestOverrides);
        if (!latestCombinedLimit.ok) {
          return {
            ok: false,
            applied: false,
            reason: latestCombinedLimit.reason ?? "E_LIMIT_EXCEEDED",
            message: latestCombinedLimit.detail ?? latestCombinedLimit.message,
          };
        }

        const sceneFilename = ctx.editor.getFilename();
        const runCompile = () =>
          ctx.transport.compile(nextYaml, {
            fileLabel: sceneFilename,
            caller,
            modelOverrides: latestOverrides,
          });
        const compiled = ctx.activity
          ? await ctx.activity.run("compile", `Compiling ${sceneFilename}…`, runCompile, { file: sceneFilename })
          : await runCompile();

        if (!compiled.ok || !compiled.ir || !compiled.meshes) {
          const formatted = formatDiags(compiled.diagnostics, sceneFilename);
          return {
            ok: false,
            applied: false,
            valid: false,
            reason: compiled.reason ?? "E_SCHEMA",
            retry_after_ms: compiled.retry_after_ms,
            message:
              compiled.detail ??
              compiled.diagnostics[0]?.message ??
              "Scene YAML failed compilation.",
            errors: formatted.filter((d) => d.severity === "error"),
            warnings: formatted.filter((d) => d.severity === "warning"),
            diagnostics: formatted,
          };
        }

        try {
          const version = ctx.editor.setYaml(nextYaml, undefined, { activateTab: true });
          if (ctx.editor.getYaml() !== nextYaml) {
            throw new Error(`Editor scene buffer '${sceneFilename}' did not reflect updated YAML.`);
          }
          const sceneLabel =
            typeof ctx.editor.getDisplaySceneName === "function"
              ? ctx.editor.getDisplaySceneName()
              : resolveSceneDisplayLabel({ yamlText: nextYaml });
          const loadVp = () =>
            ctx.viewport.loadCompiledScene(
              sceneLabel,
              compiled.ir!,
              compiled.meshes!,
            );
          if (ctx.activity) {
            await ctx.activity.run("compile", `Compiling ${sceneFilename}…`, loadVp, { file: sceneFilename });
          } else {
            await loadVp();
          }
          ctx.editor.setDiagnostics(compiled.diagnostics, "Compiler Ready");
          const formatted = formatDiags(compiled.diagnostics, ctx.editor.getFilename());

          return {
            ok: true,
            applied: true,
            filename: ctx.editor.getFilename(),
            version,
            line_count: latestCombinedLimit.lines,
            byte_length: latestCombinedLimit.bytes,
            object_count: compiled.ir.objects.length,
            errors: formatted.filter((d) => d.severity === "error"),
            warnings: formatted.filter((d) => d.severity === "warning"),
            diagnostics: formatted,
            spatial_summary: compiled.spatialSummary,
            elapsed_ms: compiled.elapsedMs,
            summary: typeof args.summary === "string" ? args.summary : null,
          };
        } catch (err) {
          return reportApplyFailure(err, "Failed to sync scene YAML or viewport.");
        }
      });
    },
  };

  const updateModelYaml: ActionDefinition = {
    name: "update_model_yaml",
    description:
      "Validate, compile, and create or update a models/<slug>.model.yaml file in Redolt Studio after visitor confirmation (upsert). Enforces lowercase models/<slug>.model.yaml allowlist and combined 64 KB / 1,500-line limits.",
    effect: "irreversible",
    availability: "local-only",
    inputSchema: {
      type: "object",
      additionalProperties: false,
      required: ["path", "yaml"],
      properties: {
        path: {
          type: "string",
          minLength: 1,
          maxLength: 160,
          description: "Relative model path under models/, e.g. 'models/custom_knob.model.yaml'.",
        },
        yaml: {
          type: "string",
          minLength: 1,
          maxLength: 65536,
          description: "Full .model.yaml content to create or replace.",
        },
        summary: {
          type: "string",
          minLength: 1,
          maxLength: 200,
          description: "Short plain-language summary of what changed or was created.",
        },
      },
    },
    execute: async (args, callCtx) => {
      const pathCheck = validateModelOverridePath(String(args.path ?? ""));
      if (!pathCheck.ok) {
        return {
          ok: false,
          applied: false,
          reason: "E_INVALID_PATH",
          message: pathCheck.detail,
        };
      }
      const normPath = pathCheck.normalized;
      const nextModelYaml = String(args.yaml ?? "");
      const sceneYaml = ctx.editor.getYaml();
      const candidateOverrides = {
        ...ctx.editor.getModelOverrides(),
        [normPath]: nextModelYaml,
      };

      const limitCheck = validateScenePayloadLimits(sceneYaml, candidateOverrides);
      if (!limitCheck.ok) {
        return {
          ok: false,
          applied: false,
          valid: false,
          path: normPath,
          reason: limitCheck.reason ?? "E_LIMIT_EXCEEDED",
          message: limitCheck.detail ?? limitCheck.message,
        };
      }

      const caller = callCtx?.callerOrigin || "local";
      if (callCtx?.confirmMutation) {
        const precheck = await runIsolatedBundleValidation({
          targetSceneYaml: sceneYaml,
          hasSceneYaml: false,
          sceneFilename: ctx.editor.getFilename(),
          modelEntries: [{ path: normPath, yaml: nextModelYaml }],
          candidateOverrides: candidateOverrides,
          caller,
        });
        if (!precheck.ok) {
          return {
            ...precheck,
            created: false,
            path: normPath,
          };
        }
        const confirmed = await callCtx.confirmMutation("update_model_yaml", {
          ...args,
          path: normPath,
        });
        if (!confirmed) {
          return {
            ok: false,
            applied: false,
            created: false,
            path: normPath,
            reason: "user_declined",
            message: "Visitor declined update_model_yaml confirmation.",
          };
        }
      }

      return withMutationLock(async () => {
        const baseline = await loadBundledModelSource(ctx.baseUrl, normPath);
        const existedBefore =
          (ctx.editor.hasModel?.(normPath) ?? Boolean(ctx.editor.getModelYaml(normPath))) ||
          baseline !== null;
        const latestSceneYaml = ctx.editor.getYaml();
        const latestCandidateOverrides = {
          ...ctx.editor.getModelOverrides(),
          [normPath]: nextModelYaml,
        };
        const latestModelLimit = validateScenePayloadLimits(latestSceneYaml, latestCandidateOverrides);
        if (!latestModelLimit.ok) {
          return {
            ok: false,
            applied: false,
            path: normPath,
            reason: latestModelLimit.reason ?? "E_LIMIT_EXCEEDED",
            message: latestModelLimit.detail ?? latestModelLimit.message,
          };
        }

        const runModelCompile = () =>
          ctx.transport.compile(latestSceneYaml, {
            fileLabel: ctx.editor.getFilename(),
            caller,
            modelOverrides: latestCandidateOverrides,
          });
        const compiled = ctx.activity
          ? await ctx.activity.run("compile", `Compiling ${normPath}…`, runModelCompile, { file: normPath })
          : await runModelCompile();

        if (!compiled.ok || !compiled.ir || !compiled.meshes) {
          const formatted = formatDiags(compiled.diagnostics, normPath);
          return {
            ok: false,
            applied: false,
            valid: false,
            created: false,
            path: normPath,
            reason: compiled.reason ?? "E_SCHEMA",
            retry_after_ms: compiled.retry_after_ms,
            message:
              compiled.detail ??
              compiled.diagnostics[0]?.message ??
              `Model YAML '${normPath}' failed compilation.`,
            errors: formatted.filter((d) => d.severity === "error"),
            warnings: formatted.filter((d) => d.severity === "warning"),
            diagnostics: formatted,
          };
        }

        try {
          const version = ctx.editor.setModelYaml(normPath, nextModelYaml, baseline, { activate: true });
          if (ctx.editor.getModelYaml(normPath) !== nextModelYaml) {
            throw new Error(`Editor model tab '${normPath}' did not reflect updated YAML.`);
          }
          const sceneLabel =
            typeof ctx.editor.getDisplaySceneName === "function"
              ? ctx.editor.getDisplaySceneName()
              : (parseOutputStemFromYaml(ctx.editor.getYaml()) ??
                ctx.editor.getFilename().replace(/\.ya?ml$/i, ""));
          const loadModelVp = () =>
            ctx.viewport.loadCompiledScene(
              sceneLabel,
              compiled.ir!,
              compiled.meshes!,
            );
          if (ctx.activity) {
            await ctx.activity.run("compile", `Compiling ${normPath}…`, loadModelVp, { file: normPath });
          } else {
            await loadModelVp();
          }
          ctx.editor.setDiagnostics(compiled.diagnostics, "Compiler Ready");
          const formatted = formatDiags(compiled.diagnostics, normPath);

          return {
            ok: true,
            applied: true,
            created: !existedBefore,
            path: normPath,
            version,
            line_count: nextModelYaml === "" ? 0 : nextModelYaml.split(/\r?\n/).length,
            byte_length: encoder.encode(nextModelYaml).length,
            object_count: compiled.ir.objects.length,
            errors: formatted.filter((d) => d.severity === "error"),
            warnings: formatted.filter((d) => d.severity === "warning"),
            diagnostics: formatted,
            spatial_summary: compiled.spatialSummary,
            elapsed_ms: compiled.elapsedMs,
            summary: typeof args.summary === "string" ? args.summary : null,
          };
        } catch (err) {
          return {
            ...reportApplyFailure(err, `Failed to apply model tab '${normPath}'.`),
            created: false,
            path: normPath,
          };
        }
      });
    },
  };

  const loadExampleScene: ActionDefinition = {
    name: "load_example_scene",
    description:
      "Load and compile a bundled example scene into the editor and live 3D viewport after visitor confirmation.",
    effect: "irreversible",
    inputSchema: {
      type: "object",
      additionalProperties: false,
      required: ["example"],
      properties: {
        example: {
          type: "string",
          enum: exampleEnum,
          description: "Bundled example scene identifier.",
        },
      },
    },
    execute: async (args) => {
      const key = String(args.example ?? "");
      const spec = Object.hasOwn(examplesCatalog, key) ? examplesCatalog[key] : undefined;
      if (!spec) {
        return {
          ok: false,
          reason: "E_UNKNOWN_EXAMPLE",
          message: `Unknown example scene '${key}'.`,
        };
      }

      const runLoadExample = async () => {
        const yamlRes = await fetch(`${ctx.baseUrl}${spec.yamlPath}`, { cache: "no-store" });
        if (!yamlRes.ok) {
          return {
            ok: false,
            reason: "E_ASSET_MISSING",
            message: `Failed to load ${spec.yamlPath} (${yamlRes.status}).`,
          };
        }
        const yamlText = await yamlRes.text();

        if (ctx.transport.getState() === "READY") {
          const compiled = await ctx.transport.compile(yamlText, {
            fileLabel: spec.filename,
            caller: "local",
          });
          if (!compiled.ok || !compiled.ir || !compiled.meshes) {
            return {
              ok: false,
              reason: compiled.reason ?? "E_SCHEMA",
              message: compiled.detail ?? compiled.diagnostics[0]?.message ?? "Failed to compile example.",
              diagnostics: compiled.diagnostics,
            };
          }
          const version = ctx.editor.setYaml(yamlText, spec.filename, {
            clearModelOverrides: true,
            presetName: key,
          });
          const sceneLabel =
            typeof ctx.editor.getDisplaySceneName === "function"
              ? ctx.editor.getDisplaySceneName()
              : key;
          await ctx.viewport.loadCompiledScene(sceneLabel, compiled.ir, compiled.meshes);
          ctx.editor.setDiagnostics(compiled.diagnostics, "Ready");
          ctx.onSceneLoaded?.(key);
          return {
            ok: true,
            example: key,
            filename: spec.filename,
            version,
            object_count: compiled.ir.objects.length,
            diagnostics: compiled.diagnostics as Diagnostic[],
            elapsed_ms: compiled.elapsedMs,
          };
        }

        if (spec.preloadIrPath) {
          await ctx.viewport.loadPreload(
            key,
            `${ctx.baseUrl}${spec.preloadIrPath}`,
            `${ctx.baseUrl}preload/meshes/`,
          );
          const version = ctx.editor.setYaml(yamlText, spec.filename, {
            clearModelOverrides: true,
            presetName: key,
          });
          ctx.editor.setDiagnostics([]);
          ctx.onSceneLoaded?.(key);
          return {
            ok: true,
            example: key,
            filename: spec.filename,
            version,
          };
        }

        return {
          ok: false,
          reason: "E_NOT_READY",
          retry_after_ms: 2000,
          message: "Pyodide compiler is still booting; retry in 2 seconds.",
        };
      };

      return ctx.activity
        ? ctx.activity.run("load-scene", `Loading ${key}…`, runLoadExample, { file: spec.filename })
        : runLoadExample();
    },
  };

  async function resolvePatchSnapshotAndBaselines(
    rawPatches: unknown,
    caller: string,
  ): Promise<
    | (SyncPatchPreviewSuccess & {
        baselines: Map<string, string | null>;
        candidateOverrides: Record<string, string>;
      })
    | PatchPreviewFailure
  > {
    const sceneFilename = ctx.editor.getFilename();
    const sceneYaml = ctx.editor.getYaml();
    const importedModels = new Set(parseSceneImports(sceneYaml));
    const currentOverrides = caller === "local" ? ctx.editor.getModelOverrides() : {};
    const customModels = new Set((ctx.editor.getCustomModels?.() ?? []).map((m) => m.path));
    const resolvedModels = new Map<string, string | null>();
    const baselines = new Map<string, string | null>();

    if (Array.isArray(rawPatches)) {
      for (const item of rawPatches) {
        if (!item || typeof item !== "object" || Array.isArray(item)) continue;
        const t = normalizePatchTargetFile((item as Record<string, unknown>).file, sceneFilename);
        if (!t.ok || t.kind !== "model" || resolvedModels.has(t.canonical)) continue;
        const inEditor =
          ctx.editor.getModelYaml(t.canonical) ??
          (Object.hasOwn(currentOverrides, t.canonical) ? currentOverrides[t.canonical] : null);
        if (inEditor !== null) {
          resolvedModels.set(t.canonical, inEditor);
          baselines.set(t.canonical, await loadBundledModelSource(ctx.baseUrl, t.canonical));
        } else if (importedModels.has(t.canonical) || customModels.has(t.canonical)) {
          const base = await loadBundledModelSource(ctx.baseUrl, t.canonical);
          resolvedModels.set(t.canonical, base);
          baselines.set(t.canonical, base);
        }
      }
    }

    const preview = previewYamlPatchesSync(
      {
        sceneFilename,
        sceneYaml,
        getModelYaml: (rel) =>
          resolvedModels.has(rel) ? (resolvedModels.get(rel) ?? null) : ctx.editor.getModelYaml(rel),
        hasWorkspaceModel: (rel) =>
          importedModels.has(rel) || customModels.has(rel) || Object.hasOwn(currentOverrides, rel),
      },
      rawPatches,
    );
    if (!preview.ok) {
      return preview;
    }

    const candidateOverrides: Record<string, string> = { ...currentOverrides };
    for (const m of preview.patchedModels) {
      candidateOverrides[m.path] = m.yaml;
    }

    return {
      ...preview,
      baselines,
      candidateOverrides,
    };
  }

  const patchYaml: ActionDefinition = {
    name: "patch_yaml",
    description:
      "Surgically patch material, color, lighting, camera, video, or animation values in existing workspace YAML files using dot-paths while preserving all geometry and comments verbatim (runs compiler validation before visitor confirmation).",
    effect: "irreversible",
    availability: "local-only",
    inputSchema: {
      type: "object",
      additionalProperties: false,
      required: ["patches"],
      properties: {
        patches: {
          type: "array",
          minItems: 1,
          maxItems: 40,
          description:
            "Non-empty list of { file, path, value } dot-path edits targeting existing workspace scene or model files.",
          items: {
            type: "object",
            additionalProperties: false,
            required: ["file", "path", "value"],
            properties: {
              file: {
                type: "string",
                minLength: 1,
                maxLength: 160,
                description:
                  "Existing workspace path such as 'audio_dial.yaml' or 'models/audio_dial.model.yaml'.",
              },
              path: {
                type: "string",
                minLength: 1,
                maxLength: 200,
                description:
                  "Dot-separated YAML key path (e.g. 'parts.knob.material.color' or 'scene.light').",
              },
              value: {
                type: "string",
                maxLength: 16384,
                description:
                  "Replacement value encoded as a string: literal string ('#FF551A', 'studio_soft') or JSON/YAML value ('0.25', 'true', '[0,0,0]', '{\"color\":\"#111\"}').",
              },
            },
          },
        },
      },
    },
    execute: async (args, callCtx) => {
      const caller = callCtx?.callerOrigin || "local";
      const prepared = await resolvePatchSnapshotAndBaselines(args.patches, caller);
      if (!prepared.ok) {
        return prepared;
      }

      const precheck = await runIsolatedDraftValidation(ctx, {
        targetSceneYaml: prepared.nextSceneYaml,
        hasSceneYaml: prepared.hasScenePatch,
        sceneFilename: prepared.sceneFilename,
        modelEntries: prepared.patchedModels,
        candidateOverrides: prepared.candidateOverrides,
        caller,
      });
      if (!precheck.ok) {
        return precheck;
      }

      if (callCtx?.confirmMutation) {
        const confirmed = await callCtx.confirmMutation("patch_yaml", {
          patches: args.patches,
          files: prepared.patchedFiles,
          diffs: prepared.diffs,
          summary: prepared.summary,
        });
        if (!confirmed) {
          return {
            ok: false,
            applied: false,
            valid: true,
            cancelled: true,
            reason: "user_declined",
            message: "Visitor declined patch_yaml confirmation.",
          };
        }
      }

      return withMutationLock(async () => {
        const latest = await resolvePatchSnapshotAndBaselines(args.patches, caller);
        if (!latest.ok) {
          return latest;
        }
        const latestLimit = validateScenePayloadLimits(
          latest.nextSceneYaml,
          latest.candidateOverrides,
        );
        if (!latestLimit.ok) {
          return {
            ok: false,
            applied: false,
            valid: false,
            reason: latestLimit.reason ?? "E_LIMIT_EXCEEDED",
            message: latestLimit.detail ?? latestLimit.message,
            errors: [],
            warnings: [],
            diagnostics: [],
          };
        }

        const runPatchCompile = () =>
          ctx.transport.compile(latest.nextSceneYaml, {
            fileLabel: latest.sceneFilename,
            caller,
            modelOverrides:
              Object.keys(latest.candidateOverrides).length > 0
                ? latest.candidateOverrides
                : undefined,
          });
        const compiled = ctx.activity
          ? await ctx.activity.run("compile", `Compiling ${latest.sceneFilename}…`, runPatchCompile, {
              file: latest.sceneFilename,
            })
          : await runPatchCompile();

        if (!compiled.ok || !compiled.ir || !compiled.meshes) {
          const formatted = formatDiags(compiled.diagnostics, latest.sceneFilename);
          return {
            ok: false,
            applied: false,
            valid: false,
            reason: compiled.reason ?? "E_SCHEMA",
            retry_after_ms: compiled.retry_after_ms,
            message:
              compiled.detail ??
              compiled.diagnostics[0]?.message ??
              "Patched bundle failed compilation.",
            errors: formatted.filter((d) => d.severity === "error"),
            warnings: formatted.filter((d) => d.severity === "warning"),
            diagnostics: formatted,
          };
        }

        try {
          for (let i = 0; i < latest.patchedModels.length; i += 1) {
            const entry = latest.patchedModels[i];
            const shouldActivateModel =
              !latest.hasScenePatch && i === latest.patchedModels.length - 1;
            ctx.editor.setModelYaml(
              entry.path,
              entry.yaml,
              latest.baselines.get(entry.path),
              { activate: shouldActivateModel },
            );
            if (ctx.editor.getModelYaml(entry.path) !== entry.yaml) {
              throw new Error(`Editor model tab '${entry.path}' did not reflect patched YAML.`);
            }
          }
          if (latest.hasScenePatch) {
            ctx.editor.setYaml(latest.nextSceneYaml, undefined, { activateTab: true });
            if (ctx.editor.getYaml() !== latest.nextSceneYaml) {
              throw new Error(`Editor scene tab '${ctx.editor.getFilename()}' did not reflect patched YAML.`);
            }
          }

          const sceneLabel =
            typeof ctx.editor.getDisplaySceneName === "function"
              ? ctx.editor.getDisplaySceneName()
              : resolveSceneDisplayLabel({ yamlText: ctx.editor.getYaml() });
          const loadVp = () =>
            ctx.viewport.loadCompiledScene(sceneLabel, compiled.ir!, compiled.meshes!);
          if (ctx.activity) {
            await ctx.activity.run("compile", `Compiling ${latest.sceneFilename}…`, loadVp, {
              file: latest.sceneFilename,
            });
          } else {
            await loadVp();
          }
          ctx.editor.setDiagnostics(compiled.diagnostics, "Compiler Ready");
          const formatted = formatDiags(compiled.diagnostics, latest.sceneFilename);

          return {
            ok: true,
            applied: true,
            valid: true,
            files: latest.patchedFiles,
            patch_count: latest.patchCount,
            diffs: latest.diffs,
            warnings: formatted.filter((d) => d.severity === "warning"),
            errors: formatted.filter((d) => d.severity === "error"),
            nodes: compiled.ir.objects.length,
            meshes: Object.keys(compiled.meshes).length,
            diagnostics: formatted,
            spatial_summary: compiled.spatialSummary,
            elapsed_ms: compiled.elapsedMs,
            summary: latest.summary,
          };
        } catch (err) {
          return reportApplyFailure(err, "Failed to apply YAML patch to editor or viewport.");
        }
      });
    },
  };

  const applyBundle: ActionDefinition = {
    name: "apply_bundle",
    description:
      "Validate models and scene YAML together in memory (verify_geometry: true) and atomically apply all files with a single live compile after visitor confirmation.",
    effect: "irreversible",
    availability: "local-only",
    inputSchema: {
      type: "object",
      additionalProperties: false,
      properties: {
        models: {
          type: "array",
          maxItems: 10,
          description:
            "Optional list of { path, yaml } entries under models/<slug>.model.yaml to create or replace.",
          items: {
            type: "object",
            additionalProperties: false,
            required: ["path", "yaml"],
            properties: {
              path: {
                type: "string",
                minLength: 1,
                maxLength: 160,
                description: "Relative model path such as 'models/custom_part.model.yaml'.",
              },
              yaml: {
                type: "string",
                minLength: 1,
                maxLength: 65536,
                description: "Full .model.yaml contents.",
              },
            },
          },
        },
        scene_yaml: {
          type: "string",
          minLength: 1,
          maxLength: 65536,
          description: "Optional replacement YAML for the active scene.",
        },
        summary: {
          type: "string",
          description: "Optional short plain-language summary of the bundle.",
        },
      },
    },
    execute: async (args, callCtx) => {
      if (args.models !== undefined && !Array.isArray(args.models)) {
        return {
          ok: false,
          applied: false,
          valid: false,
          reason: "E_INVALID_ARGS",
          message: "models must be an array of { path, yaml } objects.",
        };
      }
      const parsedModels = parseModelOverrides(args.models);
      if (!parsedModels.ok) {
        return {
          ok: false,
          applied: false,
          valid: false,
          reason: parsedModels.reason,
          message: parsedModels.message,
        };
      }
      const pickedScene = pickSceneYamlArg(args);
      if (!pickedScene.ok) {
        return {
          ok: false,
          applied: false,
          valid: false,
          reason: "E_INVALID_ARGS",
          message: pickedScene.message,
        };
      }
      if (args.summary !== undefined && typeof args.summary !== "string") {
        return {
          ok: false,
          applied: false,
          valid: false,
          reason: "E_INVALID_ARGS",
          message: "summary must be a string when provided.",
        };
      }
      const nextSceneYaml = pickedScene.value;
      const hasSceneYaml = nextSceneYaml !== undefined && nextSceneYaml.trim().length > 0;
      const modelEntries = Object.entries(parsedModels.overrides).map(([path, yaml]) => ({
        path,
        yaml,
      }));
      if (!hasSceneYaml && modelEntries.length === 0) {
        return {
          ok: false,
          applied: false,
          valid: false,
          reason: "E_INVALID_ARGS",
          message: "Provide scene_yaml or at least one { path, yaml } entry in models.",
        };
      }

      const caller = callCtx?.callerOrigin || "local";
      const sceneFilename = ctx.editor.getFilename();
      const targetSceneYaml = hasSceneYaml ? nextSceneYaml! : ctx.editor.getYaml();
      const candidateOverrides = {
        ...(caller === "local" ? ctx.editor.getModelOverrides() : {}),
        ...parsedModels.overrides,
      };

      const precheck = await runIsolatedBundleValidation({
        targetSceneYaml,
        hasSceneYaml,
        sceneFilename,
        modelEntries,
        candidateOverrides,
        caller,
      });
      if (!precheck.ok) {
        return precheck;
      }

      const confirmPayload: Record<string, unknown> = {};
      if (modelEntries.length > 0) {
        confirmPayload.models = modelEntries;
      }
      if (hasSceneYaml) {
        confirmPayload.scene_yaml = nextSceneYaml;
      }
      const targetFiles: Array<{ path: string; isNew: boolean }> = [
        ...modelEntries.map((entry) => ({
          path: entry.path,
          isNew:
            typeof ctx.editor.hasModel === "function" ? !ctx.editor.hasModel(entry.path) : false,
        })),
        ...(hasSceneYaml ? [{ path: sceneFilename, isNew: false }] : []),
      ];
      const resolvedSummary = normalizeApplyBundleSummary(args.summary, targetFiles);
      confirmPayload.summary = resolvedSummary;

      if (callCtx?.confirmMutation) {
        const confirmed = await callCtx.confirmMutation("apply_bundle", confirmPayload);
        if (!confirmed) {
          return {
            ok: false,
            applied: false,
            valid: true,
            cancelled: true,
            reason: "user_declined",
            message: "Visitor declined apply_bundle confirmation.",
          };
        }
      }

      return withMutationLock(async () => {
        const latestSceneYaml = hasSceneYaml ? nextSceneYaml! : ctx.editor.getYaml();
        const latestOverrides = {
          ...(caller === "local" ? ctx.editor.getModelOverrides() : {}),
          ...parsedModels.overrides,
        };
        const latestSceneFilename = ctx.editor.getFilename();
        const latestLimit = validateScenePayloadLimits(latestSceneYaml, latestOverrides);
        if (!latestLimit.ok) {
          return {
            ok: false,
            applied: false,
            valid: false,
            reason: latestLimit.reason ?? "E_LIMIT_EXCEEDED",
            message: latestLimit.detail ?? latestLimit.message,
            errors: [],
            warnings: [],
          };
        }

        const baselines = new Map<string, string | null>();
        for (const entry of modelEntries) {
          baselines.set(entry.path, await loadBundledModelSource(ctx.baseUrl, entry.path));
        }

        const runBundleCompile = () =>
          ctx.transport.compile(latestSceneYaml, {
            fileLabel: latestSceneFilename,
            caller,
            modelOverrides: Object.keys(latestOverrides).length > 0 ? latestOverrides : undefined,
          });
        const compiled = ctx.activity
          ? await ctx.activity.run("compile", `Compiling ${latestSceneFilename}…`, runBundleCompile, {
              file: latestSceneFilename,
            })
          : await runBundleCompile();

        if (!compiled.ok || !compiled.ir || !compiled.meshes) {
          const formatted = formatDiags(compiled.diagnostics, latestSceneFilename);
          return {
            ok: false,
            applied: false,
            valid: false,
            reason: compiled.reason ?? "E_SCHEMA",
            retry_after_ms: compiled.retry_after_ms,
            message:
              compiled.detail ??
              compiled.diagnostics[0]?.message ??
              "Bundle failed compilation.",
            errors: formatted.filter((d) => d.severity === "error"),
            warnings: formatted.filter((d) => d.severity === "warning"),
            diagnostics: formatted,
          };
        }

        try {
          for (let i = 0; i < modelEntries.length; i += 1) {
            const entry = modelEntries[i];
            const shouldActivateModel = !hasSceneYaml && i === modelEntries.length - 1;
            ctx.editor.setModelYaml(entry.path, entry.yaml, baselines.get(entry.path), {
              activate: shouldActivateModel,
            });
            if (ctx.editor.getModelYaml(entry.path) !== entry.yaml) {
              throw new Error(`Editor model tab '${entry.path}' did not reflect updated YAML.`);
            }
          }
          if (hasSceneYaml) {
            ctx.editor.setYaml(nextSceneYaml!, undefined, { activateTab: true });
            if (ctx.editor.getYaml() !== nextSceneYaml!) {
              throw new Error(`Editor scene tab '${ctx.editor.getFilename()}' did not reflect updated YAML.`);
            }
          }

          const sceneLabel =
            typeof ctx.editor.getDisplaySceneName === "function"
              ? ctx.editor.getDisplaySceneName()
              : resolveSceneDisplayLabel({ yamlText: ctx.editor.getYaml() });
          const loadVp = () =>
            ctx.viewport.loadCompiledScene(sceneLabel, compiled.ir!, compiled.meshes!);
          if (ctx.activity) {
            await ctx.activity.run("compile", `Compiling ${latestSceneFilename}…`, loadVp, {
              file: latestSceneFilename,
            });
          } else {
            await loadVp();
          }
          ctx.editor.setDiagnostics(compiled.diagnostics, "Compiler Ready");
          const formatted = formatDiags(compiled.diagnostics, latestSceneFilename);
          const appliedFiles = [
            ...modelEntries.map((entry) => entry.path),
            ...(hasSceneYaml ? [ctx.editor.getFilename()] : []),
          ];

          return {
            ok: true,
            applied: true,
            valid: true,
            files: appliedFiles,
            warnings: formatted.filter((d) => d.severity === "warning"),
            errors: formatted.filter((d) => d.severity === "error"),
            nodes: compiled.ir.objects.length,
            meshes: Object.keys(compiled.meshes).length,
            diagnostics: formatted,
            spatial_summary: compiled.spatialSummary ?? precheck.spatialSummary,
            elapsed_ms: compiled.elapsedMs,
            summary: resolvedSummary,
          };
        } catch (err) {
          return reportApplyFailure(err, "Failed to apply bundle to editor or viewport.");
        }
      });
    },
  };

  return [
    getSceneYaml,
    getModelYaml,
    checkScene,
    patchYaml,
    applyBundle,
    listAvailableModels,
    getSceneMetadata,
    setCameraView,
    updateSceneYaml,
    updateModelYaml,
    loadExampleScene,
  ];
}

export async function validateActionDraftBeforeConfirm(
  ctx: StudioActionContext,
  action: string,
  args: Record<string, unknown>,
  caller = "local",
): Promise<Record<string, unknown> | null> {
  if (ctx.transport.getState() !== "READY") {
    return null;
  }

  let sceneYamlToCheck = ctx.editor.getYaml();
  let hasSceneYaml = false;
  let modelEntries: Array<{ path: string; yaml: string }> = [];
  const candidateOverrides: Record<string, string> = {
    ...(caller === "local" ? ctx.editor.getModelOverrides() : {}),
  };

  if (action === "update_scene_yaml") {
    if (typeof args.yaml !== "string" || args.yaml.trim().length === 0) return null;
    sceneYamlToCheck = args.yaml;
    hasSceneYaml = true;
  } else if (action === "update_model_yaml") {
    if (typeof args.path !== "string" || typeof args.yaml !== "string" || !args.yaml.trim()) return null;
    const pathCheck = validateModelOverridePath(args.path);
    if (!pathCheck.ok) {
      return {
        ok: false,
        applied: false,
        valid: false,
        reason: "E_INVALID_PATH",
        message: pathCheck.detail,
        errors: [],
        warnings: [],
        diagnostics: [],
      };
    }
    modelEntries = [{ path: pathCheck.normalized, yaml: args.yaml }];
    candidateOverrides[pathCheck.normalized] = args.yaml;
  } else if (action === "apply_bundle") {
    const pickedScene = pickSceneYamlArg(args);
    if (!pickedScene.ok) {
      return {
        ok: false,
        applied: false,
        valid: false,
        reason: "E_INVALID_ARGS",
        message: pickedScene.message,
        errors: [],
        warnings: [],
        diagnostics: [],
      };
    }
    const hasModels = Array.isArray(args.models) && args.models.length > 0;
    const sceneArg = typeof pickedScene.value === "string" && pickedScene.value.trim().length > 0;
    if (!hasModels && !sceneArg) return null; // Skip empty conformance test payloads
    const parsedModels = parseModelOverrides(args.models);
    if (!parsedModels.ok) {
      return {
        ok: false,
        applied: false,
        valid: false,
        reason: parsedModels.reason,
        message: parsedModels.message,
        errors: [],
        warnings: [],
        diagnostics: [],
      };
    }
    modelEntries = Object.entries(parsedModels.overrides).map(([path, yaml]) => ({ path, yaml }));
    Object.assign(candidateOverrides, parsedModels.overrides);
    if (sceneArg) {
      sceneYamlToCheck = String(pickedScene.value);
      hasSceneYaml = true;
    }
  } else if (action === "patch_yaml") {
    const sceneFilename = ctx.editor.getFilename();
    const sceneYaml = ctx.editor.getYaml();
    const importedModels = new Set(parseSceneImports(sceneYaml));
    const currentOverrides = caller === "local" ? ctx.editor.getModelOverrides() : {};
    const customModels = new Set((ctx.editor.getCustomModels?.() ?? []).map((m) => m.path));
    const resolvedModels = new Map<string, string | null>();
    if (Array.isArray(args.patches)) {
      for (const item of args.patches) {
        if (!item || typeof item !== "object" || Array.isArray(item)) continue;
        const t = normalizePatchTargetFile((item as Record<string, unknown>).file, sceneFilename);
        if (!t.ok || t.kind !== "model" || resolvedModels.has(t.canonical)) continue;
        const inEditor =
          ctx.editor.getModelYaml(t.canonical) ??
          (Object.hasOwn(currentOverrides, t.canonical) ? currentOverrides[t.canonical] : null);
        if (inEditor !== null) {
          resolvedModels.set(t.canonical, inEditor);
        } else if (importedModels.has(t.canonical) || customModels.has(t.canonical)) {
          resolvedModels.set(t.canonical, await loadBundledModelSource(ctx.baseUrl, t.canonical));
        }
      }
    }
    const preview = previewYamlPatchesSync(
      {
        sceneFilename,
        sceneYaml,
        getModelYaml: (rel) =>
          resolvedModels.has(rel) ? (resolvedModels.get(rel) ?? null) : ctx.editor.getModelYaml(rel),
        hasWorkspaceModel: (rel) =>
          importedModels.has(rel) || customModels.has(rel) || Object.hasOwn(currentOverrides, rel),
      },
      args.patches,
    );
    if (!preview.ok) {
      return preview as unknown as Record<string, unknown>;
    }
    sceneYamlToCheck = preview.nextSceneYaml;
    hasSceneYaml = preview.hasScenePatch;
    modelEntries = preview.patchedModels;
    for (const m of preview.patchedModels) {
      candidateOverrides[m.path] = m.yaml;
    }
  } else {
    return null;
  }

  const res = await runIsolatedDraftValidation(ctx, {
    targetSceneYaml: sceneYamlToCheck,
    hasSceneYaml,
    sceneFilename: ctx.editor.getFilename(),
    modelEntries,
    candidateOverrides,
    caller,
  });
  return res.ok ? null : res;
}

export function bindStudioActions(ctx: StudioActionContext): ActionDefinition[] {
  const defs = createStudioActions(ctx).map((def) => ({
    ...def,
    availability: def.availability ?? ("local-only" as const),
  }));
  (globalThis as Record<string, unknown>).__redoltStudioRegisterActions = (
    actions: ActionRegistryFacade,
  ) => {
    for (const def of defs) {
      actions.register(def);
    }
  };
  return defs;
}
