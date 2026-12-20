import { StudioEditor } from "../ui/editor";
import { CameraViewPreset, StudioViewport } from "../ui/viewport";
import { validateYamlLimits } from "../worker/limits";

export interface ModelCatalogEntry {
  name: string;
  source: "bundled" | "builtin";
  path: string;
  params: string[];
}

export interface StudioActionContext {
  editor: StudioEditor;
  viewport: StudioViewport;
  baseUrl: string;
  models: ModelCatalogEntry[];
  onSceneLoaded?: (name: string) => void;
}

export interface ActionDefinition {
  name: string;
  description: string;
  effect: "read" | "write" | "irreversible";
  inputSchema: Record<string, unknown>;
  execute: (args: Record<string, unknown>) => unknown | Promise<unknown>;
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

const EXAMPLES: Record<string, { yamlPath: string; irPath: string; filename: string }> = {
  audio_dial: {
    yamlPath: "preload/audio_dial.yaml",
    irPath: "preload/audio_dial.ir.json",
    filename: "audio_dial.yaml",
  },
  pedestal: {
    yamlPath: "preload/pedestal.yaml",
    irPath: "preload/pedestal.ir.json",
    filename: "pedestal.yaml",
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
      "Validate Redolt YAML (enforces 64 KB / 1,500-line / nesting limits and returns line:col diagnostics). Does not modify the editor. In Phase S1 preload mode returns E_NOT_READY until the Phase S2 Pyodide worker is wired.",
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
      },
      additionalProperties: false,
    },
    execute: (args) => {
      const candidate = typeof args.yaml === "string" ? args.yaml : ctx.editor.getYaml();
      const limitCheck = validateYamlLimits(candidate);
      if (!limitCheck.ok) {
        ctx.editor.setDiagnostics(
          [
            {
              code: limitCheck.reason ?? "E_LIMIT_EXCEEDED",
              message: limitCheck.message ?? "YAML input limit exceeded.",
              line: 1,
              column: 1,
            },
          ],
          "Compiler: input limit exceeded",
        );
        return {
          ok: false,
          reason: limitCheck.reason ?? "E_LIMIT_EXCEEDED",
          message: limitCheck.message,
          bytes: limitCheck.bytes,
          lines: limitCheck.lines,
        };
      }
      return {
        ok: false,
        reason: "E_NOT_READY",
        retry_after_ms: 2000,
        message: "Phase S1 preload mode: live Pyodide Stage 1 compiler arrives in Phase S2.",
        checked_bytes: limitCheck.bytes,
        checked_lines: limitCheck.lines,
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
    execute: () => ({
      ok: true,
      models: ctx.models,
    }),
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
          message: "Preloaded scene IR is still loading.",
        };
      }
      return {
        ok: true,
        ...meta,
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
      "Replace the editor YAML with updated scene YAML after visitor confirmation. Enforces 64 KB / 1,500-line / nesting limits.",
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
    execute: (args) => {
      const nextYaml = String(args.yaml ?? "");
      const limitCheck = validateYamlLimits(nextYaml);
      if (!limitCheck.ok) {
        return {
          ok: false,
          reason: limitCheck.reason ?? "E_LIMIT_EXCEEDED",
          message: limitCheck.message,
        };
      }
      const version = ctx.editor.setYaml(nextYaml);
      ctx.editor.setDiagnostics(
        [],
        "Compiler: Phase S1 preload mode (YAML updated; live re-compile arrives in Phase S2)",
      );
      return {
        ok: true,
        filename: ctx.editor.getFilename(),
        version,
        line_count: limitCheck.lines,
        byte_length: limitCheck.bytes,
        summary: typeof args.summary === "string" ? args.summary : null,
      };
    },
  };

  const loadExampleScene: ActionDefinition = {
    name: "load_example_scene",
    description:
      "Load a bundled precompiled example scene ('audio_dial' or 'pedestal') into both the editor and 3D viewport after visitor confirmation.",
    effect: "irreversible",
    inputSchema: {
      type: "object",
      additionalProperties: false,
      required: ["example"],
      properties: {
        example: {
          type: "string",
          enum: Object.keys(EXAMPLES),
          description: "Bundled example scene identifier.",
        },
      },
    },
    execute: async (args) => {
      const key = String(args.example ?? "");
      const spec = EXAMPLES[key];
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
      await ctx.viewport.loadPreload(
        key,
        `${ctx.baseUrl}${spec.irPath}`,
        `${ctx.baseUrl}preload/meshes/`,
      );
      const version = ctx.editor.setYaml(yamlText, spec.filename);
      ctx.editor.setDiagnostics([], "Compiler: Phase S1 preload mode");
      ctx.onSceneLoaded?.(key);
      return {
        ok: true,
        example: key,
        filename: spec.filename,
        version,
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

export function bindStudioActions(ctx: StudioActionContext): void {
  const defs = createStudioActions(ctx);
  (globalThis as Record<string, unknown>).__redoltStudioRegisterActions = (
    actions: ActionRegistryFacade,
  ) => {
    for (const def of defs) {
      actions.register(def);
    }
  };
}
