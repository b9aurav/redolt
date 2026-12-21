import type { ModelInfo } from "../worker/protocol";

export const BUNDLED_MODEL_FILES = [
  "audio_console",
  "audio_dial",
  "iphone_v2",
  "lowpoly_owl",
  "potted_plant",
  "robot",
  "studio_plinth",
];

export const BUILTIN_MODELS: ModelInfo[] = [
  { name: "builtin:bottle", source: "builtin", path: "builtin:bottle", params: ["radius", "height"] },
  { name: "builtin:device_body", source: "builtin", path: "builtin:device_body", params: ["width", "depth", "height"] },
  { name: "builtin:gear", source: "builtin", path: "builtin:gear", params: ["teeth", "module", "thickness"] },
  { name: "builtin:pedestal", source: "builtin", path: "builtin:pedestal", params: ["radius", "height"] },
];

/** Extract top-level parameter names from a parametric .model.yaml header. */
export function parseModelParams(yamlText: string): string[] {
  const params: string[] = [];
  const lines = yamlText.split(/\r?\n/);
  let inParams = false;
  for (const line of lines) {
    if (/^params:\s*$/.test(line)) {
      inParams = true;
      continue;
    }
    if (inParams) {
      if (/^\S/.test(line) && !/^\s*#/.test(line)) {
        break;
      }
      const match = line.match(/^\s{2}([A-Za-z_][A-Za-z0-9_]*)\s*:/);
      if (match) {
        params.push(match[1]);
      }
    }
  }
  return params;
}

/** Fetch bundled .model.yaml headers cleanly without spawning Pyodide or Three.js. */
export async function loadFallbackModelCatalog(baseUrl: string): Promise<ModelInfo[]> {
  const entries = await Promise.all(
    BUNDLED_MODEL_FILES.map(async (name): Promise<ModelInfo> => {
      const relPath = `preload/models/${name}.model.yaml`;
      try {
        const res = await fetch(`${baseUrl}${relPath}`, { cache: "no-store" });
        const text = res.ok ? await res.text() : "";
        return {
          name,
          source: "bundled",
          path: `models/${name}.model.yaml`,
          params: text ? parseModelParams(text) : [],
        };
      } catch {
        return {
          name,
          source: "bundled",
          path: `models/${name}.model.yaml`,
          params: [],
        };
      }
    }),
  );
  return [...entries, ...BUILTIN_MODELS];
}

const IMPORT_MODEL_PATTERN = /^models\/[a-z][a-z0-9_-]{1,40}\.model\.yaml$/;

function normalizeImportedModelPath(raw: string): string | null {
  let cleaned = raw.trim();
  if (!cleaned) return null;
  if (
    (cleaned.startsWith('"') && cleaned.endsWith('"')) ||
    (cleaned.startsWith("'") && cleaned.endsWith("'"))
  ) {
    cleaned = cleaned.slice(1, -1).trim();
  }
  if (!cleaned || cleaned.startsWith("builtin:")) return null;
  cleaned = cleaned.replace(/^\.\//, "");
  if (cleaned.includes("..") || cleaned.includes("\\")) return null;
  return IMPORT_MODEL_PATTERN.test(cleaned) ? cleaned : null;
}

/** Extract all raw non-builtin `import:` string entries (preserving unvalidated paths). */
export function parseRawImportRefs(yamlText: string): string[] {
  const refs: string[] = [];
  const seen = new Set<string>();
  const addRaw = (raw: string) => {
    let cleaned = raw.trim();
    if (
      (cleaned.startsWith('"') && cleaned.endsWith('"')) ||
      (cleaned.startsWith("'") && cleaned.endsWith("'"))
    ) {
      cleaned = cleaned.slice(1, -1).trim();
    }
    if (!cleaned || cleaned.startsWith("builtin:")) return;
    if (!seen.has(cleaned)) {
      seen.add(cleaned);
      refs.push(cleaned);
    }
  };

  const lines = yamlText.split(/\r?\n/);
  let inImportList = false;
  let importIndent = 0;

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    if (!trimmed || trimmed.startsWith("#")) {
      continue;
    }

    const indent = rawLine.length - rawLine.trimStart().length;

    if (inImportList) {
      if (indent <= importIndent && !trimmed.startsWith("-")) {
        inImportList = false;
      } else {
        const itemMatch = trimmed.match(/^-\s+([^#]+)/);
        if (itemMatch) {
          addRaw(itemMatch[1]);
        }
        continue;
      }
    }

    const topMatch = rawLine.match(/^(\s*)import\s*:\s*(.*)$/);
    if (!topMatch) continue;

    importIndent = topMatch[1].length;
    const rhs = topMatch[2].replace(/\s+#.*$/, "").trim();
    if (!rhs) {
      inImportList = true;
      continue;
    }
    if (rhs.startsWith("[") && rhs.endsWith("]")) {
      const inner = rhs.slice(1, -1);
      for (const part of inner.split(",")) {
        addRaw(part);
      }
      continue;
    }
    addRaw(rhs);
  }

  return refs;
}

/** Extract imported relative `models/*.model.yaml` paths from scene YAML text. */
export function parseSceneImports(yamlText: string): string[] {
  const results: string[] = [];
  const seen = new Set<string>();
  for (const candidate of parseRawImportRefs(yamlText)) {
    const norm = normalizeImportedModelPath(candidate);
    if (norm && !seen.has(norm)) {
      seen.add(norm);
      results.push(norm);
    }
  }
  return results;
}

const bundledSourceCache = new Map<string, string>();

/** Fetch the baseline source text of a bundled `.model.yaml` file. */
export async function loadBundledModelSource(
  baseUrl: string,
  relPath: string,
): Promise<string | null> {
  const norm = normalizeImportedModelPath(relPath);
  if (!norm) return null;
  const cacheKey = `${baseUrl}|${norm}`;
  const cached = bundledSourceCache.get(cacheKey);
  if (cached !== undefined) {
    return cached;
  }
  try {
    const res = await fetch(`${baseUrl}preload/${norm}`, { cache: "no-store" });
    if (!res.ok) return null;
    const text = await res.text();
    bundledSourceCache.set(cacheKey, text);
    return text;
  } catch {
    return null;
  }
}
