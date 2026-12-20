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
