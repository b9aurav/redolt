import type { SceneIR } from "@engine-three/types";
import { buildSceneMetadataSnapshot } from "../catalog/metadata";
import {
  loadBundledModelSource,
  loadFallbackModelCatalog,
  parseModelParams,
} from "../catalog/models";
import {
  StudioTransport,
  type CallerStorageLike,
} from "../transport/studio-transport";
import {
  parseModelOverrides,
  validateModelOverridePath,
  validateScenePayloadLimits,
  validateYamlLimits,
} from "../worker/limits";
import {
  runBridgeUpdateWindow,
  WRITE_CALLER_ORIGINS,
} from "./update-window";

interface BridgeActionDefinition {
  name: string;
  description: string;
  effect: "read" | "write" | "irreversible";
  availability: "bridge";
  callerOrigins: string[];
  confirmsInWindow?: boolean;
  inputSchema: Record<string, unknown>;
  execute: (
    args: Record<string, unknown>,
    context?: { callerOrigin?: string; requestId?: string },
  ) => unknown | Promise<unknown>;
}

interface ActionRegistryFacade {
  register: (definition: BridgeActionDefinition) => void;
}

const READ_CALLER_ORIGINS = ["*"];

function resolveSiteBase(): string {
  // bridge/action-bridge.html sits one folder below the published site root.
  if (typeof location !== "undefined" && location.href) {
    return new URL("../", location.href).href;
  }
  return new URL("../", import.meta.url).href;
}

function getSafeStorage(): CallerStorageLike | undefined {
  try {
    if (typeof window !== "undefined" && window.localStorage) {
      return window.localStorage;
    }
  } catch {
    // Ignore strict sandbox / third-party storage blocks; StudioTransport falls back to memory.
  }
  return undefined;
}

/**
 * Shared bridge actions for external Open Agentic Websites calling Redolt Studio.
 * Runs in bridge/action-bridge.html without initializing Three.js.
 */
export function registerActions(registry: ActionRegistryFacade): void {
  const siteBase = resolveSiteBase();
  let sharedTransport: StudioTransport | null = null;

  const getTransport = (): StudioTransport => {
    if (!sharedTransport) {
      sharedTransport = new StudioTransport({
        baseUrl: siteBase,
        callerStorage: getSafeStorage(),
      });
    }
    return sharedTransport;
  };

  registry.register({
    name: "check_scene",
    description:
      "Run deterministic Stage 1 Redolt YAML validation in the self-hosted Pyodide worker (enforces 64 KB / 1,500-line / nesting limits, 5s timeout, and 6 checks/minute per-origin rate limiting). Returns exact line:col diagnostics without mutating state.",
    effect: "read",
    availability: "bridge",
    callerOrigins: READ_CALLER_ORIGINS,
    inputSchema: {
      type: "object",
      properties: {
        yaml: {
          type: "string",
          minLength: 1,
          maxLength: 65536,
          description:
            "Redolt YAML text to validate. Defaults to the reference audio_dial scene when omitted.",
        },
        model_overrides: {
          type: "array",
          minItems: 0,
          maxItems: 16,
          description:
            "Optional list of {path, yaml} model overrides ('models/<name>.model.yaml') to validate alongside scene YAML.",
          items: {
            type: "object",
            additionalProperties: false,
            required: ["path", "yaml"],
            properties: {
              path: {
                type: "string",
                minLength: 1,
                maxLength: 160,
              },
              yaml: {
                type: "string",
                minLength: 1,
                maxLength: 65536,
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
      const caller = callCtx?.callerOrigin || "external";
      const transport = getTransport();

      const access = transport.peekCallerAccess(caller);
      if (!access.ok) {
        return {
          ok: false,
          valid: false,
          reason: access.reason,
          retry_after_ms: access.retry_after_ms,
          message: access.detail,
          diagnostics: [],
        };
      }

      let candidate = typeof args.yaml === "string" ? args.yaml : "";
      if (!candidate) {
        const res = await fetch(`${siteBase}preload/audio_dial.yaml`, { cache: "no-store" });
        if (!res.ok) {
          return {
            ok: false,
            valid: false,
            reason: "E_ASSET_MISSING",
            message: `Failed to fetch default scene YAML (${res.status}).`,
            diagnostics: [],
          };
        }
        candidate = await res.text();
      }

      const parsedOverrides = parseModelOverrides(args.model_overrides);
      if (!parsedOverrides.ok) {
        return {
          ok: false,
          valid: false,
          reason: parsedOverrides.reason,
          message: parsedOverrides.message,
          diagnostics: [],
        };
      }
      const validatedOverrides =
        Object.keys(parsedOverrides.overrides).length > 0
          ? parsedOverrides.overrides
          : undefined;

      const limitCheck = validatedOverrides
        ? validateScenePayloadLimits(candidate, validatedOverrides)
        : validateYamlLimits(candidate);
      if (!limitCheck.ok) {
        const message = limitCheck.detail ?? limitCheck.message ?? "YAML limit exceeded.";
        return {
          ok: false,
          valid: false,
          reason: limitCheck.reason ?? "E_LIMIT_EXCEEDED",
          message,
          diagnostics: [
            {
              code: "E_LIMIT_EXCEEDED",
              severity: "error",
              line: 1,
              column: 1,
              path: "<root>",
              message,
            },
          ],
        };
      }

      if (transport.getState() === "BOOTING") {
        void transport.start();
      }
      if (transport.getState() !== "READY") {
        const ready = await transport.whenReady(25_000);
        if (!ready) {
          return {
            ok: false,
            valid: false,
            reason: "E_NOT_READY",
            retry_after_ms: 2000,
            message: `Pyodide Stage 1 compiler is ${transport.getState()}; retry shortly.`,
            diagnostics: [],
          };
        }
      }

      const res = await transport.check(candidate, {
        verifyGeometry: Boolean(args.verify_geometry),
        fileLabel: "scene.yaml",
        caller,
        modelOverrides: validatedOverrides,
      });

      if (!res.ok) {
        return {
          ok: false,
          valid: false,
          reason: res.reason ?? "E_INTERNAL",
          retry_after_ms: res.retry_after_ms,
          message: res.detail ?? res.diagnostics[0]?.message ?? "Check did not complete.",
          diagnostics: res.diagnostics,
        };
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
  });

  registry.register({
    name: "get_model_yaml",
    description:
      "Read a bundled Redolt Studio parametric .model.yaml source file under models/.",
    effect: "read",
    availability: "bridge",
    callerOrigins: READ_CALLER_ORIGINS,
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
    execute: async (args, callCtx) => {
      const caller = callCtx?.callerOrigin || "external";
      const access = getTransport().peekCallerAccess(caller);
      if (!access.ok) {
        return {
          ok: false,
          reason: access.reason,
          retry_after_ms: access.retry_after_ms,
          message: access.detail,
        };
      }
      const pathCheck = validateModelOverridePath(String(args.path ?? ""));
      if (!pathCheck.ok) {
        return {
          ok: false,
          reason: "E_INVALID_PATH",
          message: pathCheck.detail,
        };
      }
      const yaml = await loadBundledModelSource(siteBase, pathCheck.normalized);
      if (yaml === null) {
        return {
          ok: false,
          reason: "E_MODEL_NOT_FOUND",
          message: `Bundled model '${pathCheck.normalized}' was not found.`,
        };
      }
      return {
        ok: true,
        path: pathCheck.normalized,
        params: parseModelParams(yaml),
        yaml,
      };
    },
  });

  registry.register({
    name: "list_available_models",
    description:
      "List all bundled parametric .model.yaml files and built-in models in Redolt Studio along with their configurable parameter names.",
    effect: "read",
    availability: "bridge",
    callerOrigins: READ_CALLER_ORIGINS,
    inputSchema: {
      type: "object",
      properties: {},
      additionalProperties: false,
    },
    execute: async () => {
      const models = await loadFallbackModelCatalog(siteBase);
      return {
        ok: true,
        models,
      };
    },
  });

  registry.register({
    name: "get_scene_metadata",
    description:
      "Read Redolt Studio's default compiled scene metadata: objects, parent hierarchy, cameras, lights, and video dimensions/fps.",
    effect: "read",
    availability: "bridge",
    callerOrigins: READ_CALLER_ORIGINS,
    inputSchema: {
      type: "object",
      properties: {},
      additionalProperties: false,
    },
    execute: async () => {
      const res = await fetch(`${siteBase}preload/audio_dial.ir.json`, { cache: "no-store" });
      if (!res.ok) {
        return {
          ok: false,
          reason: "E_NOT_READY",
          retry_after_ms: 2000,
          message: `Failed to fetch precompiled scene IR (${res.status}).`,
        };
      }
      const ir = (await res.json()) as SceneIR;
      const spatialSummary = getTransport().getLastSpatialSummary();
      return {
        ok: true,
        ...buildSceneMetadataSnapshot("audio_dial", ir, { spatialSummary }),
      };
    },
  });

  registry.register({
    name: "update_scene_yaml",
    description:
      "Validate, compile, and apply updated scene YAML in Redolt Studio. Opens Redolt Studio's own confirmation window on Redolt's origin so the visitor reviews and confirms before compilation or storage.",
    effect: "irreversible",
    availability: "bridge",
    callerOrigins: WRITE_CALLER_ORIGINS,
    confirmsInWindow: true,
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
      const callerOrigin = callCtx?.callerOrigin || "external";
      return runBridgeUpdateWindow(args, callerOrigin, { getTransport });
    },
  });
}
