/**
 * Shared pre-build YAML input guards (imported by both main thread and worker).
 * Mirrors Stage 1 limits to prevent oversized or deeply nested payloads from external callers.
 */

export const MAX_YAML_BYTES = 64 * 1024; // 64 KB
export const MAX_YAML_LINES = 1500;
export const MAX_NESTING_DEPTH = 32;
export const MAX_OBJECTS = 2000;

export interface LimitCheckResult {
  ok: boolean;
  reason?: "E_LIMIT_EXCEEDED";
  message?: string;
  bytes: number;
  lines: number;
  maxDepth: number;
}

const encoder = new TextEncoder();

export function estimateYamlNestingDepth(yamlText: string): number {
  let maxDepth = 0;
  let flowDepth = 0;
  const indentStack: number[] = [0];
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
  }

  return maxDepth;
}

export function validateYamlLimits(yamlText: string): LimitCheckResult {
  if (typeof yamlText !== "string") {
    return {
      ok: false,
      reason: "E_LIMIT_EXCEEDED",
      message: "YAML payload must be a string.",
      bytes: 0,
      lines: 0,
      maxDepth: 0,
    };
  }

  const bytes = encoder.encode(yamlText).length;
  const lines = yamlText === "" ? 0 : yamlText.split(/\r?\n/).length;
  const maxDepth = estimateYamlNestingDepth(yamlText);

  if (bytes > MAX_YAML_BYTES) {
    return {
      ok: false,
      reason: "E_LIMIT_EXCEEDED",
      message: `YAML payload (${bytes} bytes) exceeds ${MAX_YAML_BYTES} byte limit.`,
      bytes,
      lines,
      maxDepth,
    };
  }

  if (lines > MAX_YAML_LINES) {
    return {
      ok: false,
      reason: "E_LIMIT_EXCEEDED",
      message: `YAML line count (${lines}) exceeds ${MAX_YAML_LINES} line limit.`,
      bytes,
      lines,
      maxDepth,
    };
  }

  if (maxDepth > MAX_NESTING_DEPTH) {
    return {
      ok: false,
      reason: "E_LIMIT_EXCEEDED",
      message: `YAML nesting depth (${maxDepth}) exceeds ${MAX_NESTING_DEPTH} level limit.`,
      bytes,
      lines,
      maxDepth,
    };
  }

  return {
    ok: true,
    bytes,
    lines,
    maxDepth,
  };
}
