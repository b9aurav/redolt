import { parseSceneImports } from "./models";

/** Minimal compiling `.model.yaml` starter derived from Redolt Studio schema. */
export function buildNewModelTemplate(modelName: string): string {
  return [
    `model: ${modelName}`,
    "model_version: 1.0.0",
    "crease_deg: 28",
    "params:",
    "  radius: {type: number, default: 0.045, min: 0.01, max: 0.5}",
    "  height: {type: number, default: 0.035, min: 0.005, max: 0.5}",
    '  color:  {type: color, default: "#262B34"}',
    "anchors:",
    '  top_surface: [0.0, 0.0, "$height"]',
    "parts:",
    "  body:",
    "    op: cylinder",
    "    radius: $radius",
    "    height: $height",
    "    segments: 48",
    "    cap_bevel: {width: 0.003, segments: 2}",
    "    material: {color: $color, metallic: 0.25, roughness: 0.45}",
    "",
  ].join("\n");
}

/** Minimal compiling standalone `.yaml` scene starter derived from Redolt Studio schema. */
export function buildNewSceneTemplate(sceneName: string): string {
  return [
    `# ${sceneName}.yaml`,
    "video: {length: 4s, fps: 24, size: 1280x720, quality: low, seed: 1}",
    "",
    "objects:",
    "  subject:",
    "    position: center",
    "    parts:",
    "      base:",
    "        shape: box",
    "        size: [0.16, 0.16, 0.04]",
    "        bevel: 0.004",
    '        color: "#262B34"',
    "        metallic: 0.2",
    "        roughness: 0.5",
    "",
    "scene:",
    '  background: "#0B0E14"',
    '  floor: {color: "#0E1118"}',
    "  light: studio_soft",
    "",
    "camera: {view: three_quarter, shot: medium, fit: box, look_at: subject}",
    `output: ${sceneName}.mp4`,
    "",
  ].join("\n");
}

/** Idempotently add `modelRelPath` to the scene YAML's top-level `import:` list. */
export function appendImportToSceneYaml(sceneYaml: string, modelRelPath: string): string {
  const normalized = modelRelPath.trim().replace(/^\.\//, "");
  if (!normalized) return sceneYaml;
  if (parseSceneImports(sceneYaml).includes(normalized)) {
    return sceneYaml;
  }

  const lines = sceneYaml.split(/\r?\n/);
  const eol = sceneYaml.includes("\r\n") ? "\r\n" : "\n";

  for (let i = 0; i < lines.length; i += 1) {
    const match = lines[i].match(/^import\s*:\s*(.*)$/);
    if (!match) continue;

    const rawRhs = match[1];
    const commentMatch = rawRhs.match(/(\s+#.*)$/);
    const trailingComment = commentMatch ? commentMatch[1] : "";
    const rhs = (commentMatch ? rawRhs.slice(0, rawRhs.length - trailingComment.length) : rawRhs).trim();

    if (rhs.startsWith("[") && rhs.endsWith("]")) {
      const inner = rhs.slice(1, -1).trim();
      const updated = inner ? `[${inner}, ${normalized}]` : `[${normalized}]`;
      lines[i] = `import: ${updated}${trailingComment}`;
      return lines.join(eol);
    }

    if (rhs) {
      lines.splice(i, 1, `import:${trailingComment}`, `  - ${rhs}`, `  - ${normalized}`);
      return lines.join(eol);
    }

    // Block list under `import:`
    let insertAt = i + 1;
    let itemIndent = "  ";
    for (let j = i + 1; j < lines.length; j += 1) {
      const cur = lines[j];
      const trimmed = cur.trim();
      if (!trimmed || trimmed.startsWith("#")) {
        continue;
      }
      if (/^\S/.test(cur)) {
        break;
      }
      const listItemMatch = cur.match(/^(\s+)-\s+/);
      if (listItemMatch) {
        itemIndent = listItemMatch[1];
        insertAt = j + 1;
      }
    }
    lines.splice(insertAt, 0, `${itemIndent}- ${normalized}`);
    return lines.join(eol);
  }

  // No top-level `import:` key found; insert before `objects:` or after leading comments.
  let insertIdx = lines.findIndex((line) => /^objects\s*:/.test(line));
  if (insertIdx < 0) {
    insertIdx = 0;
    while (insertIdx < lines.length && (!lines[insertIdx].trim() || lines[insertIdx].trim().startsWith("#"))) {
      insertIdx += 1;
    }
  }
  lines.splice(insertIdx, 0, "import:", `  - ${normalized}`, "");
  return lines.join(eol);
}

/** Remove `modelRelPath` from the top-level `import:` list in a scene YAML string. */
export function removeImportFromSceneYaml(sceneYaml: string, modelRelPath: string): string {
  const normalized = modelRelPath.trim().replace(/^\.\//, "");
  if (!normalized) return sceneYaml;

  const lines = sceneYaml.split(/\r?\n/);
  const eol = sceneYaml.includes("\r\n") ? "\r\n" : "\n";

  for (let i = 0; i < lines.length; i += 1) {
    const match = lines[i].match(/^import\s*:\s*(.*)$/);
    if (!match) continue;

    const rawRhs = match[1];
    const commentMatch = rawRhs.match(/(\s+#.*)$/);
    const trailingComment = commentMatch ? commentMatch[1] : "";
    const rhs = (commentMatch ? rawRhs.slice(0, rawRhs.length - trailingComment.length) : rawRhs).trim();

    if (rhs.startsWith("[") && rhs.endsWith("]")) {
      const items = rhs
        .slice(1, -1)
        .split(",")
        .map((s) => s.trim().replace(/^["']|["']$/g, "").replace(/^\.\//, ""))
        .filter((s) => s && s !== normalized);
      if (items.length === 0) {
        lines.splice(i, 1);
      } else {
        lines[i] = `import: [${items.join(", ")}]${trailingComment}`;
      }
      return lines.join(eol);
    }

    if (rhs) {
      const cleaned = rhs.replace(/^["']|["']$/g, "").replace(/^\.\//, "");
      if (cleaned === normalized) {
        lines.splice(i, 1);
      }
      return lines.join(eol);
    }

    // Block list under `import:`
    let itemCount = 0;
    let removedIndex = -1;
    for (let j = i + 1; j < lines.length; j += 1) {
      const cur = lines[j];
      const trimmed = cur.trim();
      if (!trimmed || trimmed.startsWith("#")) continue;
      if (/^\S/.test(cur)) break;
      const itemMatch = trimmed.match(/^-\s+([^#]+)/);
      if (itemMatch) {
        itemCount += 1;
        const val = itemMatch[1].trim().replace(/^["']|["']$/g, "").replace(/^\.\//, "");
        if (val === normalized) {
          removedIndex = j;
        }
      }
    }
    if (removedIndex >= 0) {
      if (itemCount <= 1) {
        lines.splice(removedIndex, 1);
        lines.splice(i, 1);
      } else {
        lines.splice(removedIndex, 1);
      }
    }
    return lines.join(eol);
  }

  return sceneYaml;
}
