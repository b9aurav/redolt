import { mergeSpatialMetadata } from "../catalog/metadata";
import { StudioTransport } from "../transport/studio-transport";
import { StudioEditor } from "../ui/editor";
import { CameraViewPreset, StudioViewport } from "../ui/viewport";
import { validateYamlLimits } from "../worker/limits";
import type { Diagnostic, ModelInfo } from "../worker/protocol";

export type ModelCatalogEntry = ModelInfo;

export interface StudioActionContext {
  editor: StudioEditor;
  viewport: StudioViewport;
  transport: StudioTransport;
  baseUrl: string;
  fallbackModels: ModelCatalogEntry[];
  onSceneLoaded?: (name: string) => void;
}

export interface ActionDefinition {
  name: string;
  description: string;
  effect: "read" | "write" | "irreversible";
  availability?: "local-only" | "bridge";
  inputSchema: Record<string, unknown>;
  execute: (args: Record<string, unknown>, context?: { callerOrigin?: string }) => unknown | Promise<unknown>;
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

  const checkScene: ActionDefinition = {
    name: "check_scene",
    description:
      "Run deterministic Stage 1 Redolt YAML validation in the Pyodide worker (enforces 64 KB / 1,500-line / nesting limits and returns exact line:col diagnostics). Does not modify editor or viewport state.",
    effect: "read",
    inputSchema: {
      type: "object",
      properties: {
        yaml: {
          type: "string",
          minLength: 1,
          maxLength: 65536,
          description: "Optional YAML text to validate. Defaults to the active editor YAML when omitted.",
        },
        verify_geometry: {
          type: "boolean",
          description: "When true, also verify mesh_recipe manifold geometry.",
        },
      },
      additionalProperties: false,
    },
    execute: async (args, callCtx) => {
      const candidate = typeof args.yaml === "string" ? args.yaml : ctx.editor.getYaml();
      const caller = callCtx?.callerOrigin || "local";
      const modelOverrides = caller === "local" ? ctx.editor.getModelOverrides() : undefined;
      const res = await ctx.transport.check(candidate, {
        verifyGeometry: Boolean(args.verify_geometry),
        fileLabel: ctx.editor.getFilename(),
        caller,
        modelOverrides,
      });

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
          diagnostics: res.diagnostics,
        };
      }

      if (caller === "local") {
        ctx.editor.setDiagnostics(res.diagnostics);
      }

      return {
        ok: true,
        valid: Boolean(res.valid),
        warnings: res.diagnostics.filter((d) => d.severity === "warning"),
        diagnostics: res.diagnostics,
        spatial_summary: res.spatialSummary,
        elapsed_ms: res.elapsedMs,
      };
    },
  };

  const listAvailableModels: ActionDefinition = {
    name: "list_available_models",
    description:
      "List all bundled parametric .model.yaml files and built-in models available in Redolt Studio along with their configurable parameter names.",
    effect: "read",
    inputSchema: {
      type: "object",
      properties: {},
      additionalProperties: false,
    },
    execute: async () => {
      const models =
        ctx.transport.getState() === "READY"
          ? await ctx.transport.listModels()
          : ctx.fallbackModels;
      return {
        ok: true,
        models: models.length > 0 ? models : ctx.fallbackModels,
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
      const compiled = await ctx.transport.compile(nextYaml, {
        fileLabel: ctx.editor.getFilename(),
        caller,
        modelOverrides,
      });

      if (!compiled.ok || !compiled.ir || !compiled.meshes) {
        ctx.editor.setDiagnostics(compiled.diagnostics);
        return {
          ok: false,
          reason: compiled.reason ?? "E_SCHEMA",
          retry_after_ms: compiled.retry_after_ms,
          message:
            compiled.detail ??
            compiled.diagnostics[0]?.message ??
            "Scene YAML failed compilation.",
          diagnostics: compiled.diagnostics,
        };
      }

      const version = ctx.editor.setYaml(nextYaml);
      await ctx.viewport.loadCompiledScene(
        ctx.editor.getFilename().replace(/\.ya?ml$/i, ""),
        compiled.ir,
        compiled.meshes,
      );
      ctx.editor.setDiagnostics(compiled.diagnostics, "Compiler Ready");

      return {
        ok: true,
        filename: ctx.editor.getFilename(),
        version,
        line_count: limitCheck.lines,
        byte_length: limitCheck.bytes,
        object_count: compiled.ir.objects.length,
        diagnostics: compiled.diagnostics,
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
        ctx.editor.setDiagnostics(compiled.diagnostics, "Compiler Ready");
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
    },
  };

  return [
    getSceneYaml,
    checkScene,
    listAvailableModels,
    getSceneMetadata,
    setCameraView,
    updateSceneYaml,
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
