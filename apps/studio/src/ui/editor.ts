export interface EditorDiagnostic {
  code: string;
  message: string;
  line: number;
  column: number;
}

export class StudioEditor {
  private readonly textarea: HTMLTextAreaElement;
  private readonly compilerStatusEl: HTMLElement;
  private readonly diagnosticsEl: HTMLElement;
  private readonly cursorEl: HTMLElement;
  private readonly exportBtn: HTMLButtonElement;
  private readonly exportHintEl: HTMLElement;

  private filename = "audio_dial.yaml";
  private version = 1;

  constructor(options: {
    textarea: HTMLTextAreaElement;
    compilerStatusEl: HTMLElement;
    diagnosticsEl: HTMLElement;
    cursorEl: HTMLElement;
    exportBtn: HTMLButtonElement;
    exportHintEl: HTMLElement;
  }) {
    this.textarea = options.textarea;
    this.compilerStatusEl = options.compilerStatusEl;
    this.diagnosticsEl = options.diagnosticsEl;
    this.cursorEl = options.cursorEl;
    this.exportBtn = options.exportBtn;
    this.exportHintEl = options.exportHintEl;

    this.compilerStatusEl.textContent = "Compiler: Phase S1 preload mode";
    this.bindEvents();
  }

  private bindEvents(): void {
    const syncCursor = () => this.updateCursorInfo();
    this.textarea.addEventListener("input", () => {
      this.version += 1;
      syncCursor();
    });
    this.textarea.addEventListener("click", syncCursor);
    this.textarea.addEventListener("keyup", syncCursor);

    this.exportBtn.addEventListener("click", () => {
      this.downloadSceneYaml();
    });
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

  setDiagnostics(diagnostics: EditorDiagnostic[], statusSummary?: string): void {
    if (statusSummary) {
      this.compilerStatusEl.textContent = statusSummary;
    }
    if (diagnostics.length === 0) {
      this.diagnosticsEl.textContent = "No diagnostics. Preloaded scene IR is active.";
      this.diagnosticsEl.classList.remove("has-errors");
      return;
    }
    this.diagnosticsEl.classList.add("has-errors");
    this.diagnosticsEl.textContent = diagnostics
      .map((d) => `${d.code} [${d.line}:${d.column}]: ${d.message}`)
      .join("\n");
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
