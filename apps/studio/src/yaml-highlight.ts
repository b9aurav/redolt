const MAX_HIGHLIGHT_BYTES = 65536;
const MAX_HIGHLIGHT_LINES = 2500;

export function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

function span(cls: string, text: string): string {
  return `<span class="${cls}">${escapeHtml(text)}</span>`;
}

const NUMBER_RE = /^-?(?:0x[0-9a-fA-F]+|(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)(?:ms|s|m|h)?$/;
const BOOL_RE = /^(?:true|false)$/i;
const NULL_RE = /^(?:null|~)$/;
const ANCHOR_RE = /^[&*][A-Za-z0-9_-]+$/;
const VAR_RE = /^\$[A-Za-z_][A-Za-z0-9_]*$/;

function classifyScalar(token: string): string {
  if (ANCHOR_RE.test(token)) return "tok-anchor";
  if (VAR_RE.test(token)) return "tok-var";
  if (BOOL_RE.test(token)) return "tok-bool";
  if (NULL_RE.test(token)) return "tok-null";
  if (NUMBER_RE.test(token)) return "tok-number";
  return "";
}

function isKeyBoundaryPrevChar(ch: string | undefined): boolean {
  return ch === undefined || ch === " " || ch === "\t" || ch === "{" || ch === "[" || ch === ",";
}

/** Tokenize a single YAML line (without trailing LF) into XSS-safe HTML spans. */
export function highlightYamlLine(line: string): string {
  const len = line.length;
  if (len === 0) return "";

  let i = 0;
  let out = "";

  // Preserve leading indentation
  while (i < len && (line[i] === " " || line[i] === "\t")) {
    out += line[i];
    i += 1;
  }

  let expectKeyOrItem = true;

  while (i < len) {
    const ch = line[i];

    // Whitespace
    if (ch === " " || ch === "\t") {
      let j = i + 1;
      while (j < len && (line[j] === " " || line[j] === "\t")) j += 1;
      out += line.slice(i, j);
      i = j;
      continue;
    }

    // Comments (# at line start or preceded by whitespace outside quotes)
    if (ch === "#" && (i === 0 || line[i - 1] === " " || line[i - 1] === "\t")) {
      out += span("tok-comment", line.slice(i));
      break;
    }

    // Sequence dash "- " or lone "-"
    if (
      ch === "-" &&
      expectKeyOrItem &&
      (i + 1 === len || line[i + 1] === " " || line[i + 1] === "\t")
    ) {
      out += span("tok-punct", "-");
      i += 1;
      expectKeyOrItem = true;
      continue;
    }

    // Flow punctuation & block scalar indicators
    if (ch === "{" || ch === "}" || ch === "[" || ch === "]" || ch === ",") {
      out += span("tok-punct", ch);
      expectKeyOrItem = ch === "{" || ch === ",";
      i += 1;
      continue;
    }

    if ((ch === "|" || ch === ">") && (i + 1 === len || line[i + 1] === " " || line[i + 1] === "\t")) {
      out += span("tok-punct", ch);
      i += 1;
      expectKeyOrItem = false;
      continue;
    }

    if (ch === ":" && (i + 1 === len || line[i + 1] === " " || line[i + 1] === "\t")) {
      out += span("tok-punct", ":");
      i += 1;
      expectKeyOrItem = false;
      continue;
    }

    // Quoted strings (double or single)
    if (ch === '"' || ch === "'") {
      const quote = ch;
      let j = i + 1;
      while (j < len) {
        if (quote === '"' && line[j] === "\\") {
          j += 2;
          continue;
        }
        if (quote === "'" && line[j] === "'" && line[j + 1] === "'") {
          j += 2;
          continue;
        }
        if (line[j] === quote) {
          j += 1;
          break;
        }
        j += 1;
      }
      const rawStr = line.slice(i, j);
      // Check if quoted string is actually a mapping key
      let k = j;
      while (k < len && (line[k] === " " || line[k] === "\t")) k += 1;
      const isQuotedKey =
        expectKeyOrItem &&
        k < len &&
        line[k] === ":" &&
        (k + 1 === len || line[k + 1] === " " || line[k + 1] === "\t");
      out += span(isQuotedKey ? "tok-key" : "tok-string", rawStr);
      i = j;
      expectKeyOrItem = false;
      continue;
    }

    // Mapping key detection: identifier/path before ":" (e.g. key:, my-key:, foo.bar:)
    if (expectKeyOrItem && isKeyBoundaryPrevChar(i > 0 ? line[i - 1] : undefined)) {
      let colonIdx = -1;
      for (let j = i; j < len; j += 1) {
        const cj = line[j];
        if (cj === "#" && j > i && (line[j - 1] === " " || line[j - 1] === "\t")) {
          break;
        }
        if (cj === "{" || cj === "}" || cj === "[" || cj === "]" || cj === '"' || cj === "'") {
          break;
        }
        if (cj === ":" && (j + 1 === len || line[j + 1] === " " || line[j + 1] === "\t")) {
          colonIdx = j;
          break;
        }
      }
      if (colonIdx > i) {
        const keyText = line.slice(i, colonIdx);
        out += span("tok-key", keyText);
        out += span("tok-punct", ":");
        i = colonIdx + 1;
        expectKeyOrItem = false;
        continue;
      }
    }

    // General unquoted word/scalar token up to whitespace or flow delimiter
    let j = i;
    while (j < len) {
      const cj = line[j];
      if (
        cj === " " ||
        cj === "\t" ||
        cj === "," ||
        cj === "[" ||
        cj === "]" ||
        cj === "{" ||
        cj === "}"
      ) {
        break;
      }
      if (cj === ":" && (j + 1 === len || line[j + 1] === " " || line[j + 1] === "\t")) {
        break;
      }
      if (cj === "#" && j > 0 && (line[j - 1] === " " || line[j - 1] === "\t")) {
        break;
      }
      j += 1;
    }
    if (j === i) {
      out += escapeHtml(line[i]);
      i += 1;
      continue;
    }
    const word = line.slice(i, j);
    const cls = classifyScalar(word);
    out += cls ? span(cls, word) : escapeHtml(word);
    i = j;
    expectKeyOrItem = false;
  }

  return out;
}

/** Highlight YAML into an array of per-line XSS-safe HTML fragments (preserving line count). */
export function highlightYamlLines(yaml: string): string[] {
  const normalized = yaml.replace(/\r\n/g, "\n");
  const lines = normalized.split("\n");
  if (normalized.length > MAX_HIGHLIGHT_BYTES || lines.length > MAX_HIGHLIGHT_LINES) {
    return lines.map((line) => escapeHtml(line));
  }
  return lines.map((line) => highlightYamlLine(line));
}

/** Highlight complete YAML document for `<pre><code>` overlay, preserving trailing newline height. */
export function highlightYaml(yaml: string): string {
  const lineHtmls = highlightYamlLines(yaml);
  if (yaml.endsWith("\n") && lineHtmls.length > 0 && lineHtmls[lineHtmls.length - 1] === "") {
    lineHtmls[lineHtmls.length - 1] = " ";
  }
  return lineHtmls.join("\n");
}

export interface TabIndentResult {
  value: string;
  selectionStart: number;
  selectionEnd: number;
}

const INDENT = "  ";

/** Apply 2-space Tab or Shift+Tab indentation on a single cursor position or selected block. */
export function applyYamlTabIndentation(
  value: string,
  selectionStart: number,
  selectionEnd: number,
  shiftKey: boolean,
): TabIndentResult {
  const start = Math.max(0, Math.min(selectionStart, value.length));
  const end = Math.max(start, Math.min(selectionEnd, value.length));

  if (start === end && !shiftKey) {
    return {
      value: value.slice(0, start) + INDENT + value.slice(end),
      selectionStart: start + INDENT.length,
      selectionEnd: start + INDENT.length,
    };
  }

  const blockStart = value.lastIndexOf("\n", start - 1) + 1;
  const effectiveEnd = end > start && value[end - 1] === "\n" ? end - 1 : end;
  const nextNl = value.indexOf("\n", effectiveEnd);
  const blockEnd = nextNl === -1 ? value.length : nextNl;

  const lines = value.slice(blockStart, blockEnd).split("\n");
  let firstDelta = 0;
  let totalDelta = 0;

  const updated = lines.map((line, idx) => {
    if (!shiftKey) {
      if (idx === 0) firstDelta = INDENT.length;
      totalDelta += INDENT.length;
      return INDENT + line;
    }
    const leadMatch = line.match(/^ {1,2}/);
    const removed = leadMatch ? leadMatch[0].length : 0;
    if (idx === 0) firstDelta = -removed;
    totalDelta -= removed;
    return line.slice(removed);
  });

  const nextValue = value.slice(0, blockStart) + updated.join("\n") + value.slice(blockEnd);

  let nextStart: number;
  if (!shiftKey) {
    nextStart = start > blockStart ? start + firstDelta : blockStart;
  } else {
    nextStart = Math.max(blockStart, start + firstDelta);
  }
  const nextEnd = Math.max(nextStart, end + totalDelta);

  return {
    value: nextValue,
    selectionStart: nextStart,
    selectionEnd: nextEnd,
  };
}
