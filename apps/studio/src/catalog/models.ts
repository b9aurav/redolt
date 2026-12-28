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

function stripFileStem(rawName: string): string {
  const base = rawName.trim().replace(/\\/g, "/").replace(/\/+$/, "").split("/").pop() ?? "";
  if (!base) return "";
  return base.replace(/\.ya?ml$/i, "").replace(/\.[a-z0-9]{1,8}$/i, "");
}

function unquoteYamlScalar(raw: string): string {
  const trimmed = raw.trim();
  if (
    trimmed.length >= 2 &&
    ((trimmed.startsWith('"') && trimmed.endsWith('"')) ||
      (trimmed.startsWith("'") && trimmed.endsWith("'")))
  ) {
    return trimmed.slice(1, -1).trim();
  }
  return trimmed;
}

/** Extract the output filename stem from scene YAML `output:` (scalar or mapping `path:`). */
export function parseOutputStemFromYaml(yamlText: string): string | null {
  const lines = yamlText.split(/\r?\n/);
  let inOutputBlock = false;
  let outputIndent = 0;

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;

    const indent = rawLine.length - rawLine.trimStart().length;
    if (inOutputBlock) {
      if (indent <= outputIndent) {
        inOutputBlock = false;
      } else {
        const pathMatch = trimmed.match(/^path\s*:\s*([^#]+)/);
        if (pathMatch) {
          const stem = stripFileStem(unquoteYamlScalar(pathMatch[1]));
          return stem || null;
        }
        continue;
      }
    }

    const outMatch = rawLine.match(/^(\s*)output\s*:\s*(.*)$/);
    if (!outMatch || outMatch[1].length !== 0) continue;

    outputIndent = outMatch[1].length;
    const rhs = outMatch[2].replace(/\s+#.*$/, "").trim();
    if (!rhs) {
      inOutputBlock = true;
      continue;
    }
    if (rhs.startsWith("{") && rhs.endsWith("}")) {
      const flowPath = rhs.match(/(?:^|[,{\s])path\s*:\s*([^,}]+)/);
      if (flowPath) {
        const stem = stripFileStem(unquoteYamlScalar(flowPath[1]));
        return stem || null;
      }
      return null;
    }
    const stem = stripFileStem(unquoteYamlScalar(rhs));
    return stem || null;
  }

  return null;
}

export interface SceneLabelInputs {
  yamlText: string;
  uploadedFilename?: string | null;
  uploadedYaml?: string | null;
  presetName?: string | null;
  presetYaml?: string | null;
}

/** Resolve top-left HUD scene label: uploaded stem > unchanged preset > `output:` stem > untitled_scene. */
export function resolveSceneDisplayLabel(input: SceneLabelInputs): string {
  const normYaml = input.yamlText.replace(/\r\n/g, "\n");
  if (
    input.uploadedFilename &&
    input.uploadedYaml !== undefined &&
    input.uploadedYaml !== null &&
    normYaml === input.uploadedYaml.replace(/\r\n/g, "\n")
  ) {
    const stem = stripFileStem(input.uploadedFilename);
    if (stem) return stem;
  }
  if (
    input.presetName &&
    input.presetYaml !== undefined &&
    input.presetYaml !== null &&
    normYaml === input.presetYaml.replace(/\r\n/g, "\n")
  ) {
    return input.presetName;
  }
  return parseOutputStemFromYaml(normYaml) ?? "untitled_scene";
}

export interface BundledExampleEntry {
  yamlPath: string;
  filename: string;
  preloadIrPath?: string;
}

export const BUNDLED_EXAMPLES: Record<string, BundledExampleEntry> = {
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

/** Merge `mountedExamples` paths from `py/manifest.json` with built-in Studio defaults. */
export function mergeMountedExamples(
  mountedExamples: readonly string[],
  baseCatalog: Record<string, BundledExampleEntry> = BUNDLED_EXAMPLES,
): Record<string, BundledExampleEntry> {
  const merged: Record<string, BundledExampleEntry> = {};

  if (Object.hasOwn(baseCatalog, "audio_dial")) {
    merged.audio_dial = { ...baseCatalog.audio_dial };
  }

  const fromManifest: Array<[string, BundledExampleEntry]> = [];
  for (const rawPath of mountedExamples) {
    if (typeof rawPath !== "string") continue;
    const norm = rawPath.trim().replace(/\\/g, "/").replace(/^\.\//, "");
    if (!norm.startsWith("preload/examples/") || !norm.endsWith(".yaml")) continue;
    if (norm.endsWith(".model.yaml") || norm.includes("..")) continue;
    const filename = norm.slice("preload/examples/".length);
    if (!filename || filename.includes("/")) continue;
    const key = filename.slice(0, -".yaml".length);
    if (!key || key === "audio_dial") continue;
    const existing = Object.hasOwn(baseCatalog, key) ? baseCatalog[key] : undefined;
    fromManifest.push([
      key,
      {
        yamlPath: norm,
        filename,
        ...(existing?.preloadIrPath ? { preloadIrPath: existing.preloadIrPath } : {}),
      },
    ]);
  }

  fromManifest.sort((a, b) => a[0].localeCompare(b[0]));
  for (const [key, entry] of fromManifest) {
    merged[key] = entry;
  }

  for (const [key, entry] of Object.entries(baseCatalog)) {
    if (Object.hasOwn(merged, key)) continue;
    if (fromManifest.length === 0 || !entry.yamlPath.startsWith("preload/examples/")) {
      merged[key] = { ...entry };
    }
  }

  return merged;
}

/** Fetch Studio's full example catalog from `py/manifest.json` (generated by `prepare_pyodide.py`). */
export async function loadExampleCatalog(
  baseUrl: string,
  baseCatalog: Record<string, BundledExampleEntry> = BUNDLED_EXAMPLES,
): Promise<Record<string, BundledExampleEntry>> {
  try {
    const res = await fetch(`${baseUrl}py/manifest.json`, { cache: "no-store" });
    if (!res.ok) {
      return { ...baseCatalog };
    }
    const manifest = (await res.json()) as { mountedExamples?: unknown } | null;
    const mounted = Array.isArray(manifest?.mountedExamples)
      ? manifest.mountedExamples.filter((item): item is string => typeof item === "string")
      : [];
    if (mounted.length === 0) {
      return { ...baseCatalog };
    }
    return mergeMountedExamples(mounted, baseCatalog);
  } catch {
    return { ...baseCatalog };
  }
}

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
