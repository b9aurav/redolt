/**
 * Shared pre-build YAML input guards (imported by both main thread and worker).
 * Mirrors Stage 1 limits to prevent oversized or deeply nested payloads from external callers.
 */

export const MAX_YAML_BYTES = 64 * 1024; // 64 KB
export const MAX_YAML_LINES = 1500;
export const MAX_NESTING_DEPTH = 32;
export const MAX_OBJECTS = 2000;
export const MAX_PARTS_PER_OBJECT = 64;
export const MAX_ACTIONS = 200;
export const MAX_CUSTOM_MODEL_FILES = 10;

const MODEL_SLUG_PATH_RE = /^models\/[a-z][a-z0-9_-]{1,40}\.model\.yaml$/;
const SCENE_SLUG_FILENAME_RE = /^[a-z][a-z0-9_-]{1,40}\.yaml$/;

const BUNDLED_MODEL_PATHS = new Set<string>([
  "models/audio_console.model.yaml",
  "models/audio_dial.model.yaml",
  "models/iphone_v2.model.yaml",
  "models/lowpoly_owl.model.yaml",
  "models/potted_plant.model.yaml",
  "models/robot.model.yaml",
  "models/studio_plinth.model.yaml",
]);

export function isBundledModelPath(relPath: string): boolean {
  return BUNDLED_MODEL_PATHS.has(relPath);
}

export function validateSceneFilename(
  filename: string,
): { ok: true; normalized: string } | { ok: false; detail: string } {
  if (typeof filename !== "string" || !filename.trim()) {
    return { ok: false, detail: "Scene filename must be a non-empty string." };
  }
  if (
    filename.includes("\\") ||
    filename.startsWith("/") ||
    filename.includes("://") ||
    filename.includes("\0")
  ) {
    return { ok: false, detail: `Invalid scene filename '${filename}': disallowed separator or scheme.` };
  }
  const normalized = filename.trim().replace(/^\.\//, "");
  if (normalized.includes("..") || normalized.includes("/")) {
    return { ok: false, detail: `Invalid scene filename '${filename}': subdirectories and path traversal are forbidden.` };
  }
  if (!SCENE_SLUG_FILENAME_RE.test(normalized)) {
    return {
      ok: false,
      detail: `Scene filename '${filename}' must match '<slug>.yaml' using lowercase letters, digits, '-' or '_' (2-41 chars, starting with a-z).`,
    };
  }
  return { ok: true, normalized };
}

export interface LimitCheckResult {
  ok: boolean;
  reason?: "E_LIMIT_EXCEEDED";
  detail?: string;
  message?: string;
  bytes: number;
  lines: number;
  maxDepth: number;
  objectCount: number;
  actionCount: number;
}

const encoder = new TextEncoder();

interface StructuralScan {
  maxDepth: number;
  objectCount: number;
  maxPartsPerObject: number;
  actionCount: number;
}

function scanYamlStructure(yamlText: string): StructuralScan {
  let maxDepth = 0;
  let flowDepth = 0;
  const indentStack: number[] = [0];

  let topSection: string | null = null;
  let objectIndent: number | null = null;
  let actionIndent: number | null = null;
  let partsIndent: number | null = null;
  let partItemIndent: number | null = null;
  let inPartsSubblock = false;
  let currentPartsCount = 0;

  let objectCount = 0;
  let maxPartsPerObject = 0;
  let actionCount = 0;

  const lines = yamlText.split(/\r?\n/);

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    if (!trimmed || trimmed.startsWith("#")) {
      continue;
    }

    let inSingle = false;
    let inDouble = false;
    for (let i = 0; i < rawLine.length; i += 1) {
      const ch = rawLine[i];
      if (ch === "'" && !inDouble) {
        inSingle = !inSingle;
      } else if (ch === '"' && !inSingle && rawLine[i - 1] !== "\\") {
        inDouble = !inDouble;
      } else if (!inSingle && !inDouble) {
        if (ch === "#" && (i === 0 || /\s/.test(rawLine[i - 1]))) {
          break;
        }
        if (ch === "{" || ch === "[") {
          flowDepth += 1;
          if (indentStack.length + flowDepth > maxDepth) {
            maxDepth = indentStack.length + flowDepth;
          }
        } else if (ch === "}" || ch === "]") {
          flowDepth = Math.max(0, flowDepth - 1);
        }
      }
    }

    const leadingSpaces = rawLine.length - rawLine.replace(/^\s+/, "").length;
    while (indentStack.length > 1 && leadingSpaces < indentStack[indentStack.length - 1]) {
      indentStack.pop();
    }
    if (leadingSpaces > indentStack[indentStack.length - 1]) {
      indentStack.push(leadingSpaces);
    }
    const currentDepth = indentStack.length + flowDepth;
    if (currentDepth > maxDepth) {
      maxDepth = currentDepth;
    }

    // Track approximate object/part/action counts at zero-flow nesting
    if (flowDepth === 0) {
      if (leadingSpaces === 0) {
        const topMatch = trimmed.match(/^([A-Za-z_][A-Za-z0-9_]*)\s*:/);
        topSection = topMatch ? topMatch[1] : null;
        objectIndent = null;
        actionIndent = null;
        partsIndent = null;
        partItemIndent = null;
        inPartsSubblock = false;
        currentPartsCount = 0;
        continue;
      }

      if (topSection === "objects") {
        if (objectIndent === null) {
          objectIndent = leadingSpaces;
        }
        if (leadingSpaces === objectIndent && /^[A-Za-z0-9_-]+\s*:/.test(trimmed)) {
          objectCount += 1;
          inPartsSubblock = false;
          partsIndent = null;
          partItemIndent = null;
          currentPartsCount = 0;
        } else if (leadingSpaces > objectIndent) {
          if (!inPartsSubblock && /^parts\s*:/.test(trimmed)) {
            inPartsSubblock = true;
            partsIndent = leadingSpaces;
            partItemIndent = null;
            currentPartsCount = 0;
          } else if (inPartsSubblock && partsIndent !== null) {
            if (leadingSpaces <= partsIndent) {
              inPartsSubblock = false;
              partsIndent = null;
              partItemIndent = null;
            } else {
              if (partItemIndent === null) {
                partItemIndent = leadingSpaces;
              }
              if (leadingSpaces === partItemIndent && /^[A-Za-z0-9_-]+\s*:/.test(trimmed)) {
                currentPartsCount += 1;
                if (currentPartsCount > maxPartsPerObject) {
                  maxPartsPerObject = currentPartsCount;
                }
              }
            }
          }
        }
      } else if (topSection === "actions") {
        if (actionIndent === null) {
          actionIndent = leadingSpaces;
        }
        if (leadingSpaces === actionIndent && /^[A-Za-z0-9_-]+\s*:/.test(trimmed)) {
          actionCount += 1;
        }
      }
    }
  }

  return {
    maxDepth,
    objectCount,
    maxPartsPerObject,
    actionCount,
  };
}

export function estimateYamlNestingDepth(yamlText: string): number {
  return scanYamlStructure(yamlText).maxDepth;
}

export function validateYamlLimits(yamlText: string): LimitCheckResult {
  if (typeof yamlText !== "string") {
    const detail = "YAML payload must be a string.";
    return {
      ok: false,
      reason: "E_LIMIT_EXCEEDED",
      detail,
      message: detail,
      bytes: 0,
      lines: 0,
      maxDepth: 0,
      objectCount: 0,
      actionCount: 0,
    };
  }

  const bytes = encoder.encode(yamlText).length;
  const lines = yamlText === "" ? 0 : yamlText.split(/\r?\n/).length;
  const scan = scanYamlStructure(yamlText);

  const fail = (detail: string): LimitCheckResult => ({
    ok: false,
    reason: "E_LIMIT_EXCEEDED",
    detail,
    message: detail,
    bytes,
    lines,
    maxDepth: scan.maxDepth,
    objectCount: scan.objectCount,
    actionCount: scan.actionCount,
  });

  if (bytes > MAX_YAML_BYTES) {
    return fail(`YAML payload (${bytes} bytes) exceeds ${MAX_YAML_BYTES} byte limit.`);
  }
  if (lines > MAX_YAML_LINES) {
    return fail(`YAML line count (${lines}) exceeds ${MAX_YAML_LINES} line limit.`);
  }
  if (scan.maxDepth > MAX_NESTING_DEPTH) {
    return fail(`YAML nesting depth (${scan.maxDepth}) exceeds ${MAX_NESTING_DEPTH} level limit.`);
  }
  if (scan.objectCount > MAX_OBJECTS) {
    return fail(`Object count (${scan.objectCount}) exceeds ${MAX_OBJECTS} object limit.`);
  }
  if (scan.maxPartsPerObject > MAX_PARTS_PER_OBJECT) {
    return fail(`Parts per object (${scan.maxPartsPerObject}) exceeds ${MAX_PARTS_PER_OBJECT} part limit.`);
  }
  if (scan.actionCount > MAX_ACTIONS) {
    return fail(`Action count (${scan.actionCount}) exceeds ${MAX_ACTIONS} action limit.`);
  }

  return {
    ok: true,
    bytes,
    lines,
    maxDepth: scan.maxDepth,
    objectCount: scan.objectCount,
    actionCount: scan.actionCount,
  };
}

export function validateModelOverridePath(relPath: string): { ok: true; normalized: string } | { ok: false; detail: string } {
  if (typeof relPath !== "string" || !relPath.trim()) {
    return { ok: false, detail: "Model override path must be a non-empty string." };
  }
  if (relPath.includes("\\") || relPath.startsWith("/") || relPath.includes("://") || relPath.includes("\0")) {
    return { ok: false, detail: `Invalid model override path '${relPath}': disallowed separator or scheme.` };
  }
  const normalized = relPath.trim().replace(/^\.\//, "");
  const segments = normalized.split("/");
  if (segments.some((seg) => !seg || seg === "." || seg === "..")) {
    return { ok: false, detail: `Invalid model override path '${relPath}': path traversal is forbidden.` };
  }
  if (!MODEL_SLUG_PATH_RE.test(normalized)) {
    return {
      ok: false,
      detail: `Model override path '${relPath}' must match 'models/<slug>.model.yaml' using lowercase letters, digits, '-' or '_' (2-41 chars, starting with a-z).`,
    };
  }
  return { ok: true, normalized };
}

export function validateScenePayloadLimits(
  yamlText: string,
  modelOverrides?: Record<string, string>,
): LimitCheckResult {
  const baseCheck = validateYamlLimits(yamlText);
  if (!baseCheck.ok) {
    return baseCheck;
  }

  if (!modelOverrides || typeof modelOverrides !== "object") {
    return baseCheck;
  }

  let totalBytes = baseCheck.bytes;
  let totalLines = baseCheck.lines;
  let maxDepth = baseCheck.maxDepth;
  let maxObjects = baseCheck.objectCount;
  let maxActions = baseCheck.actionCount;

  const fail = (detail: string): LimitCheckResult => ({
    ok: false,
    reason: "E_LIMIT_EXCEEDED",
    detail,
    message: detail,
    bytes: totalBytes,
    lines: totalLines,
    maxDepth,
    objectCount: maxObjects,
    actionCount: maxActions,
  });

  let customCount = 0;

  for (const [rawPath, content] of Object.entries(modelOverrides)) {
    const pathCheck = validateModelOverridePath(rawPath);
    if (!pathCheck.ok) {
      return fail(pathCheck.detail);
    }
    if (!BUNDLED_MODEL_PATHS.has(pathCheck.normalized)) {
      customCount += 1;
      if (customCount > MAX_CUSTOM_MODEL_FILES) {
        return fail(
          `Custom model count (${customCount}) exceeds maximum ${MAX_CUSTOM_MODEL_FILES} custom model files per session.`,
        );
      }
    }
    if (typeof content !== "string") {
      return fail(`Model override '${pathCheck.normalized}' must be a string.`);
    }
    const modelCheck = validateYamlLimits(content);
    totalBytes += encoder.encode(content).length;
    totalLines += content === "" ? 0 : content.split(/\r?\n/).length;
    maxDepth = Math.max(maxDepth, modelCheck.maxDepth);
    maxObjects = Math.max(maxObjects, modelCheck.objectCount);
    maxActions = Math.max(maxActions, modelCheck.actionCount);

    if (!modelCheck.ok) {
      return fail(`Model '${pathCheck.normalized}': ${modelCheck.detail ?? "limit exceeded"}`);
    }
    if (totalBytes > MAX_YAML_BYTES) {
      return fail(`Combined scene + model payload (${totalBytes} bytes) exceeds ${MAX_YAML_BYTES} byte limit.`);
    }
    if (totalLines > MAX_YAML_LINES) {
      return fail(`Combined scene + model line count (${totalLines}) exceeds ${MAX_YAML_LINES} line limit.`);
    }
  }

  return {
    ok: true,
    bytes: totalBytes,
    lines: totalLines,
    maxDepth,
    objectCount: maxObjects,
    actionCount: maxActions,
  };
}

export function parseModelOverrides(
  rawOverrides: unknown,
):
  | { ok: true; overrides: Record<string, string> }
  | { ok: false; reason: "E_INVALID_ARGS" | "E_INVALID_PATH"; message: string; badKey?: string } {
  if (rawOverrides === undefined) {
    return { ok: true, overrides: {} };
  }
  const overrides: Record<string, string> = {};

  if (Array.isArray(rawOverrides)) {
    for (let i = 0; i < rawOverrides.length; i += 1) {
      const item = rawOverrides[i];
      if (item === null || typeof item !== "object" || Array.isArray(item)) {
        return {
          ok: false,
          reason: "E_INVALID_ARGS",
          message: `model_overrides[${i}] must be an object with 'path' and 'yaml' strings.`,
        };
      }
      const entry = item as Record<string, unknown>;
      const rawKey = typeof entry.path === "string" ? entry.path : "";
      const pathCheck = validateModelOverridePath(rawKey);
      if (!pathCheck.ok) {
        return {
          ok: false,
          reason: "E_INVALID_PATH",
          message: pathCheck.detail,
          badKey: rawKey || `model_overrides[${i}]`,
        };
      }
      if (typeof entry.yaml !== "string") {
        return {
          ok: false,
          reason: "E_INVALID_ARGS",
          message: `model_overrides['${pathCheck.normalized}'].yaml must be a string.`,
        };
      }
      overrides[pathCheck.normalized] = entry.yaml;
    }
    return { ok: true, overrides };
  }

  if (rawOverrides === null || typeof rawOverrides !== "object") {
    return {
      ok: false,
      reason: "E_INVALID_ARGS",
      message: "model_overrides must be an array of { path, yaml } or an object mapping 'models/<name>.model.yaml' paths to YAML strings.",
    };
  }
  for (const [rawKey, rawVal] of Object.entries(rawOverrides as Record<string, unknown>)) {
    const pathCheck = validateModelOverridePath(rawKey);
    if (!pathCheck.ok) {
      return {
        ok: false,
        reason: "E_INVALID_PATH",
        message: pathCheck.detail,
        badKey: rawKey,
      };
    }
    if (typeof rawVal !== "string") {
      return {
        ok: false,
        reason: "E_INVALID_ARGS",
        message: `model_overrides['${pathCheck.normalized}'] must be a string.`,
      };
    }
    overrides[pathCheck.normalized] = rawVal;
  }
  return { ok: true, overrides };
}
