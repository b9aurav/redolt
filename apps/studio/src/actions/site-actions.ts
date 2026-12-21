import type { ActivityTracker } from "../activity-tracker";
import { mergeSpatialMetadata } from "../catalog/metadata";
import { loadBundledModelSource, parseModelParams } from "../catalog/models";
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

export interface StudioActionContext {
  editor: StudioEditor;
  viewport: StudioViewport;
  transport: StudioTransport;
  baseUrl: string;
  fallbackModels: ModelCatalogEntry[];
  activity?: ActivityTracker;
  onSceneLoaded?: (name: string) => void;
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

export const BUNDLED_EXAMPLES: Record<string, { yamlPath: string; filename: string; preloadIrPath?: string }> = {
  audio_dial: {
    yamlPath: "preload/audio_dial.yaml",
    filename: "audio_dial.yaml",
    preloadIrPath: "preload/audio_dial.ir.json",
  },
  demo_showcase: {
    yamlPath: "preload/examples/demo_showcase.yaml",
    filename: "demo_showcase.yaml",
    preloadIrPath: "preload/audio_dial.ir.json",
  },
  owl_and_plant_cinematic: {
    yamlPath: "preload/examples/owl_and_plant_cinematic.yaml",
    filename: "owl_and_plant_cinematic.yaml",
  },
  showcase_phone_v2: {
    yamlPath: "preload/examples/showcase_phone_v2.yaml",
    filename: "showcase_phone_v2.yaml",
  },
  showcase_robot: {
    yamlPath: "preload/examples/showcase_robot.yaml",
    filename: "showcase_robot.yaml",
  },
  rocket_launch: {
    yamlPath: "preload/examples/rocket_launch.yaml",
    filename: "rocket_launch.yaml",
  },
  zen_courtyard: {
    yamlPath: "preload/examples/zen_courtyard.yaml",
    filename: "zen_courtyard.yaml",
  },
  pedestal: {
    yamlPath: "preload/pedestal.yaml",
    filename: "pedestal.yaml",
    preloadIrPath: "preload/pedestal.ir.json",
  },
};

export function createStudioActions(ctx: StudioActionContext): ActionDefinition[] {
  const encoder = new TextEncoder();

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

  const formatDiags = (diags: Diagnostic[], defaultFile: string) =>
    diags.map((d) => ({
      ...d,
      file: d.file ?? defaultFile,
      col: d.column,
    }));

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
        if (caller === "local" && res.diagnostics.length > 0) {
          ctx.editor.setDiagnostics(res.diagnostics);
        }
        return {
          ok: false,
          valid: false,
          reason: res.reason ?? "E_INTERNAL",
          retry_after_ms: res.retry_after_ms,
          message: res.detail ?? res.diagnostics[0]?.message ?? "Check did not complete.",
          diagnostics: formatDiags(res.diagnostics, fileLabel),
        };
      }

      if (caller === "local") {
        ctx.editor.setDiagnostics(res.diagnostics);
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
      const modelOverrides = caller === "local" ? ctx.editor.getModelOverrides() : undefined;
      const combinedLimit = validateScenePayloadLimits(nextYaml, modelOverrides);
      if (!combinedLimit.ok) {
        return {
          ok: false,
          applied: false,
          reason: combinedLimit.reason ?? "E_LIMIT_EXCEEDED",
          message: combinedLimit.detail ?? combinedLimit.message,
        };
      }

      if (callCtx?.confirmMutation) {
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

      const sceneFilename = ctx.editor.getFilename();
      const runCompile = () =>
        ctx.transport.compile(nextYaml, {
          fileLabel: sceneFilename,
          caller,
          modelOverrides,
        });
      const compiled = ctx.activity
        ? await ctx.activity.run("compile", `Compiling ${sceneFilename}…`, runCompile, { file: sceneFilename })
        : await runCompile();

      if (!compiled.ok || !compiled.ir || !compiled.meshes) {
        ctx.editor.setDiagnostics(compiled.diagnostics);
        const formatted = formatDiags(compiled.diagnostics, sceneFilename);
        return {
          ok: false,
          applied: false,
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

      const version = ctx.editor.setYaml(nextYaml);
      const loadVp = () =>
        ctx.viewport.loadCompiledScene(
          sceneFilename.replace(/\.ya?ml$/i, ""),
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
        line_count: combinedLimit.lines,
        byte_length: combinedLimit.bytes,
        object_count: compiled.ir.objects.length,
        errors: formatted.filter((d) => d.severity === "error"),
        warnings: formatted.filter((d) => d.severity === "warning"),
        diagnostics: formatted,
        spatial_summary: compiled.spatialSummary,
        elapsed_ms: compiled.elapsedMs,
        summary: typeof args.summary === "string" ? args.summary : null,
      };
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
          path: normPath,
          reason: limitCheck.reason ?? "E_LIMIT_EXCEEDED",
          message: limitCheck.detail ?? limitCheck.message,
        };
      }

      const baseline = await loadBundledModelSource(ctx.baseUrl, normPath);
      const existedBefore =
        (ctx.editor.hasModel?.(normPath) ?? Boolean(ctx.editor.getModelYaml(normPath))) ||
        baseline !== null;

      if (callCtx?.confirmMutation) {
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

      const caller = callCtx?.callerOrigin || "local";
      const runModelCompile = () =>
        ctx.transport.compile(sceneYaml, {
          fileLabel: ctx.editor.getFilename(),
          caller,
          modelOverrides: candidateOverrides,
        });
      const compiled = ctx.activity
        ? await ctx.activity.run("compile", `Compiling ${normPath}…`, runModelCompile, { file: normPath })
        : await runModelCompile();

      if (!compiled.ok || !compiled.ir || !compiled.meshes) {
        ctx.editor.setDiagnostics(compiled.diagnostics);
        const formatted = formatDiags(compiled.diagnostics, normPath);
        return {
          ok: false,
          applied: false,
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

      const version = ctx.editor.setModelYaml(normPath, nextModelYaml, baseline);
      const loadModelVp = () =>
        ctx.viewport.loadCompiledScene(
          ctx.editor.getFilename().replace(/\.ya?ml$/i, ""),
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
          enum: Object.keys(BUNDLED_EXAMPLES),
          description: "Bundled example scene identifier.",
        },
      },
    },
    execute: async (args) => {
      const key = String(args.example ?? "");
      const spec = BUNDLED_EXAMPLES[key];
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
            ctx.editor.setDiagnostics(compiled.diagnostics);
            return {
              ok: false,
              reason: compiled.reason ?? "E_SCHEMA",
              message: compiled.detail ?? compiled.diagnostics[0]?.message ?? "Failed to compile example.",
              diagnostics: compiled.diagnostics,
            };
          }
          const version = ctx.editor.setYaml(yamlText, spec.filename, {
            clearModelOverrides: true,
          });
          await ctx.viewport.loadCompiledScene(key, compiled.ir, compiled.meshes);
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

  return [
    getSceneYaml,
    getModelYaml,
    checkScene,
    listAvailableModels,
    getSceneMetadata,
    setCameraView,
    updateSceneYaml,
    updateModelYaml,
    loadExampleScene,
  ];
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
