import { parseRawImportRefs } from "../catalog/models";
import { validateModelOverridePath } from "../worker/limits";
import { buildZipBlob, buildZipBytes, type ZipEntryInput } from "./zip";

export interface SceneBundleFile {
  path: string;
  content: string;
  dirty: boolean;
  custom?: boolean;
}

export interface CollectedSceneBundle {
  sceneId: string;
  sceneFilename: string;
  zipFilename: string;
  entries: ZipEntryInput[];
  files: SceneBundleFile[];
  missingPaths: string[];
  rejectedPaths: string[];
}

function safeSceneId(sceneFilename: string): string {
  const base = (sceneFilename.split(/[\\/]/).pop() ?? "scene")
    .replace(/\.(yaml|yml)$/i, "")
    .replace(/[^A-Za-z0-9._-]/g, "_")
    .replace(/^\.+/, "");
  return base || "scene";
}

/**
 * Resolve the live scene YAML, recursively imported `models/*.model.yaml` files,
 * and a generated `README.txt` for local Redolt CLI / Blender execution.
 */
export async function collectSceneBundle(options: {
  sceneFilename: string;
  sceneYaml: string;
  modelBuffers?: Record<string, string>;
  dirtyModelPaths?: Iterable<string>;
  customModelPaths?: Iterable<string>;
  resolveModelSource?: (relPath: string) => Promise<string | null>;
}): Promise<CollectedSceneBundle> {
  const sceneId = safeSceneId(options.sceneFilename);
  const sceneEntryName = `${sceneId}.yaml`;
  const zipFilename = `${sceneId}-bundle.zip`;

  const modelBuffers = options.modelBuffers ?? {};
  const dirtySet = new Set<string>(options.dirtyModelPaths ?? []);
  const customSet = new Set<string>(options.customModelPaths ?? []);

  const resolvedModels: SceneBundleFile[] = [];
  const missingPaths: string[] = [];
  const rejectedPaths: string[] = [];
  const visited = new Set<string>();
  const queue = parseRawImportRefs(options.sceneYaml);

  while (queue.length > 0) {
    const rawRef = queue.shift()!;
    const pathCheck = validateModelOverridePath(rawRef);
    if (!pathCheck.ok) {
      if (!rejectedPaths.includes(rawRef)) {
        rejectedPaths.push(rawRef);
      }
      continue;
    }

    const normPath = pathCheck.normalized;
    if (visited.has(normPath)) {
      continue;
    }
    visited.add(normPath);

    let content: string | null = null;
    if (Object.hasOwn(modelBuffers, normPath)) {
      content = modelBuffers[normPath];
    } else if (options.resolveModelSource) {
      content = await options.resolveModelSource(normPath);
    }

    if (content === null) {
      missingPaths.push(normPath);
      continue;
    }

    resolvedModels.push({
      path: normPath,
      content,
      dirty: dirtySet.has(normPath),
      custom: customSet.has(normPath),
    });

    for (const nestedRef of parseRawImportRefs(content)) {
      queue.push(nestedRef);
    }
  }

  const unimportedCustomModels: SceneBundleFile[] = [];
  for (const customPath of customSet) {
    const check = validateModelOverridePath(customPath);
    if (!check.ok || visited.has(check.normalized)) continue;
    if (!Object.hasOwn(modelBuffers, check.normalized)) continue;
    unimportedCustomModels.push({
      path: check.normalized,
      content: modelBuffers[check.normalized],
      dirty: true,
      custom: true,
    });
  }

  const allExportedModels = [...resolvedModels, ...unimportedCustomModels];

  const fileListLines = [
    `- ${sceneEntryName} (scene entrypoint${dirtySet.size > 0 || unimportedCustomModels.length > 0 ? ", uses local model overrides" : ""})`,
    ...resolvedModels.map(
      (m) => `- ${m.path} (${m.custom ? "created locally" : m.dirty ? "edited locally" : "bundled"})`,
    ),
    ...unimportedCustomModels.map(
      (m) => `- ${m.path} (created locally, not imported by scene)`,
    ),
  ];
  if (missingPaths.length > 0) {
    fileListLines.push(`- Missing imports (not resolved): ${missingPaths.join(", ")}`);
  }
  if (rejectedPaths.length > 0) {
    fileListLines.push(`- Rejected imports (unsafe path): ${rejectedPaths.join(", ")}`);
  }

  const readmeText = [
    "Redolt Studio Scene Bundle",
    "==========================",
    `Scene: ${sceneEntryName}`,
    `Archive: ${zipFilename}`,
    "",
    "Included files:",
    ...fileListLines,
    "",
    "Validate and render locally in Blender:",
    `  redolt check ${sceneEntryName}`,
    `  redolt render ${sceneEntryName}`,
    "",
  ].join("\n");

  const entries: ZipEntryInput[] = [
    { path: sceneEntryName, content: options.sceneYaml },
    ...allExportedModels.map((m) => ({ path: m.path, content: m.content })),
    { path: "README.txt", content: readmeText },
  ];

  return {
    sceneId,
    sceneFilename: sceneEntryName,
    zipFilename,
    entries,
    files: [
      { path: sceneEntryName, content: options.sceneYaml, dirty: true },
      ...allExportedModels,
      { path: "README.txt", content: readmeText, dirty: false },
    ],
    missingPaths,
    rejectedPaths,
  };
}

export async function buildSceneZipBytes(
  options: Parameters<typeof collectSceneBundle>[0],
): Promise<{ bundle: CollectedSceneBundle; bytes: Uint8Array }> {
  const bundle = await collectSceneBundle(options);
  return {
    bundle,
    bytes: buildZipBytes(bundle.entries),
  };
}

export async function buildSceneZipBlob(
  options: Parameters<typeof collectSceneBundle>[0],
): Promise<{ bundle: CollectedSceneBundle; blob: Blob }> {
  const bundle = await collectSceneBundle(options);
  return {
    bundle,
    blob: buildZipBlob(bundle.entries),
  };
}
