/**
 * Comment-preserving dot-path YAML inspection and surgical patching for
 * Redolt scene (`.yaml`) and parametric model (`.model.yaml`) files.
 */

export interface YamlPatchOp {
  file: string;
  path: string;
  value: unknown;
}

export interface YamlPatchDiff {
  file: string;
  path: string;
  oldValue: string;
  newValue: string;
}

export type YamlPatchErrorCode =
  | "E_PATCH_BLOCKED"
  | "E_PATCH_TARGET_NOT_FOUND"
  | "E_INVALID_ARGS"
  | "E_INVALID_PATH"
  | "E_FILE_NOT_FOUND";

export type YamlPatchResult =
  | {
      ok: true;
      yaml: string;
      diffs: YamlPatchDiff[];
    }
  | {
      ok: false;
      code: YamlPatchErrorCode;
      file: string;
      path: string;
      message: string;
    };

const UNSAFE_SEGMENTS = new Set(["__proto__", "constructor", "prototype"]);

const BLOCKED_GEOMETRY_KEYS = new Set([
  "op",
  "shape",
  "kind",
  "profile",
  "path",
  "size",
  "radius",
  "height",
  "depth",
  "bevel",
  "cap_bevel",
  "elevation",
  "position",
  "offset",
  "points",
  "contours",
  "segments",
  "path_segments",
  "fillet",
  "fillet_segments",
  "cap",
  "hollow",
  "anchors",
  "holes",
  "pockets",
  "orient",
  "rotate_deg",
  "mirror",
  "array",
  "cut",
  "smooth",
  "scale_end",
  "vertices",
  "faces",
  "smooth_angle",
  "use",
  "model",
  "model_version",
  "crease_deg",
  "import",
]);

const ALLOWED_VISUAL_LEAF_KEYS = new Set([
  "color",
  "metallic",
  "roughness",
  "emissive",
  "emission",
  "opacity",
  "transmission",
  "ior",
]);

const ALLOWED_MATERIAL_OBJECT_KEYS = new Set([
  ...ALLOWED_VISUAL_LEAF_KEYS,
  "material",
  "roughness_variation",
  "anisotropy",
  "anisotropy_rotation",
  "clearcoat",
  "clearcoat_roughness",
  "sheen",
  "subsurface",
  "bump",
  "strength",
  "amount",
  "scale",
  "seed",
]);

const ALLOWED_SCENE_TOP_KEYS = new Set([
  "actions",
  "scene",
  "camera",
  "cameras",
  "video",
  "controls",
  "states",
  "story",
  "post",
  "output",
  "objects",
]);

const ARRAY_INDEX_RE = /^(0|[1-9][0-9]*)$/;

const STRICT_NUMBER_RE = /^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?$/;

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return Boolean(v) && typeof v === "object" && !Array.isArray(v);
}

function hasUnsafeKeyDeep(val: unknown): string | null {
  if (Array.isArray(val)) {
    for (const item of val) {
      const hit = hasUnsafeKeyDeep(item);
      if (hit) return hit;
    }
    return null;
  }
  if (isPlainObject(val)) {
    for (const key of Object.keys(val)) {
      if (UNSAFE_SEGMENTS.has(key)) return key;
      const hit = hasUnsafeKeyDeep(val[key]);
      if (hit) return hit;
    }
  }
  return null;
}

function findBlockedGeometryKeyDeep(val: unknown): string | null {
  if (Array.isArray(val)) {
    for (const item of val) {
      const hit = findBlockedGeometryKeyDeep(item);
      if (hit) return hit;
    }
    return null;
  }
  if (isPlainObject(val)) {
    for (const key of Object.keys(val)) {
      if (BLOCKED_GEOMETRY_KEYS.has(key)) return key;
      const hit = findBlockedGeometryKeyDeep(val[key]);
      if (hit) return hit;
    }
  }
  return null;
}

/** Split a top-level string outside quotes/brackets at `sep`, stripping comments if requested. */
function splitOutsideDelimiters(text: string, sep: "," | ":"): string[] {
  const parts: string[] = [];
  let start = 0;
  let quote: '"' | "'" | null = null;
  let escaped = false;
  let depthBrace = 0;
  let depthBracket = 0;

  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (quote) {
      if (quote === '"' && ch === "\\" && !escaped) {
        escaped = true;
        continue;
      }
      if (quote === "'" && ch === "'" && text[i + 1] === "'") {
        i += 1;
        continue;
      }
      if (ch === quote && !escaped) {
        quote = null;
      }
      escaped = false;
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (ch === "{") {
      depthBrace += 1;
    } else if (ch === "}" && depthBrace > 0) {
      depthBrace -= 1;
    } else if (ch === "[") {
      depthBracket += 1;
    } else if (ch === "]" && depthBracket > 0) {
      depthBracket -= 1;
    } else if (depthBrace === 0 && depthBracket === 0 && ch === sep) {
      parts.push(text.slice(start, i));
      start = i + 1;
      if (sep === ":") {
        parts.push(text.slice(start));
        return parts;
      }
    }
  }
  parts.push(text.slice(start));
  return parts;
}

function parseSimpleYamlFlowValue(raw: string): { ok: true; value: unknown } | { ok: false } {
  const s = raw.trim();
  if (!s) return { ok: false };
  if (s === "null" || s === "~") return { ok: true, value: null };
  if (s === "true") return { ok: true, value: true };
  if (s === "false") return { ok: true, value: false };
  if (STRICT_NUMBER_RE.test(s)) {
    const num = Number(s);
    if (Number.isFinite(num)) return { ok: true, value: num };
  }
  if (s.startsWith('"') && s.endsWith('"') && s.length >= 2) {
    try {
      return { ok: true, value: JSON.parse(s) };
    } catch {
      return { ok: false };
    }
  }
  if (s.startsWith("'") && s.endsWith("'") && s.length >= 2) {
    return { ok: true, value: s.slice(1, -1).replace(/''/g, "'") };
  }
  if (s.startsWith("[") && s.endsWith("]")) {
    const inner = s.slice(1, -1).trim();
    if (!inner) return { ok: true, value: [] };
    const items = splitOutsideDelimiters(inner, ",");
    const out: unknown[] = [];
    for (const item of items) {
      const parsed = parseSimpleYamlFlowValue(item);
      if (!parsed.ok) return { ok: false };
      out.push(parsed.value);
    }
    return { ok: true, value: out };
  }
  if (s.startsWith("{") && s.endsWith("}")) {
    const inner = s.slice(1, -1).trim();
    if (!inner) return { ok: true, value: {} };
    const entries = splitOutsideDelimiters(inner, ",");
    const out: Record<string, unknown> = {};
    for (const entry of entries) {
      const kv = splitOutsideDelimiters(entry, ":");
      if (kv.length !== 2) return { ok: false };
      const keyParsed = parseSimpleYamlFlowValue(kv[0]);
      const key =
        keyParsed.ok &&
        (typeof keyParsed.value === "string" || typeof keyParsed.value === "number")
          ? String(keyParsed.value)
          : kv[0].trim();
      if (!key || UNSAFE_SEGMENTS.has(key)) return { ok: false };
      const valParsed = parseSimpleYamlFlowValue(kv[1]);
      if (!valParsed.ok) return { ok: false };
      out[key] = valParsed.value;
    }
    return { ok: true, value: out };
  }
  return { ok: true, value: s };
}

/** Decode a patch `value` (raw JSON value or string-encoded scalar/array/object). */
export function parsePatchValue(
  raw: unknown,
): { ok: true; value: unknown } | { ok: false; code: YamlPatchErrorCode; message: string } {
  if (raw === undefined || raw === null) {
    return {
      ok: false,
      code: "E_PATCH_BLOCKED",
      message: "Deleting keys or setting null values is blocked.",
    };
  }
  if (typeof raw !== "string") {
    if (typeof raw === "number" && !Number.isFinite(raw)) {
      return { ok: false, code: "E_INVALID_ARGS", message: "Patch value must be a finite number." };
    }
    const unsafe = hasUnsafeKeyDeep(raw);
    if (unsafe) {
      return {
        ok: false,
        code: "E_PATCH_BLOCKED",
        message: `Unsafe object key '${unsafe}' is blocked.`,
      };
    }
    return { ok: true, value: raw };
  }

  const trimmed = raw.trim();
  if (trimmed === "null" || trimmed === "~") {
    return {
      ok: false,
      code: "E_PATCH_BLOCKED",
      message: "Deleting keys or setting null values is blocked.",
    };
  }
  if (trimmed === "true") return { ok: true, value: true };
  if (trimmed === "false") return { ok: true, value: false };
  if (STRICT_NUMBER_RE.test(trimmed)) {
    const n = Number(trimmed);
    if (Number.isFinite(n)) return { ok: true, value: n };
  }
  if (trimmed.startsWith('"') && trimmed.endsWith('"') && trimmed.length >= 2) {
    try {
      const parsed = JSON.parse(trimmed);
      if (typeof parsed === "string") return { ok: true, value: parsed };
    } catch {
      // Keep original string below.
    }
  }
  if (trimmed.startsWith("'") && trimmed.endsWith("'") && trimmed.length >= 2) {
    return { ok: true, value: trimmed.slice(1, -1).replace(/''/g, "'") };
  }
  if ((trimmed.startsWith("[") && trimmed.endsWith("]")) || (trimmed.startsWith("{") && trimmed.endsWith("}"))) {
    try {
      const parsed = JSON.parse(trimmed);
      const unsafe = hasUnsafeKeyDeep(parsed);
      if (unsafe) {
        return {
          ok: false,
          code: "E_PATCH_BLOCKED",
          message: `Unsafe object key '${unsafe}' is blocked.`,
        };
      }
      if (parsed === null) {
        return {
          ok: false,
          code: "E_PATCH_BLOCKED",
          message: "Deleting keys or setting null values is blocked.",
        };
      }
      return { ok: true, value: parsed };
    } catch {
      const flowParsed = parseSimpleYamlFlowValue(trimmed);
      if (flowParsed.ok) {
        const unsafe = hasUnsafeKeyDeep(flowParsed.value);
        if (unsafe) {
          return {
            ok: false,
            code: "E_PATCH_BLOCKED",
            message: `Unsafe object key '${unsafe}' is blocked.`,
          };
        }
        return { ok: true, value: flowParsed.value };
      }
    }
  }

  return { ok: true, value: trimmed };
}

/** Format a JS scalar/array/object as compact YAML 1.2 flow syntax. */
export function formatYamlValue(value: unknown): string {
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  if (typeof value === "string") {
    const safeBare =
      /^[A-Za-z0-9_./-]+$/.test(value) &&
      value !== "true" &&
      value !== "false" &&
      value !== "null" &&
      value !== "~" &&
      !value.startsWith("#") &&
      !value.startsWith("$") &&
      !STRICT_NUMBER_RE.test(value);
    return safeBare ? value : JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => formatYamlValue(item)).join(", ")}]`;
  }
  if (isPlainObject(value)) {
    const entries = Object.entries(value)
      .filter(([, v]) => v !== undefined)
      .map(([k, v]) => `${k}: ${formatYamlValue(v)}`);
    return `{${entries.join(", ")}}`;
  }
  return JSON.stringify(value);
}

interface LineInfo {
  start: number;
  end: number;
  raw: string;
  eolLen: number;
}

function splitLinesWithOffsets(text: string): LineInfo[] {
  const lines: LineInfo[] = [];
  let pos = 0;
  while (pos <= text.length) {
    const nl = text.indexOf("\n", pos);
    if (nl === -1) {
      lines.push({ start: pos, end: text.length, raw: text.slice(pos), eolLen: 0 });
      break;
    }
    const isCrlf = nl > pos && text[nl - 1] === "\r";
    const end = isCrlf ? nl - 1 : nl;
    lines.push({ start: pos, end, raw: text.slice(pos, end), eolLen: isCrlf ? 2 : 1 });
    pos = nl + 1;
    if (pos === text.length) {
      lines.push({ start: pos, end: pos, raw: "", eolLen: 0 });
      break;
    }
  }
  return lines;
}

/** Find trailing unquoted `# comment` index inside a line segment, or -1. */
function findCommentStart(s: string): number {
  let quote: '"' | "'" | null = null;
  let escaped = false;
  for (let i = 0; i < s.length; i += 1) {
    const ch = s[i];
    if (quote) {
      if (quote === '"' && ch === "\\" && !escaped) {
        escaped = true;
        continue;
      }
      if (quote === "'" && ch === "'" && s[i + 1] === "'") {
        i += 1;
        continue;
      }
      if (ch === quote && !escaped) {
        quote = null;
      }
      escaped = false;
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (ch === "#" && (i === 0 || /\s/.test(s[i - 1]))) {
      return i;
    }
  }
  return -1;
}

function unquoteYamlKey(rawKey: string): string {
  const t = rawKey.trim();
  if (t.startsWith('"') && t.endsWith('"') && t.length >= 2) {
    try {
      const v = JSON.parse(t);
      if (typeof v === "string") return v;
    } catch {
      return t.slice(1, -1);
    }
  }
  if (t.startsWith("'") && t.endsWith("'") && t.length >= 2) {
    return t.slice(1, -1).replace(/''/g, "'");
  }
  return t;
}

interface FlowEntry {
  key: string;
  valStart: number;
  valEnd: number;
}

interface FlowParseResult {
  closeBraceIndex: number;
  entries: FlowEntry[];
}

function parseFlowMapSpan(text: string, openBraceIndex: number): FlowParseResult | null {
  if (text[openBraceIndex] !== "{") return null;
  let quote: '"' | "'" | null = null;
  let escaped = false;
  let depthBrace = 0;
  let depthBracket = 0;
  let closeBraceIndex = -1;

  for (let i = openBraceIndex; i < text.length; i += 1) {
    const ch = text[i];
    if (quote) {
      if (quote === '"' && ch === "\\" && !escaped) {
        escaped = true;
        continue;
      }
      if (quote === "'" && ch === "'" && text[i + 1] === "'") {
        i += 1;
        continue;
      }
      if (ch === quote && !escaped) {
        quote = null;
      }
      escaped = false;
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (ch === "#" && (i === 0 || /\s/.test(text[i - 1]))) {
      const nl = text.indexOf("\n", i);
      if (nl === -1) break;
      i = nl;
    } else if (ch === "{") {
      depthBrace += 1;
    } else if (ch === "}") {
      depthBrace -= 1;
      if (depthBrace === 0) {
        closeBraceIndex = i;
        break;
      }
    } else if (ch === "[") {
      depthBracket += 1;
    } else if (ch === "]" && depthBracket > 0) {
      depthBracket -= 1;
    }
  }
  if (closeBraceIndex === -1) return null;

  const entries: FlowEntry[] = [];
  let entryStart = openBraceIndex + 1;
  quote = null;
  escaped = false;
  depthBrace = 0;
  depthBracket = 0;

  const pushEntry = (rawStart: number, rawEnd: number) => {
    const segment = text.slice(rawStart, rawEnd);
    const trimmed = segment.trim();
    if (!trimmed) return;
    let q: '"' | "'" | null = null;
    let esc = false;
    let db = 0;
    let dk = 0;
    let colonRel = -1;
    for (let j = 0; j < segment.length; j += 1) {
      const c = segment[j];
      if (q) {
        if (q === '"' && c === "\\" && !esc) {
          esc = true;
          continue;
        }
        if (q === "'" && c === "'" && segment[j + 1] === "'") {
          j += 1;
          continue;
        }
        if (c === q && !esc) q = null;
        esc = false;
        continue;
      }
      if (c === '"' || c === "'") q = c;
      else if (c === "{") db += 1;
      else if (c === "}" && db > 0) db -= 1;
      else if (c === "[") dk += 1;
      else if (c === "]" && dk > 0) dk -= 1;
      else if (db === 0 && dk === 0 && c === ":") {
        colonRel = j;
        break;
      }
    }
    if (colonRel === -1) return;
    const key = unquoteYamlKey(segment.slice(0, colonRel));
    let vs = rawStart + colonRel + 1;
    let ve = rawEnd;
    while (vs < ve && /\s/.test(text[vs])) vs += 1;
    while (ve > vs && /\s/.test(text[ve - 1])) ve -= 1;
    entries.push({ key, valStart: vs, valEnd: ve });
  };

  for (let i = openBraceIndex + 1; i < closeBraceIndex; i += 1) {
    const ch = text[i];
    if (quote) {
      if (quote === '"' && ch === "\\" && !escaped) {
        escaped = true;
        continue;
      }
      if (quote === "'" && ch === "'" && text[i + 1] === "'") {
        i += 1;
        continue;
      }
      if (ch === quote && !escaped) quote = null;
      escaped = false;
      continue;
    }
    if (ch === '"' || ch === "'") quote = ch;
    else if (ch === "{") depthBrace += 1;
    else if (ch === "}" && depthBrace > 0) depthBrace -= 1;
    else if (ch === "[") depthBracket += 1;
    else if (ch === "]" && depthBracket > 0) depthBracket -= 1;
    else if (depthBrace === 0 && depthBracket === 0 && ch === ",") {
      pushEntry(entryStart, i);
      entryStart = i + 1;
    }
  }
  pushEntry(entryStart, closeBraceIndex);
  return { closeBraceIndex, entries };
}

interface BlockEntry {
  key: string;
  keyLineIdx: number;
  colonAbs: number;
  inlineStart: number | null;
  inlineEnd: number | null;
  childStartLine: number;
  childEndLine: number;
}

interface BlockMapResult {
  indent: number;
  entries: BlockEntry[];
  endLineIdx: number;
}

function findBalancedEnd(text: string, openPos: number): number {
  const openCh = text[openPos];
  const closeCh = openCh === "{" ? "}" : "]";
  let quote: '"' | "'" | null = null;
  let escaped = false;
  let depth = 0;
  for (let i = openPos; i < text.length; i += 1) {
    const ch = text[i];
    if (quote) {
      if (quote === '"' && ch === "\\" && !escaped) {
        escaped = true;
        continue;
      }
      if (quote === "'" && ch === "'" && text[i + 1] === "'") {
        i += 1;
        continue;
      }
      if (ch === quote && !escaped) quote = null;
      escaped = false;
      continue;
    }
    if (ch === '"' || ch === "'") quote = ch;
    else if (ch === openCh) depth += 1;
    else if (ch === closeCh) {
      depth -= 1;
      if (depth === 0) return i + 1;
    }
  }
  return text.length;
}

function parseBlockMapSpan(
  text: string,
  lines: LineInfo[],
  startLineIdx: number,
  maxEndLineIdx: number,
  minIndent: number,
): BlockMapResult | null {
  let targetIndent = -1;
  let i = startLineIdx;
  while (i < maxEndLineIdx) {
    const raw = lines[i].raw;
    const trimmed = raw.trim();
    if (!trimmed || trimmed.startsWith("#")) {
      i += 1;
      continue;
    }
    const indent = raw.length - raw.trimStart().length;
    if (indent < minIndent) return null;
    if (trimmed.startsWith("-")) return null;
    targetIndent = indent;
    break;
  }
  if (targetIndent === -1) return null;

  const entries: BlockEntry[] = [];
  let lineIdx = i;
  let blockEndLine = i;

  while (lineIdx < maxEndLineIdx) {
    const raw = lines[lineIdx].raw;
    const trimmed = raw.trim();
    if (!trimmed || trimmed.startsWith("#")) {
      lineIdx += 1;
      continue;
    }
    const indent = raw.length - raw.trimStart().length;
    if (indent < targetIndent) {
      break;
    }
    if (indent > targetIndent) {
      lineIdx += 1;
      continue;
    }
    if (trimmed.startsWith("- ") || trimmed === "-") {
      lineIdx += 1;
      continue;
    }

    const commentIdx = findCommentStart(raw);
    const codePart = commentIdx === -1 ? raw : raw.slice(0, commentIdx);
    const kv = splitOutsideDelimiters(codePart.slice(indent), ":");
    if (kv.length !== 2) {
      lineIdx += 1;
      continue;
    }

    const key = unquoteYamlKey(kv[0]);
    const colonAbs = lines[lineIdx].start + indent + kv[0].length;
    const rhsRaw = kv[1];
    const rhsTrimmed = rhsRaw.trim();

    if (rhsTrimmed.length > 0) {
      let valStart = colonAbs + 1;
      while (valStart < lines[lineIdx].start + codePart.length && /\s/.test(text[valStart])) {
        valStart += 1;
      }
      let valEnd: number;
      if (text[valStart] === "{" || text[valStart] === "[") {
        valEnd = findBalancedEnd(text, valStart);
      } else {
        valEnd = lines[lineIdx].start + codePart.trimEnd().length;
      }
      let nextLineIdx = lineIdx + 1;
      while (nextLineIdx < maxEndLineIdx && lines[nextLineIdx].start < valEnd) {
        nextLineIdx += 1;
      }
      entries.push({
        key,
        keyLineIdx: lineIdx,
        colonAbs,
        inlineStart: valStart,
        inlineEnd: valEnd,
        childStartLine: nextLineIdx,
        childEndLine: nextLineIdx,
      });
      blockEndLine = nextLineIdx;
      lineIdx = nextLineIdx;
      continue;
    }

    // Block child lines (indented deeper than targetIndent)
    let childEnd = lineIdx + 1;
    while (childEnd < maxEndLineIdx) {
      const cr = lines[childEnd].raw;
      const ct = cr.trim();
      if (!ct || ct.startsWith("#")) {
        childEnd += 1;
        continue;
      }
      const ci = cr.length - cr.trimStart().length;
      if (ci <= targetIndent) {
        break;
      }
      childEnd += 1;
    }
    // Trim trailing blank lines from childEnd if outer siblings stop
    let trimmedChildEnd = childEnd;
    while (trimmedChildEnd > lineIdx + 1 && lines[trimmedChildEnd - 1].raw.trim() === "") {
      trimmedChildEnd -= 1;
    }
    entries.push({
      key,
      keyLineIdx: lineIdx,
      colonAbs,
      inlineStart: null,
      inlineEnd: null,
      childStartLine: lineIdx + 1,
      childEndLine: trimmedChildEnd,
    });
    blockEndLine = Math.max(blockEndLine, trimmedChildEnd);
    lineIdx = childEnd;
  }

  return { indent: targetIndent, entries, endLineIdx: blockEndLine };
}

interface SeqItemSpan {
  inlineStart: number | null;
  inlineEnd: number | null;
  childStartLine: number;
  childEndLine: number;
  indent: number;
}

function parseFlowSeqSpan(text: string, openBracketIndex: number): SeqItemSpan[] | null {
  if (text[openBracketIndex] !== "[") return null;
  let quote: '"' | "'" | null = null;
  let escaped = false;
  let depthBrace = 0;
  let depthBracket = 0;
  let closeIndex = -1;
  for (let i = openBracketIndex; i < text.length; i += 1) {
    const ch = text[i];
    if (quote) {
      if (quote === '"' && ch === "\\" && !escaped) {
        escaped = true;
        continue;
      }
      if (quote === "'" && ch === "'" && text[i + 1] === "'") {
        i += 1;
        continue;
      }
      if (ch === quote && !escaped) quote = null;
      escaped = false;
      continue;
    }
    if (ch === '"' || ch === "'") quote = ch;
    else if (ch === "{") depthBrace += 1;
    else if (ch === "}" && depthBrace > 0) depthBrace -= 1;
    else if (ch === "[") depthBracket += 1;
    else if (ch === "]") {
      depthBracket -= 1;
      if (depthBracket === 0) {
        closeIndex = i;
        break;
      }
    }
  }
  if (closeIndex === -1) return null;

  const items: SeqItemSpan[] = [];
  let itemStart = openBracketIndex + 1;
  quote = null;
  escaped = false;
  depthBrace = 0;
  depthBracket = 0;

  const pushItem = (rawStart: number, rawEnd: number) => {
    let s = rawStart;
    let e = rawEnd;
    while (s < e && /\s/.test(text[s])) s += 1;
    while (e > s && /\s/.test(text[e - 1])) e -= 1;
    if (s >= e) return;
    items.push({ inlineStart: s, inlineEnd: e, childStartLine: 0, childEndLine: 0, indent: 0 });
  };

  for (let i = openBracketIndex + 1; i < closeIndex; i += 1) {
    const ch = text[i];
    if (quote) {
      if (quote === '"' && ch === "\\" && !escaped) {
        escaped = true;
        continue;
      }
      if (quote === "'" && ch === "'" && text[i + 1] === "'") {
        i += 1;
        continue;
      }
      if (ch === quote && !escaped) quote = null;
      escaped = false;
      continue;
    }
    if (ch === '"' || ch === "'") quote = ch;
    else if (ch === "{") depthBrace += 1;
    else if (ch === "}" && depthBrace > 0) depthBrace -= 1;
    else if (ch === "[") depthBracket += 1;
    else if (ch === "]" && depthBracket > 0) depthBracket -= 1;
    else if (depthBrace === 0 && depthBracket === 0 && ch === ",") {
      pushItem(itemStart, i);
      itemStart = i + 1;
    }
  }
  pushItem(itemStart, closeIndex);
  return items;
}

function parseBlockSeqSpan(
  text: string,
  lines: LineInfo[],
  startLineIdx: number,
  maxEndLineIdx: number,
  minIndent: number,
): SeqItemSpan[] | null {
  let seqIndent = -1;
  let i = startLineIdx;
  while (i < maxEndLineIdx) {
    const raw = lines[i].raw;
    const trimmed = raw.trim();
    if (!trimmed || trimmed.startsWith("#")) {
      i += 1;
      continue;
    }
    const indent = raw.length - raw.trimStart().length;
    if (indent < minIndent || !(trimmed.startsWith("- ") || trimmed === "-")) return null;
    seqIndent = indent;
    break;
  }
  if (seqIndent === -1) return null;

  const items: SeqItemSpan[] = [];
  let lineIdx = i;
  while (lineIdx < maxEndLineIdx) {
    const raw = lines[lineIdx].raw;
    const trimmed = raw.trim();
    if (!trimmed || trimmed.startsWith("#")) {
      lineIdx += 1;
      continue;
    }
    const indent = raw.length - raw.trimStart().length;
    if (indent < seqIndent) break;
    if (indent > seqIndent || !(trimmed.startsWith("- ") || trimmed === "-")) {
      lineIdx += 1;
      continue;
    }
    const commentIdx = findCommentStart(raw);
    const codePart = commentIdx === -1 ? raw : raw.slice(0, commentIdx);
    const dashAbs = lines[lineIdx].start + indent;
    const rhsTrimmed = codePart.slice(indent + 1).trim();
    if (rhsTrimmed.length > 0) {
      let valStart = dashAbs + 1;
      while (valStart < lines[lineIdx].start + codePart.length && /\s/.test(text[valStart])) {
        valStart += 1;
      }
      const valEnd =
        text[valStart] === "{" || text[valStart] === "["
          ? findBalancedEnd(text, valStart)
          : lines[lineIdx].start + codePart.trimEnd().length;
      let nextLineIdx = lineIdx + 1;
      while (nextLineIdx < maxEndLineIdx && lines[nextLineIdx].start < valEnd) {
        nextLineIdx += 1;
      }
      items.push({
        inlineStart: valStart,
        inlineEnd: valEnd,
        childStartLine: lineIdx,
        childEndLine: nextLineIdx,
        indent: seqIndent,
      });
      lineIdx = nextLineIdx;
      continue;
    }
    let childEnd = lineIdx + 1;
    while (childEnd < maxEndLineIdx) {
      const cr = lines[childEnd].raw;
      const ct = cr.trim();
      if (!ct || ct.startsWith("#")) {
        childEnd += 1;
        continue;
      }
      if (cr.length - cr.trimStart().length <= seqIndent) break;
      childEnd += 1;
    }
    items.push({
      inlineStart: null,
      inlineEnd: null,
      childStartLine: lineIdx + 1,
      childEndLine: childEnd,
      indent: seqIndent,
    });
    lineIdx = childEnd;
  }
  return items;
}

type NodeLookup =
  | {
      found: true;
      kind: "inline";
      start: number;
      end: number;
      flowMap?: FlowParseResult | null;
      blockMap?: BlockMapResult | null;
    }
  | {
      found: true;
      kind: "block";
      colonAbs: number;
      indent: number;
      blockMap: BlockMapResult | null;
      startLine: number;
      endLine: number;
    }
  | {
      found: false;
      reason: "missing_key" | "not_mapping";
      missingSegment: string;
      atDepth: number;
      parentKind?: "flow" | "block";
      flowParent?: FlowParseResult;
      blockParent?: BlockMapResult;
    };

function resolvePathNode(text: string, segments: string[]): NodeLookup {
  const lines = splitLinesWithOffsets(text);
  const rootMap = parseBlockMapSpan(text, lines, 0, lines.length, 0);
  if (!rootMap) {
    return { found: false, reason: "not_mapping", missingSegment: segments[0] ?? "", atDepth: 0 };
  }

  let currentBlock: BlockMapResult | null = rootMap;
  let currentFlow: FlowParseResult | null = null;
  let currentSeq: SeqItemSpan[] | null = null;
  let currentScalarBlock: { colonAbs: number; startLine: number; endLine: number } | null = null;

  for (let depth = 0; depth < segments.length; depth += 1) {
    const seg = segments[depth];
    const isLast = depth === segments.length - 1;

    if (currentSeq) {
      if (!ARRAY_INDEX_RE.test(seg)) {
        return { found: false, reason: "not_mapping", missingSegment: seg, atDepth: depth };
      }
      const idx = Number(seg);
      if (idx < 0 || idx >= currentSeq.length) {
        return { found: false, reason: "not_mapping", missingSegment: seg, atDepth: depth };
      }
      const item: SeqItemSpan = currentSeq[idx];
      if (item.inlineStart !== null && item.inlineEnd !== null) {
        const subFlow = text[item.inlineStart] === "{" ? parseFlowMapSpan(text, item.inlineStart) : null;
        if (isLast) {
          return { found: true, kind: "inline", start: item.inlineStart, end: item.inlineEnd, flowMap: subFlow };
        }
        if (subFlow) {
          currentFlow = subFlow;
          currentBlock = null;
          currentSeq = null;
          continue;
        }
        const subSeq: SeqItemSpan[] | null =
          text[item.inlineStart] === "[" ? parseFlowSeqSpan(text, item.inlineStart) : null;
        if (subSeq) {
          currentSeq = subSeq;
          currentBlock = null;
          currentFlow = null;
          continue;
        }
        return { found: false, reason: "not_mapping", missingSegment: segments[depth + 1], atDepth: depth + 1 };
      }
      const subBlock = parseBlockMapSpan(text, lines, item.childStartLine, item.childEndLine, item.indent + 1);
      if (!subBlock) {
        return { found: false, reason: "not_mapping", missingSegment: seg, atDepth: depth };
      }
      if (isLast) {
        const itemStartAbs = lines[item.childStartLine].start;
        return {
          found: true,
          kind: "block",
          colonAbs: itemStartAbs,
          indent: item.indent,
          blockMap: subBlock,
          startLine: item.childStartLine,
          endLine: item.childEndLine,
        };
      }
      currentBlock = subBlock;
      currentFlow = null;
      currentSeq = null;
      continue;
    }

    if (currentFlow) {
      const hit = currentFlow.entries.find((e) => e.key === seg);
      if (!hit) {
        return {
          found: false,
          reason: "missing_key",
          missingSegment: seg,
          atDepth: depth,
          parentKind: "flow",
          flowParent: currentFlow,
        };
      }
      if (isLast) {
        const subFlow = text[hit.valStart] === "{" ? parseFlowMapSpan(text, hit.valStart) : null;
        return { found: true, kind: "inline", start: hit.valStart, end: hit.valEnd, flowMap: subFlow };
      }
      if (text[hit.valStart] === "{") {
        const nextFlow = parseFlowMapSpan(text, hit.valStart);
        if (!nextFlow) {
          return { found: false, reason: "not_mapping", missingSegment: segments[depth + 1], atDepth: depth + 1 };
        }
        currentFlow = nextFlow;
        currentBlock = null;
        currentSeq = null;
        currentScalarBlock = null;
        continue;
      }
      if (text[hit.valStart] === "[") {
        const nextSeq = parseFlowSeqSpan(text, hit.valStart);
        if (nextSeq) {
          currentSeq = nextSeq;
          currentFlow = null;
          currentBlock = null;
          currentScalarBlock = null;
          continue;
        }
      }
      return { found: false, reason: "not_mapping", missingSegment: segments[depth + 1], atDepth: depth + 1 };
    }

    if (currentBlock) {
      const hit = currentBlock.entries.find((e) => e.key === seg);
      if (!hit) {
        return {
          found: false,
          reason: "missing_key",
          missingSegment: seg,
          atDepth: depth,
          parentKind: "block",
          blockParent: currentBlock,
        };
      }
      if (hit.inlineStart !== null && hit.inlineEnd !== null) {
        const subFlow = text[hit.inlineStart] === "{" ? parseFlowMapSpan(text, hit.inlineStart) : null;
        if (isLast) {
          return { found: true, kind: "inline", start: hit.inlineStart, end: hit.inlineEnd, flowMap: subFlow };
        }
        if (subFlow) {
          currentFlow = subFlow;
          currentBlock = null;
          currentSeq = null;
          currentScalarBlock = null;
          continue;
        }
        const subSeq = text[hit.inlineStart] === "[" ? parseFlowSeqSpan(text, hit.inlineStart) : null;
        if (subSeq) {
          currentSeq = subSeq;
          currentBlock = null;
          currentFlow = null;
          currentScalarBlock = null;
          continue;
        }
        return { found: false, reason: "not_mapping", missingSegment: segments[depth + 1], atDepth: depth + 1 };
      }
      // Block child (either block mapping or block sequence)
      const subBlock = parseBlockMapSpan(
        text,
        lines,
        hit.childStartLine,
        hit.childEndLine,
        currentBlock.indent + 1,
      );
      if (isLast) {
        return {
          found: true,
          kind: "block",
          colonAbs: hit.colonAbs,
          indent: currentBlock.indent,
          blockMap: subBlock,
          startLine: hit.childStartLine,
          endLine: hit.childEndLine,
        };
      }
      if (subBlock) {
        currentBlock = subBlock;
        currentFlow = null;
        currentSeq = null;
        currentScalarBlock = null;
        continue;
      }
      const subSeq = parseBlockSeqSpan(
        text,
        lines,
        hit.childStartLine,
        hit.childEndLine,
        currentBlock.indent + 1,
      );
      if (subSeq) {
        currentSeq = subSeq;
        currentBlock = null;
        currentFlow = null;
        currentScalarBlock = null;
        continue;
      }
      // Empty mapping under `key:` (no child keys yet)
      return {
        found: false,
        reason: "missing_key",
        missingSegment: segments[depth + 1],
        atDepth: depth + 1,
        parentKind: "block",
        blockParent: {
          indent: currentBlock.indent + 2,
          entries: [],
          endLineIdx: hit.keyLineIdx + 1,
        },
      };
    }

    if (currentScalarBlock) {
      return { found: false, reason: "not_mapping", missingSegment: seg, atDepth: depth };
    }
  }

  return { found: false, reason: "not_mapping", missingSegment: segments[segments.length - 1] ?? "", atDepth: segments.length };
}

function getBlockKeysAtPath(text: string, prefixSegments: string[]): Set<string> | null {
  if (prefixSegments.length === 0) {
    const lines = splitLinesWithOffsets(text);
    const root = parseBlockMapSpan(text, lines, 0, lines.length, 0);
    return root ? new Set(root.entries.map((e) => e.key)) : null;
  }
  const node = resolvePathNode(text, prefixSegments);
  if (!node.found) return null;
  if (node.kind === "inline" && node.flowMap) {
    return new Set(node.flowMap.entries.map((e) => e.key));
  }
  if (node.kind === "block" && node.blockMap) {
    return new Set(node.blockMap.entries.map((e) => e.key));
  }
  return null;
}

function spliceKeyInsertIntoBlock(
  text: string,
  blockParent: BlockMapResult,
  key: string,
  formattedValue: string,
): string {
  const eol = text.includes("\r\n") ? "\r\n" : "\n";
  const lines = splitLinesWithOffsets(text);
  const indentStr = " ".repeat(blockParent.indent);
  const insertLineIdx = blockParent.endLineIdx;
  if (insertLineIdx <= lines.length && insertLineIdx > 0) {
    const prevLineEnd = lines[insertLineIdx - 1].end;
    return `${text.slice(0, prevLineEnd)}${eol}${indentStr}${key}: ${formattedValue}${text.slice(prevLineEnd)}`;
  }
  const suffix = text.endsWith("\n") ? "" : eol;
  return `${text}${suffix}${indentStr}${key}: ${formattedValue}${eol}`;
}

function spliceKeyInsertIntoFlow(
  text: string,
  flowParent: FlowParseResult,
  key: string,
  formattedValue: string,
): string {
  const hasEntries = flowParent.entries.length > 0;
  let insertAt = flowParent.closeBraceIndex;
  while (insertAt > 0 && text[insertAt - 1] === " ") {
    insertAt -= 1;
  }
  const prefix = hasEntries ? ", " : "";
  return `${text.slice(0, insertAt)}${prefix}${key}: ${formattedValue}${text.slice(insertAt)}`;
}

function validateAndNormalizePatchSegments(
  fileKind: "scene" | "model",
  file: string,
  rawPath: string,
  parsedValue: unknown,
  currentYaml: string,
):
  | { ok: true; segments: string[]; value: unknown }
  | { ok: false; code: YamlPatchErrorCode; file: string; path: string; message: string } {
  const trimmedPath = rawPath.trim();
  if (!trimmedPath) {
    return {
      ok: false,
      code: "E_INVALID_PATH",
      file,
      path: rawPath,
      message: "Patch path must be a non-empty dot-separated path.",
    };
  }
  const segments = trimmedPath.split(".");
  for (const seg of segments) {
    if (!seg || /[\s\[\]*]/.test(seg)) {
      return {
        ok: false,
        code: "E_INVALID_PATH",
        file,
        path: trimmedPath,
        message: `Invalid patch path segment '${seg}' in '${trimmedPath}'.`,
      };
    }
    if (UNSAFE_SEGMENTS.has(seg)) {
      return {
        ok: false,
        code: "E_PATCH_BLOCKED",
        file,
        path: trimmedPath,
        message: `Unsafe path segment '${seg}' is blocked.`,
      };
    }
  }

  if (fileKind === "model") {
    const top = segments[0];
    if (top !== "parts" && top !== "params") {
      return {
        ok: false,
        code: "E_PATCH_BLOCKED",
        file,
        path: trimmedPath,
        message: `Cannot modify '${top}' in model YAML via patch_yaml; only visual fields under 'parts.*' and scalar 'params.*' are allowed.`,
      };
    }

    if (top === "params") {
      if (segments.length === 1) {
        return {
          ok: false,
          code: "E_PATCH_BLOCKED",
          file,
          path: trimmedPath,
          message: "Replacing the entire 'params' mapping is blocked.",
        };
      }
      const paramName = segments[1];
      const paramKeys = getBlockKeysAtPath(currentYaml, ["params"]);
      if (!paramKeys || !paramKeys.has(paramName)) {
        return {
          ok: false,
          code: "E_PATCH_TARGET_NOT_FOUND",
          file,
          path: trimmedPath,
          message: `Parameter '${paramName}' does not exist in '${file}'.`,
        };
      }
      if (segments.length > 3 || (segments.length === 3 && segments[2] !== "default")) {
        return {
          ok: false,
          code: "E_PATCH_BLOCKED",
          file,
          path: trimmedPath,
          message: `Only scalar param default values may be patched under 'params.${paramName}'.`,
        };
      }
      if (isPlainObject(parsedValue)) {
        return {
          ok: false,
          code: "E_PATCH_BLOCKED",
          file,
          path: trimmedPath,
          message: "Replacing a parameter definition object is blocked; pass a scalar value.",
        };
      }
      const existingNode = resolvePathNode(currentYaml, ["params", paramName]);
      if (
        segments.length === 2 &&
        existingNode.found &&
        ((existingNode.kind === "inline" && existingNode.flowMap) ||
          (existingNode.kind === "block" && existingNode.blockMap))
      ) {
        return { ok: true, segments: ["params", paramName, "default"], value: parsedValue };
      }
      return { ok: true, segments, value: parsedValue };
    }

    // top === "parts"
    if (segments.length === 1) {
      return {
        ok: false,
        code: "E_PATCH_BLOCKED",
        file,
        path: trimmedPath,
        message: "Replacing the entire 'parts' mapping is blocked.",
      };
    }
    if (segments.length === 2) {
      return {
        ok: false,
        code: "E_PATCH_BLOCKED",
        file,
        path: trimmedPath,
        message: `Replacing whole part '${segments[1]}' is blocked.`,
      };
    }
    const partName = segments[1];
    const partKeys = getBlockKeysAtPath(currentYaml, ["parts"]);
    if (!partKeys || !partKeys.has(partName)) {
      return {
        ok: false,
        code: "E_PATCH_TARGET_NOT_FOUND",
        file,
        path: trimmedPath,
        message: `Part '${partName}' does not exist in '${file}'.`,
      };
    }
    for (const seg of segments.slice(2)) {
      if (BLOCKED_GEOMETRY_KEYS.has(seg)) {
        return {
          ok: false,
          code: "E_PATCH_BLOCKED",
          file,
          path: trimmedPath,
          message: `Modifying geometry/structural field '${seg}' is blocked in patch_yaml.`,
        };
      }
    }
    const blockedInsideVal = findBlockedGeometryKeyDeep(parsedValue);
    if (blockedInsideVal) {
      return {
        ok: false,
        code: "E_PATCH_BLOCKED",
        file,
        path: trimmedPath,
        message: `Value contains blocked geometry key '${blockedInsideVal}'.`,
      };
    }
    const subKey = segments[2];
    if (subKey !== "material" && !ALLOWED_VISUAL_LEAF_KEYS.has(subKey)) {
      return {
        ok: false,
        code: "E_PATCH_BLOCKED",
        file,
        path: trimmedPath,
        message: `Field '${trimmedPath}' is not a visual/material property in '${file}'.`,
      };
    }
    if (subKey === "material") {
      if (segments.length === 3) {
        if (typeof parsedValue !== "string" && !isPlainObject(parsedValue)) {
          return {
            ok: false,
            code: "E_PATCH_BLOCKED",
            file,
            path: trimmedPath,
            message: "material must be a preset name or material mapping.",
          };
        }
        if (isPlainObject(parsedValue)) {
          for (const k of Object.keys(parsedValue)) {
            if (!ALLOWED_MATERIAL_OBJECT_KEYS.has(k)) {
              return {
                ok: false,
                code: "E_PATCH_BLOCKED",
                file,
                path: trimmedPath,
                message: `Disallowed key '${k}' inside material patch.`,
              };
            }
          }
        }
      } else {
        for (const seg of segments.slice(3)) {
          if (!ALLOWED_MATERIAL_OBJECT_KEYS.has(seg)) {
            return {
              ok: false,
              code: "E_PATCH_BLOCKED",
              file,
              path: trimmedPath,
              message: `Disallowed material property '${seg}' in '${trimmedPath}'.`,
            };
          }
        }
      }
    } else if (segments.length > 3 && subKey !== "emission") {
      return {
        ok: false,
        code: "E_PATCH_BLOCKED",
        file,
        path: trimmedPath,
        message: `Unexpected nested path under '${subKey}'.`,
      };
    }

    return { ok: true, segments, value: parsedValue };
  }

  // fileKind === "scene"
  const top = segments[0];
  if (!ALLOWED_SCENE_TOP_KEYS.has(top)) {
    return {
      ok: false,
      code: "E_PATCH_BLOCKED",
      file,
      path: trimmedPath,
      message: `Top-level key '${top}' cannot be modified via patch_yaml.`,
    };
  }
  const blockedInsideVal = findBlockedGeometryKeyDeep(parsedValue);
  if (blockedInsideVal && top !== "story" && top !== "controls" && top !== "states" && top !== "actions") {
    return {
      ok: false,
      code: "E_PATCH_BLOCKED",
      file,
      path: trimmedPath,
      message: `Value contains blocked structural key '${blockedInsideVal}'.`,
    };
  }

  if (top === "objects") {
    if (segments.length === 1) {
      return {
        ok: false,
        code: "E_PATCH_BLOCKED",
        file,
        path: trimmedPath,
        message: "Replacing the entire 'objects' mapping is blocked.",
      };
    }
    if (segments.length === 2) {
      return {
        ok: false,
        code: "E_PATCH_BLOCKED",
        file,
        path: trimmedPath,
        message: `Replacing whole object '${segments[1]}' is blocked.`,
      };
    }
    const objName = segments[1];
    const objKeys = getBlockKeysAtPath(currentYaml, ["objects"]);
    if (!objKeys || !objKeys.has(objName)) {
      return {
        ok: false,
        code: "E_PATCH_TARGET_NOT_FOUND",
        file,
        path: trimmedPath,
        message: `Object '${objName}' does not exist in '${file}'.`,
      };
    }
    const member = segments[2];
    if (member === "use" || member === "model") {
      return {
        ok: false,
        code: "E_PATCH_BLOCKED",
        file,
        path: trimmedPath,
        message: `Changing 'objects.${objName}.${member}' is blocked in patch_yaml.`,
      };
    }
    if (member === "parts") {
      if (segments.length === 3) {
        return {
          ok: false,
          code: "E_PATCH_BLOCKED",
          file,
          path: trimmedPath,
          message: `Replacing 'objects.${objName}.parts' is blocked in patch_yaml.`,
        };
      }
      if (segments.length === 4) {
        return {
          ok: false,
          code: "E_PATCH_BLOCKED",
          file,
          path: trimmedPath,
          message: `Replacing inline part 'objects.${objName}.parts.${segments[3]}' is blocked.`,
        };
      }
      const partName = segments[3];
      const partKeys = getBlockKeysAtPath(currentYaml, ["objects", objName, "parts"]);
      if (!partKeys || !partKeys.has(partName)) {
        return {
          ok: false,
          code: "E_PATCH_TARGET_NOT_FOUND",
          file,
          path: trimmedPath,
          message: `Inline part '${partName}' does not exist under 'objects.${objName}'.`,
        };
      }
      for (const seg of segments.slice(4)) {
        if (BLOCKED_GEOMETRY_KEYS.has(seg)) {
          return {
            ok: false,
            code: "E_PATCH_BLOCKED",
            file,
            path: trimmedPath,
            message: `Modifying geometry/structural field '${seg}' on inline part is blocked.`,
          };
        }
      }
      const leaf = segments[4];
      if (leaf !== "material" && !ALLOWED_VISUAL_LEAF_KEYS.has(leaf)) {
        return {
          ok: false,
          code: "E_PATCH_BLOCKED",
          file,
          path: trimmedPath,
          message: `Inline part field '${leaf}' is blocked; only visual/material properties may be patched.`,
        };
      }
      return { ok: true, segments, value: parsedValue };
    }
    if (member === "params") {
      const isScalar =
        typeof parsedValue === "string" ||
        typeof parsedValue === "number" ||
        typeof parsedValue === "boolean";
      if (segments.length !== 4 || !isScalar) {
        return {
          ok: false,
          code: "E_PATCH_BLOCKED",
          file,
          path: trimmedPath,
          message: `Specify a leaf param under 'objects.${objName}.params.<key>' with a scalar value.`,
        };
      }
      return { ok: true, segments, value: parsedValue };
    }
    if (member === "controls" || member === "states") {
      if (segments.length < 4) {
        return {
          ok: false,
          code: "E_PATCH_BLOCKED",
          file,
          path: trimmedPath,
          message: `Specify a named entry under 'objects.${objName}.${member}.<name>'.`,
        };
      }
      return { ok: true, segments, value: parsedValue };
    }
    return {
      ok: false,
      code: "E_PATCH_BLOCKED",
      file,
      path: trimmedPath,
      message: `Field 'objects.${objName}.${member}' cannot be modified via patch_yaml.`,
    };
  }

  if (top === "cameras" && segments.length >= 2) {
    const camKeys = getBlockKeysAtPath(currentYaml, ["cameras"]);
    if (!camKeys || !camKeys.has(segments[1])) {
      return {
        ok: false,
        code: "E_PATCH_TARGET_NOT_FOUND",
        file,
        path: trimmedPath,
        message: `Camera '${segments[1]}' does not exist under 'cameras'.`,
      };
    }
  }

  return { ok: true, segments, value: parsedValue };
}

/** Apply an ordered list of dot-path patches to a single YAML document verbatim. */
export function applyYamlPatchesToDocument(
  fileKind: "scene" | "model",
  file: string,
  initialYaml: string,
  ops: Array<{ path: string; value: unknown }>,
): YamlPatchResult {
  let currentYaml = initialYaml;
  const diffs: YamlPatchDiff[] = [];

  for (const op of ops) {
    const parsedVal = parsePatchValue(op.value);
    if (!parsedVal.ok) {
      return {
        ok: false,
        code: parsedVal.code,
        file,
        path: op.path,
        message: parsedVal.message,
      };
    }

    const checked = validateAndNormalizePatchSegments(
      fileKind,
      file,
      op.path,
      parsedVal.value,
      currentYaml,
    );
    if (!checked.ok) {
      return checked;
    }

    const { segments, value } = checked;
    const formatted = formatYamlValue(value);
    const lookup = resolvePathNode(currentYaml, segments);

    if (lookup.found) {
      if (lookup.kind === "inline") {
        const oldVal = currentYaml.slice(lookup.start, lookup.end).trim();
        currentYaml =
          currentYaml.slice(0, lookup.start) + formatted + currentYaml.slice(lookup.end);
        diffs.push({
          file,
          path: segments.join("."),
          oldValue: oldVal,
          newValue: formatted,
        });
        continue;
      }

      // Existing block node (`key:\n  ...`) replaced with clean block list or inline value
      const lines = splitLinesWithOffsets(currentYaml);
      const replaceEnd =
        lookup.endLine > lookup.startLine
          ? lines[lookup.endLine - 1].end
          : lookup.colonAbs + 1;
      const oldRaw = currentYaml.slice(lookup.colonAbs + 1, replaceEnd).trim() || "<block>";
      const eol = currentYaml.includes("\r\n") ? "\r\n" : "\n";
      const childIndent = " ".repeat(lookup.indent + 2);
      const replacement =
        Array.isArray(value) && value.length > 0
          ? `${eol}${value.map((item) => `${childIndent}- ${formatYamlValue(item)}`).join(eol)}`
          : ` ${formatted}`;
      currentYaml =
        currentYaml.slice(0, lookup.colonAbs + 1) + replacement + currentYaml.slice(replaceEnd);
      diffs.push({
        file,
        path: segments.join("."),
        oldValue: oldRaw.length > 80 ? `${oldRaw.slice(0, 77)}…` : oldRaw,
        newValue: formatted,
      });
      continue;
    }

    if (lookup.reason === "not_mapping") {
      return {
        ok: false,
        code: "E_PATCH_TARGET_NOT_FOUND",
        file,
        path: op.path,
        message: `Cannot patch '${op.path}' in '${file}': parent '${lookup.missingSegment}' is not a mapping.`,
      };
    }

    // Missing leaf key inside an existing parent map
    if (lookup.atDepth !== segments.length - 1) {
      return {
        ok: false,
        code: "E_PATCH_TARGET_NOT_FOUND",
        file,
        path: op.path,
        message: `Parent path for '${op.path}' does not exist in '${file}' (missing '${lookup.missingSegment}').`,
      };
    }

    const newKey = segments[segments.length - 1];
    if (lookup.parentKind === "flow" && lookup.flowParent) {
      currentYaml = spliceKeyInsertIntoFlow(currentYaml, lookup.flowParent, newKey, formatted);
    } else if (lookup.parentKind === "block" && lookup.blockParent) {
      currentYaml = spliceKeyInsertIntoBlock(currentYaml, lookup.blockParent, newKey, formatted);
    } else {
      return {
        ok: false,
        code: "E_PATCH_TARGET_NOT_FOUND",
        file,
        path: op.path,
        message: `Cannot insert '${op.path}' into '${file}'.`,
      };
    }

    diffs.push({
      file,
      path: segments.join("."),
      oldValue: "<unset>",
      newValue: formatted,
    });
  }

  return { ok: true, yaml: currentYaml, diffs };
}
