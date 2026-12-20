import type { CompilerState } from "../transport/studio-transport";
import type { Diagnostic } from "../worker/protocol";

export type EditorDiagnostic = Diagnostic;

export class StudioEditor {
  private readonly textarea: HTMLTextAreaElement;
  private readonly compilerStatusEl: HTMLElement;
  private readonly diagnosticsEl: HTMLElement;
  private readonly cursorEl: HTMLElement;
  private readonly exportBtn: HTMLButtonElement;
  private readonly exportHintEl: HTMLElement;
  private readonly approxNoticeEl: HTMLElement | null;
  private readonly checkBtn: HTMLButtonElement | null;
  private readonly compileBtn: HTMLButtonElement | null;

  private filename = "audio_dial.yaml";
  private version = 1;
  private onEditCallbacks = new Set<() => void>();

  constructor(options: {
    textarea: HTMLTextAreaElement;
    compilerStatusEl: HTMLElement;
    diagnosticsEl: HTMLElement;
    cursorEl: HTMLElement;
    exportBtn: HTMLButtonElement;
    exportHintEl: HTMLElement;
    approxNoticeEl?: HTMLElement | null;
    checkBtn?: HTMLButtonElement | null;
    compileBtn?: HTMLButtonElement | null;
    onCheck?: () => void;
    onCompile?: () => void;
  }) {
    this.textarea = options.textarea;
    this.compilerStatusEl = options.compilerStatusEl;
    this.diagnosticsEl = options.diagnosticsEl;
    this.cursorEl = options.cursorEl;
    this.exportBtn = options.exportBtn;
    this.exportHintEl = options.exportHintEl;
    this.approxNoticeEl = options.approxNoticeEl ?? null;
    this.checkBtn = options.checkBtn ?? null;
    this.compileBtn = options.compileBtn ?? null;

    this.setCompilerState("BOOTING");
    this.bindEvents(options.onCheck, options.onCompile);
  }

  private bindEvents(onCheck?: () => void, onCompile?: () => void): void {
    const syncCursor = () => this.updateCursorInfo();
    this.textarea.addEventListener("input", () => {
      this.version += 1;
      syncCursor();
      for (const cb of this.onEditCallbacks) {
        cb();
      }
    });
    this.textarea.addEventListener("click", syncCursor);
    this.textarea.addEventListener("keyup", syncCursor);

    this.exportBtn.addEventListener("click", () => {
      this.downloadSceneYaml();
    });
    this.checkBtn?.addEventListener("click", () => onCheck?.());
    this.compileBtn?.addEventListener("click", () => onCompile?.());
  }

  onEdit(cb: () => void): () => void {
    this.onEditCallbacks.add(cb);
    return () => this.onEditCallbacks.delete(cb);
  }

  setCompilerState(state: CompilerState, detail?: string): void {
    this.compilerStatusEl.classList.remove("is-ready", "is-restarting");
    if (state === "BOOTING") {
      this.compilerStatusEl.textContent = "Booting Pyodide...";
    } else if (state === "READY") {
      this.compilerStatusEl.textContent = detail || "Compiler Ready";
      this.compilerStatusEl.classList.add("is-ready");
    } else {
      this.compilerStatusEl.textContent = "Restarting...";
      this.compilerStatusEl.classList.add("is-restarting");
    }
    if (this.checkBtn) this.checkBtn.disabled = state !== "READY";
    if (this.compileBtn) this.compileBtn.disabled = state !== "READY";
  }

  setYaml(yamlText: string, filename?: string): number {
    this.textarea.value = yamlText;
    if (filename) {
      this.filename = filename;
    }
    this.version += 1;
    this.updateCursorInfo();
    return this.version;
  }

  getYaml(): string {
    return this.textarea.value;
  }

  getFilename(): string {
    return this.filename;
  }

  getVersion(): number {
    return this.version;
  }

  getLineCount(): number {
    const text = this.textarea.value;
    return text === "" ? 0 : text.split(/\r?\n/).length;
  }

  jumpTo(line: number, column: number): void {
    const lines = this.textarea.value.split(/\r?\n/);
    const clampedLine = Math.max(1, Math.min(lines.length, line));
    let offset = 0;
    for (let i = 0; i < clampedLine - 1; i += 1) {
      offset += lines[i].length + 1;
    }
    const lineLen = lines[clampedLine - 1]?.length ?? 0;
    const colOffset = Math.max(0, Math.min(lineLen, column - 1));
    const targetOffset = offset + colOffset;

    this.textarea.focus();
    this.textarea.setSelectionRange(targetOffset, targetOffset);

    const approxLineHeight = 19;
    this.textarea.scrollTop = Math.max(0, (clampedLine - 4) * approxLineHeight);
    this.updateCursorInfo();
  }

  setDiagnostics(diagnostics: Diagnostic[], statusSummary?: string): void {
    if (statusSummary) {
      this.compilerStatusEl.textContent = statusSummary;
    }

    const errors = diagnostics.filter((d) => d.severity === "error");
    const warnings = diagnostics.filter((d) => d.severity === "warning");
    const approxWarnings = warnings.filter((w) => w.code === "W_PREVIEW_APPROXIMATION");

    if (this.approxNoticeEl) {
      if (approxWarnings.length > 0) {
        this.approxNoticeEl.hidden = false;
        this.approxNoticeEl.textContent = `WebGL preview approximates ${approxWarnings.length} Blender-only feature(s); click Export for Blender (redolt render scene.yaml) for full Cycles/EEVEE fidelity.`;
      } else {
        this.approxNoticeEl.hidden = true;
        this.approxNoticeEl.textContent = "";
      }
    }

    this.diagnosticsEl.innerHTML = "";
    this.diagnosticsEl.classList.remove("has-errors", "has-warnings");

    if (diagnostics.length === 0) {
      const okLine = document.createElement("div");
      okLine.className = "diag-empty";
      okLine.textContent = "0 errors, 0 warnings.";
      this.diagnosticsEl.appendChild(okLine);
      return;
    }

    if (errors.length > 0) {
      this.diagnosticsEl.classList.add("has-errors");
    } else if (warnings.length > 0) {
      this.diagnosticsEl.classList.add("has-warnings");
    }

    for (const d of diagnostics) {
      const row = document.createElement("button");
      row.type = "button";
      row.className = `diag-item diag-${d.severity}`;
      row.addEventListener("click", () => this.jumpTo(d.line, d.column));

      const badge = document.createElement("span");
      badge.className = "diag-code";
      badge.textContent = `${d.code} [${d.line}:${d.column}]`;

      const loc = document.createElement("span");
      loc.className = "diag-path";
      loc.textContent = d.path ? ` (${d.path})` : "";

      const msg = document.createElement("span");
      msg.className = "diag-msg";
      msg.textContent = `: ${d.message}`;

      row.append(badge, loc, msg);

      if (d.hint) {
        const hint = document.createElement("span");
        hint.className = "diag-hint";
        hint.textContent = ` — hint: ${d.hint}`;
        row.appendChild(hint);
      }

      this.diagnosticsEl.appendChild(row);
    }
  }

  private updateCursorInfo(): void {
    const pos = this.textarea.selectionStart ?? 0;
    const before = this.textarea.value.slice(0, pos);
    const lines = before.split("\n");
    const line = lines.length;
    const col = lines[lines.length - 1].length + 1;
    this.cursorEl.textContent = `${this.filename} · Ln ${line}, Col ${col} · v${this.version}`;
  }

  downloadSceneYaml(): void {
    const blob = new Blob([this.textarea.value], { type: "text/yaml;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "scene.yaml";
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    this.exportHintEl.hidden = false;
  }
}
