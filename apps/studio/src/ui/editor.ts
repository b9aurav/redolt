import type { ActivitySnapshot, ActivityTracker } from "../activity-tracker";
import { parseModelParams, parseSceneImports, resolveSceneDisplayLabel } from "../catalog/models";
import {
  appendImportToSceneYaml,
  buildNewModelTemplate,
  buildNewSceneTemplate,
  removeImportFromSceneYaml,
} from "../catalog/templates";
import { buildSceneZipBlob } from "../export/bundle";
import type { CompilerState } from "../transport/studio-transport";
import {
  isBundledModelPath,
  MAX_CUSTOM_MODEL_FILES,
  validateModelOverridePath,
  validateSceneFilename,
} from "../worker/limits";
import type { Diagnostic, ModelInfo } from "../worker/protocol";
import { applyYamlTabIndentation, highlightYamlLines } from "../yaml-highlight";

export type EditorDiagnostic = Diagnostic;

interface TabViewState {
  selectionStart: number;
  selectionEnd: number;
  scrollTop: number;
}

export class StudioEditor {
  private readonly textarea: HTMLTextAreaElement;
  private readonly compilerStatusEl: HTMLElement;
  private readonly diagnosticsEl: HTMLElement;
  private readonly cursorEl: HTMLElement;
  private readonly exportBtn: HTMLButtonElement;
  private readonly exportHintEl: HTMLElement;
  private readonly onExport?: () => void;
  private readonly approxNoticeEl: HTMLElement | null;
  private readonly checkBtn: HTMLButtonElement | null;
  private readonly compileBtn: HTMLButtonElement | null;
  private readonly tabsEl: HTMLElement | null;
  private readonly resetFileBtn: HTMLButtonElement | null;
  private readonly deleteFileBtn: HTMLButtonElement | null;
  private readonly problemsToggleBtn: HTMLButtonElement | null;
  private readonly gutterEl: HTMLElement | null;
  private readonly highlightPreEl: HTMLElement | null;
  private readonly highlightCodeEl: HTMLElement | null;
  private readonly activity?: ActivityTracker;
  private readonly loadModelSource?: (relPath: string) => Promise<string | null>;
  private readonly onCompile?: () => void;

  private sceneFilename = "audio_dial.yaml";
  private sceneYaml = "";
  private presetSource: { name: string; yaml: string } | null = null;
  private uploadedSource: { filename: string; yaml: string } | null = null;
  private activeTabPath = "audio_dial.yaml";
  private importedModelPaths: string[] = [];
  private customModelPaths = new Set<string>();
  private modelBaselines = new Map<string, string>();
  private modelBuffers = new Map<string, string>();
  private loadingModels = new Set<string>();
  private tabViewStates = new Map<string, TabViewState>();
  private lastDiagnostics: Diagnostic[] = [];
  private diagnosticsManuallyToggled: boolean | null = null;
  private version = 1;
  private onEditCallbacks = new Set<() => void>();
  private renderedOverlayValue = "";
  private renderedDiagSignature = "";
  private renderedActiveLine = 1;
  private pulsedLine: number | null = null;
  private pulseTimer: ReturnType<typeof setTimeout> | null = null;
  private compilerState: CompilerState = "BOOTING";
  private statusSummary = "Ready";
  private statusErrorLabel: string | null = null;
  private currentActivity: ActivitySnapshot | null = null;
  private activeFileTabs = new Set<string>();
  private exportDoneTimer: ReturnType<typeof setTimeout> | null = null;

  constructor(options: {
    textarea: HTMLTextAreaElement;
    compilerStatusEl: HTMLElement;
    diagnosticsEl: HTMLElement;
    cursorEl: HTMLElement;
    exportBtn: HTMLButtonElement;
    exportHintEl: HTMLElement;
    onExport?: () => void;
    approxNoticeEl?: HTMLElement | null;
    checkBtn?: HTMLButtonElement | null;
    compileBtn?: HTMLButtonElement | null;
    tabsEl?: HTMLElement | null;
    resetFileBtn?: HTMLButtonElement | null;
    deleteFileBtn?: HTMLButtonElement | null;
    problemsToggleBtn?: HTMLButtonElement | null;
    gutterEl?: HTMLElement | null;
    highlightPreEl?: HTMLElement | null;
    highlightCodeEl?: HTMLElement | null;
    activity?: ActivityTracker;
    loadModelSource?: (relPath: string) => Promise<string | null>;
    onCheck?: () => void;
    onCompile?: () => void;
  }) {
    this.textarea = options.textarea;
    this.compilerStatusEl = options.compilerStatusEl;
    this.diagnosticsEl = options.diagnosticsEl;
    this.cursorEl = options.cursorEl;
    this.exportBtn = options.exportBtn;
    this.exportHintEl = options.exportHintEl;
    this.onExport = options.onExport;
    this.approxNoticeEl = options.approxNoticeEl ?? null;
    this.checkBtn = options.checkBtn ?? null;
    this.compileBtn = options.compileBtn ?? null;
    this.tabsEl = options.tabsEl ?? null;
    this.resetFileBtn = options.resetFileBtn ?? null;
    this.deleteFileBtn = options.deleteFileBtn ?? null;
    this.problemsToggleBtn = options.problemsToggleBtn ?? null;
    this.gutterEl = options.gutterEl ?? null;
    this.highlightPreEl = options.highlightPreEl ?? null;
    this.highlightCodeEl = options.highlightCodeEl ?? null;
    this.activity = options.activity;
    this.loadModelSource = options.loadModelSource;
    this.onCompile = options.onCompile;

    this.sceneYaml = options.textarea.value;
    this.setCompilerState("BOOTING");
    this.bindEvents(options.onCheck, options.onCompile);
    this.syncTabsFromSceneImports();
    this.renderCodeOverlay();
  }

  private bindEvents(onCheck?: () => void, onCompile?: () => void): void {
    const syncCursor = () => this.updateCursorInfo();
    const applyBufferChange = () => {
      if (this.activeTabPath === this.sceneFilename) {
        this.sceneYaml = this.textarea.value;
        this.syncTabsFromSceneImports();
      } else {
        this.modelBuffers.set(this.activeTabPath, this.textarea.value);
        this.renderTabs();
        this.updateTabButtons();
      }
      this.version += 1;
      syncCursor();
      this.syncOverlayScroll();
      for (const cb of this.onEditCallbacks) {
        cb();
      }
    };

    this.textarea.addEventListener("input", applyBufferChange);
    this.textarea.addEventListener("keydown", (event) => {
      if (event.key !== "Tab" || event.ctrlKey || event.metaKey || event.altKey) {
        return;
      }
      event.preventDefault();
      const next = applyYamlTabIndentation(
        this.textarea.value,
        this.textarea.selectionStart ?? 0,
        this.textarea.selectionEnd ?? 0,
        event.shiftKey,
      );
      if (next.value === this.textarea.value) {
        this.textarea.setSelectionRange(next.selectionStart, next.selectionEnd);
        syncCursor();
        return;
      }
      const prevTop = this.textarea.scrollTop;
      const prevLeft = this.textarea.scrollLeft;
      this.textarea.value = next.value;
      this.textarea.setSelectionRange(next.selectionStart, next.selectionEnd);
      this.textarea.scrollTop = prevTop;
      this.textarea.scrollLeft = prevLeft;
      applyBufferChange();
    });
    this.textarea.addEventListener("click", syncCursor);
    this.textarea.addEventListener("keyup", syncCursor);
    this.textarea.addEventListener("select", syncCursor);
    this.textarea.addEventListener("scroll", () => this.syncOverlayScroll());

    this.exportBtn.addEventListener("click", () => {
      if (this.onExport) {
        this.onExport();
      } else {
        void this.downloadBlenderExport();
      }
    });
    this.resetFileBtn?.addEventListener("click", () => {
      if (this.resetActiveModelFile()) {
        for (const cb of this.onEditCallbacks) {
          cb();
        }
      }
    });
    this.deleteFileBtn?.addEventListener("click", () => {
      if (this.deleteCustomModel(this.activeTabPath)) {
        this.onCompile?.();
      }
    });
    this.checkBtn?.addEventListener("click", () => onCheck?.());
    this.compileBtn?.addEventListener("click", () => onCompile?.());
    this.problemsToggleBtn?.addEventListener("click", () => {
      const currentlyCollapsed = this.diagnosticsEl.classList.contains("is-collapsed");
      const currentlyHidden = this.diagnosticsEl.classList.contains("is-hidden-tray");
      const expand = currentlyCollapsed || currentlyHidden;
      this.diagnosticsManuallyToggled = expand;
      this.syncDiagnosticsTrayState();
    });
  }

  private setCompilerLabelText(text: string): void {
    const labelEl = this.compilerStatusEl.querySelector<HTMLElement>(".compiler-label");
    if (labelEl) {
      labelEl.textContent = text;
    } else {
      this.compilerStatusEl.textContent = text;
    }
    this.compilerStatusEl.title = text;
  }

  private syncCompilerPill(): void {
    const snap = this.currentActivity;
    this.compilerStatusEl.classList.remove("is-ready", "is-busy", "is-restarting", "is-error");

    if (snap?.showBarSpinner && snap.visualLabel) {
      this.compilerStatusEl.classList.add("is-busy");
      this.setCompilerLabelText(snap.visualLabel);
      return;
    }

    if (this.compilerState === "BOOTING") {
      this.compilerStatusEl.classList.add("is-busy");
      this.setCompilerLabelText("Initializing compiler…");
      return;
    }

    if (this.compilerState === "RESTARTING") {
      this.compilerStatusEl.classList.add("is-restarting");
      this.setCompilerLabelText("Restarting compiler…");
      return;
    }

    if (this.statusErrorLabel) {
      this.compilerStatusEl.classList.add("is-error");
      this.setCompilerLabelText(this.statusErrorLabel);
      return;
    }

    this.compilerStatusEl.classList.add("is-ready");
    this.setCompilerLabelText(this.statusSummary || "Ready");
  }

  setStatusError(label: string | null): void {
    this.statusErrorLabel = label;
    this.syncCompilerPill();
  }

  setActivityState(snap: ActivitySnapshot): void {
    this.currentActivity = snap;
    this.syncCompilerPill();

    const nextActiveFiles = new Set<string>(
      snap.showBarSpinner ? snap.activeFiles : [],
    );
    const prevKey = Array.from(this.activeFileTabs).sort().join("|");
    const nextKey = Array.from(nextActiveFiles).sort().join("|");
    if (prevKey !== nextKey) {
      this.activeFileTabs = nextActiveFiles;
      this.renderTabs();
    }

    const isCheckOrCompile = snap.byKind.check > 0 || snap.byKind.compile > 0;
    if (isCheckOrCompile && this.lastDiagnostics.length > 0) {
      this.diagnosticsEl.setAttribute("data-stale", "true");
      if (!this.diagnosticsEl.querySelector(".diag-updating")) {
        const notice = document.createElement("div");
        notice.className = "diag-updating";
        notice.textContent = "Updating…";
        this.diagnosticsEl.prepend(notice);
      }
    }

    this.updateTabButtons();
    this.syncProblemsControl();
  }

  private syncProblemsControl(): void {
    if (!this.problemsToggleBtn) return;

    const snap = this.currentActivity;
    const isEditorOp =
      snap !== null &&
      snap.showBarSpinner &&
      (snap.byKind.check > 0 || snap.byKind.compile > 0 || snap.byKind["load-model"] > 0);

    if (isEditorOp) {
      const target = snap.primaryTask?.file
        ? this.shortLabel(snap.primaryTask.file)
        : this.shortLabel(this.activeTabPath);
      const verb =
        snap.byKind.compile > 0
          ? "Compiling"
          : snap.byKind.check > 0
            ? "Checking"
            : "Loading";
      this.problemsToggleBtn.classList.remove("has-errors", "has-warnings");
      this.problemsToggleBtn.classList.add("is-busy");
      this.problemsToggleBtn.innerHTML = "";
      const spinner = document.createElement("span");
      spinner.className = "redolt-spinner is-inline";
      spinner.setAttribute("aria-hidden", "true");
      const label = document.createElement("span");
      label.textContent = `${verb} ${target}…`;
      this.problemsToggleBtn.append(spinner, label);
      return;
    }

    this.problemsToggleBtn.classList.remove("is-busy");
    const count = this.lastDiagnostics.length;
    const errors = this.lastDiagnostics.filter((d) => d.severity === "error").length;
    const warnings = this.lastDiagnostics.filter((d) => d.severity === "warning").length;
    this.problemsToggleBtn.classList.remove("has-errors", "has-warnings");
    if (errors > 0) this.problemsToggleBtn.classList.add("has-errors");
    else if (warnings > 0) this.problemsToggleBtn.classList.add("has-warnings");
    this.problemsToggleBtn.textContent =
      count === 0 ? "✓ 0 errors · 0 warnings" : `Problems (${count})`;
  }

  private syncDiagnosticsTrayState(): void {
    this.syncProblemsControl();
    const count = this.lastDiagnostics.length;

    if (count === 0) {
      this.diagnosticsEl.classList.add("is-collapsed");
      this.diagnosticsEl.classList.remove("is-hidden-tray");
      this.problemsToggleBtn?.setAttribute("aria-expanded", "false");
    } else {
      const hidden = this.diagnosticsManuallyToggled === false;
      this.diagnosticsEl.classList.remove("is-collapsed");
      this.diagnosticsEl.classList.toggle("is-hidden-tray", hidden);
      this.problemsToggleBtn?.setAttribute("aria-expanded", hidden ? "false" : "true");
    }
  }

  onEdit(cb: () => void): () => void {
    this.onEditCallbacks.add(cb);
    return () => this.onEditCallbacks.delete(cb);
  }

  setCompilerState(state: CompilerState, detail?: string): void {
    this.compilerState = state;
    if (state === "READY") {
      this.statusErrorLabel = null;
      this.statusSummary = detail || "Ready";
    } else if (detail) {
      this.statusSummary = detail;
    }
    this.syncCompilerPill();

    const busyCheck = (this.currentActivity?.byKind.check ?? 0) > 0;
    const busyCompile = (this.currentActivity?.byKind.compile ?? 0) > 0;
    if (this.checkBtn) this.checkBtn.disabled = state !== "READY" || busyCheck;
    if (this.compileBtn) this.compileBtn.disabled = state !== "READY" || busyCompile;
  }

  private normalizeFileRef(rawFile?: string | null): string | null {
    if (!rawFile) return null;
    let cleaned = rawFile.trim().replace(/\\/g, "/").replace(/^\/tmp\/project\//, "").replace(/^\.\//, "");
    if (!cleaned) return null;
    const idx = cleaned.indexOf("models/");
    if (idx >= 0) {
      return cleaned.slice(idx);
    }
    if (!cleaned.includes("/") && cleaned.endsWith(".model.yaml")) {
      return `models/${cleaned}`;
    }
    return cleaned;
  }

  private normalizeModelPath(rawPath: string): string {
    return this.normalizeFileRef(rawPath) ?? rawPath.trim().replace(/^\.\//, "");
  }

  private getVisibleModelTabs(): string[] {
    const seen = new Set<string>(this.importedModelPaths);
    const extras = Array.from(this.customModelPaths).filter((p) => !seen.has(p));
    return [...this.importedModelPaths, ...extras];
  }

  private resolveTabForFile(rawFile?: string | null): string {
    const norm = this.normalizeFileRef(rawFile);
    if (!norm) return this.sceneFilename;
    const visibleModels = this.getVisibleModelTabs();
    if (visibleModels.includes(norm)) {
      return norm;
    }
    const base = norm.split("/").pop() ?? norm;
    const matched = visibleModels.find((p) => p.endsWith(`/${base}`) || p === base);
    return matched ?? this.sceneFilename;
  }

  private shortLabel(tabPath: string): string {
    if (tabPath === this.sceneFilename) {
      return tabPath;
    }
    return tabPath.startsWith("models/") ? tabPath.slice("models/".length) : tabPath;
  }

  isCustomModel(relPath: string): boolean {
    const norm = this.normalizeModelPath(relPath);
    return this.customModelPaths.has(norm) && !isBundledModelPath(norm);
  }

  hasModel(relPath: string): boolean {
    const norm = this.normalizeModelPath(relPath);
    return (
      isBundledModelPath(norm) ||
      this.modelBaselines.has(norm) ||
      this.modelBuffers.has(norm) ||
      this.customModelPaths.has(norm)
    );
  }

  getCustomModels(): ModelInfo[] {
    return Array.from(this.customModelPaths)
      .sort()
      .map((path) => {
        const name = path.slice("models/".length, -".model.yaml".length);
        const yamlText = this.getModelYaml(path) ?? "";
        return {
          name,
          path,
          source: "custom" as const,
          params: parseModelParams(yamlText),
        };
      });
  }

  isModelDirty(relPath: string): boolean {
    const norm = this.normalizeModelPath(relPath);
    if (norm === this.sceneFilename) return false;
    if (this.isCustomModel(norm)) return true;
    const buf = this.modelBuffers.get(norm);
    if (buf === undefined) return false;
    const base = this.modelBaselines.get(norm);
    return base !== undefined && buf !== base;
  }

  private syncTabsFromSceneImports(): void {
    const imports = parseSceneImports(this.sceneYaml);
    this.importedModelPaths = imports;

    for (const relPath of imports) {
      if (
        !this.customModelPaths.has(relPath) &&
        !this.modelBaselines.has(relPath) &&
        !this.loadingModels.has(relPath) &&
        this.loadModelSource
      ) {
        this.loadingModels.add(relPath);
        const fetchSource = () => this.loadModelSource!(relPath);
        const loader = this.activity
          ? this.activity.run("load-model", `Loading ${this.shortLabel(relPath)}…`, fetchSource, {
              file: relPath,
            })
          : fetchSource();
        void loader
          .then((source) => {
            if (source === null) return;
            this.modelBaselines.set(relPath, source);
            if (!this.modelBuffers.has(relPath)) {
              this.modelBuffers.set(relPath, source);
              if (this.activeTabPath === relPath && this.textarea.value === "") {
                this.textarea.value = source;
                this.updateCursorInfo();
              }
            }
          })
          .catch(() => {
            // Non-blocking: baseline stays absent if fetch fails
          })
          .finally(() => {
            this.loadingModels.delete(relPath);
            this.renderTabs();
            this.updateTabButtons();
          });
      }
    }

    if (
      this.activeTabPath !== this.sceneFilename &&
      !this.getVisibleModelTabs().includes(this.activeTabPath)
    ) {
      this.switchTab(this.sceneFilename);
      return;
    }

    this.renderTabs();
    this.updateTabButtons();
  }

  private saveCurrentTabViewState(): void {
    this.tabViewStates.set(this.activeTabPath, {
      selectionStart: this.textarea.selectionStart ?? 0,
      selectionEnd: this.textarea.selectionEnd ?? 0,
      scrollTop: this.textarea.scrollTop ?? 0,
    });
  }

  switchTab(tabPath: string): void {
    if (tabPath === this.activeTabPath) {
      return;
    }
    if (tabPath !== this.sceneFilename && !this.getVisibleModelTabs().includes(tabPath)) {
      return;
    }

    this.saveCurrentTabViewState();
    if (this.activeTabPath === this.sceneFilename) {
      this.sceneYaml = this.textarea.value;
    } else {
      this.modelBuffers.set(this.activeTabPath, this.textarea.value);
    }

    this.activeTabPath = tabPath;
    if (tabPath === this.sceneFilename) {
      this.textarea.value = this.sceneYaml;
      this.textarea.setAttribute("aria-label", `Scene YAML editor (${this.sceneFilename})`);
    } else {
      const content = this.modelBuffers.get(tabPath) ?? this.modelBaselines.get(tabPath) ?? "";
      this.textarea.value = content;
      this.textarea.setAttribute("aria-label", `Model YAML editor (${tabPath})`);
    }

    const saved = this.tabViewStates.get(tabPath);
    if (saved) {
      this.textarea.setSelectionRange(saved.selectionStart, saved.selectionEnd);
      this.textarea.scrollTop = saved.scrollTop;
    } else {
      this.textarea.setSelectionRange(0, 0);
      this.textarea.scrollTop = 0;
    }

    this.renderTabs();
    this.updateTabButtons();
    this.updateCursorInfo();
    this.syncOverlayScroll();
  }

  private renderTabs(): void {
    if (!this.tabsEl) return;

    const allTabs = [this.sceneFilename, ...this.getVisibleModelTabs()];
    const counts = new Map<string, { errors: number; warnings: number }>();
    for (const tab of allTabs) {
      counts.set(tab, { errors: 0, warnings: 0 });
    }
    for (const d of this.lastDiagnostics) {
      const targetTab = this.resolveTabForFile(d.file);
      const entry = counts.get(targetTab);
      if (!entry) continue;
      if (d.severity === "error") entry.errors += 1;
      else entry.warnings += 1;
    }

    this.tabsEl.innerHTML = "";
    for (const tabPath of allTabs) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.setAttribute("role", "tab");
      const isActive = tabPath === this.activeTabPath;
      btn.setAttribute("aria-selected", isActive ? "true" : "false");
      btn.dataset.tabPath = tabPath;
      btn.className = isActive ? "editor-tab active" : "editor-tab";
      btn.title = tabPath;

      const label = document.createElement("span");
      label.textContent = this.shortLabel(tabPath);
      btn.appendChild(label);

      const indicator = document.createElement("span");
      indicator.className = "editor-tab-indicator";

      const diagCount = counts.get(tabPath);
      if (this.activeFileTabs.has(tabPath)) {
        const spinner = document.createElement("span");
        spinner.className = "redolt-spinner is-tab";
        spinner.setAttribute("aria-hidden", "true");
        indicator.appendChild(spinner);
      } else if (diagCount && (diagCount.errors > 0 || diagCount.warnings > 0)) {
        const badge = document.createElement("span");
        badge.className =
          diagCount.errors > 0
            ? "editor-tab-badge is-error"
            : "editor-tab-badge is-warning";
        badge.textContent = String(diagCount.errors > 0 ? diagCount.errors : diagCount.warnings);
        indicator.appendChild(badge);
      } else if (this.isModelDirty(tabPath)) {
        const dirty = document.createElement("span");
        dirty.className = "editor-tab-dirty";
        dirty.title = "Modified locally";
        dirty.textContent = "•";
        indicator.appendChild(dirty);
      }
      btn.appendChild(indicator);

      btn.addEventListener("click", () => {
        this.switchTab(tabPath);
      });

      this.tabsEl.appendChild(btn);
    }
  }

  private updateTabButtons(): void {
    const isModelTab = this.activeTabPath !== this.sceneFilename;
    const isCustom = this.isCustomModel(this.activeTabPath);
    const isBusyCompile = (this.currentActivity?.byKind.compile ?? 0) > 0;
    if (this.resetFileBtn) {
      this.resetFileBtn.hidden = !isModelTab || isCustom;
      this.resetFileBtn.disabled =
        !isModelTab || isCustom || isBusyCompile || !this.isModelDirty(this.activeTabPath);
    }
    if (this.deleteFileBtn) {
      this.deleteFileBtn.hidden = !isCustom;
      this.deleteFileBtn.disabled = !isCustom || isBusyCompile;
    }
  }

  resetActiveModelFile(): boolean {
    if (this.activeTabPath === this.sceneFilename) return false;
    const baseline = this.modelBaselines.get(this.activeTabPath);
    if (baseline === undefined) return false;
    const prev = this.modelBuffers.get(this.activeTabPath);
    if (prev === baseline) return false;

    this.modelBuffers.set(this.activeTabPath, baseline);
    this.textarea.value = baseline;
    this.version += 1;
    this.renderTabs();
    this.updateTabButtons();
    this.updateCursorInfo();
    return true;
  }

  clearModelOverrides(): void {
    this.customModelPaths.clear();
    this.modelBuffers.clear();
    for (const [relPath, baseline] of this.modelBaselines.entries()) {
      this.modelBuffers.set(relPath, baseline);
    }
    if (this.activeTabPath !== this.sceneFilename) {
      this.activeTabPath = this.sceneFilename;
      this.textarea.value = this.sceneYaml;
      this.textarea.setAttribute("aria-label", `Scene YAML editor (${this.sceneFilename})`);
    }
    this.syncTabsFromSceneImports();
    this.updateCursorInfo();
  }

  getModelOverrides(): Record<string, string> {
    if (this.activeTabPath !== this.sceneFilename) {
      this.modelBuffers.set(this.activeTabPath, this.textarea.value);
    }
    const overrides: Record<string, string> = {};
    for (const [relPath, buf] of this.modelBuffers.entries()) {
      const base = this.modelBaselines.get(relPath);
      if (base === undefined || buf !== base) {
        overrides[relPath] = buf;
      }
    }
    return overrides;
  }

  getModelYaml(relPath: string): string | null {
    const norm = this.normalizeModelPath(relPath);
    if (this.activeTabPath === norm) {
      this.modelBuffers.set(norm, this.textarea.value);
    }
    return this.modelBuffers.get(norm) ?? this.modelBaselines.get(norm) ?? null;
  }

  setModelYaml(
    relPath: string,
    yamlText: string,
    baseline?: string | null,
    options?: { activate?: boolean },
  ): number {
    const norm = this.normalizeModelPath(relPath);
    if (baseline !== undefined && baseline !== null && !this.modelBaselines.has(norm)) {
      this.modelBaselines.set(norm, baseline);
    }
    if (!this.modelBaselines.has(norm) && !isBundledModelPath(norm)) {
      this.customModelPaths.add(norm);
    }
    this.modelBuffers.set(norm, yamlText);
    if (options?.activate !== false && this.activeTabPath !== norm) {
      this.switchTab(norm);
    }
    if (this.activeTabPath === norm) {
      this.textarea.value = yamlText;
      this.textarea.setAttribute("aria-label", `Model YAML editor (${norm})`);
      this.syncOverlayScroll();
    }
    this.version += 1;
    this.renderTabs();
    this.updateTabButtons();
    this.updateCursorInfo();
    return this.version;
  }

  createNewModel(
    slugOrPath: string,
    opts?: { importIntoScene?: boolean },
  ): { ok: true; path: string } | { ok: false; error: string } {
    const trimmed = slugOrPath.trim();
    const rawCandidate =
      trimmed.startsWith("models/") || trimmed.endsWith(".model.yaml")
        ? trimmed
        : `models/${trimmed}.model.yaml`;
    const check = validateModelOverridePath(rawCandidate);
    if (!check.ok) {
      return { ok: false, error: check.detail };
    }
    if (this.hasModel(check.normalized)) {
      return { ok: false, error: `'${check.normalized}' already exists.` };
    }
    if (!isBundledModelPath(check.normalized) && this.customModelPaths.size >= MAX_CUSTOM_MODEL_FILES) {
      return {
        ok: false,
        error: `Maximum ${MAX_CUSTOM_MODEL_FILES} custom model files reached for this session.`,
      };
    }

    const modelName = check.normalized.slice("models/".length, -".model.yaml".length);
    const starter = buildNewModelTemplate(modelName);
    this.customModelPaths.add(check.normalized);
    this.modelBuffers.set(check.normalized, starter);

    if (opts?.importIntoScene !== false) {
      const updatedScene = appendImportToSceneYaml(this.getYaml(), check.normalized);
      this.sceneYaml = updatedScene;
      if (this.activeTabPath === this.sceneFilename) {
        this.textarea.value = updatedScene;
      }
      this.importedModelPaths = parseSceneImports(updatedScene);
    }

    this.version += 1;
    this.switchTab(check.normalized);
    this.textarea.focus();
    for (const cb of this.onEditCallbacks) {
      cb();
    }
    return { ok: true, path: check.normalized };
  }

  createNewScene(
    slugOrFilename: string,
  ): { ok: true; filename: string } | { ok: false; error: string } {
    const trimmed = slugOrFilename.trim();
    const rawCandidate = trimmed.endsWith(".yaml") ? trimmed : `${trimmed}.yaml`;
    const check = validateSceneFilename(rawCandidate);
    if (!check.ok) {
      return { ok: false, error: check.detail };
    }
    if (check.normalized === this.sceneFilename) {
      return { ok: false, error: `Scene '${check.normalized}' is already open.` };
    }

    const sceneName = check.normalized.slice(0, -".yaml".length);
    const starter = buildNewSceneTemplate(sceneName);
    this.setYaml(starter, check.normalized, { clearModelOverrides: true });
    this.textarea.focus();
    for (const cb of this.onEditCallbacks) {
      cb();
    }
    return { ok: true, filename: check.normalized };
  }

  deleteCustomModel(relPath: string): boolean {
    const norm = relPath.trim().replace(/^\.\//, "");
    if (!this.isCustomModel(norm)) return false;

    this.customModelPaths.delete(norm);
    this.modelBuffers.delete(norm);
    this.tabViewStates.delete(norm);

    const updatedScene = removeImportFromSceneYaml(this.getYaml(), norm);
    this.sceneYaml = updatedScene;
    this.importedModelPaths = parseSceneImports(updatedScene);

    if (this.activeTabPath === norm) {
      this.activeTabPath = this.sceneFilename;
      this.textarea.value = this.sceneYaml;
      this.textarea.setAttribute("aria-label", `Scene YAML editor (${this.sceneFilename})`);
    } else if (this.activeTabPath === this.sceneFilename) {
      this.textarea.value = this.sceneYaml;
    }

    this.version += 1;
    this.syncTabsFromSceneImports();
    this.updateCursorInfo();
    return true;
  }

  getActiveTabPath(): string {
    return this.activeTabPath;
  }

  setYaml(
    yamlText: string,
    filename?: string,
    options?: {
      clearModelOverrides?: boolean;
      presetName?: string | null;
      uploadedFilename?: string | null;
      activateTab?: boolean;
    },
  ): number {
    const prevSceneFilename = this.sceneFilename;
    if (filename) {
      this.sceneFilename = filename;
    }
    this.sceneYaml = yamlText;

    if (options?.uploadedFilename) {
      this.uploadedSource = { filename: options.uploadedFilename, yaml: yamlText };
      this.presetSource = null;
    } else if (options?.presetName) {
      this.presetSource = { name: options.presetName, yaml: yamlText };
      this.uploadedSource = null;
    } else {
      this.presetSource = null;
      this.uploadedSource = null;
    }

    if (options?.clearModelOverrides) {
      this.customModelPaths.clear();
      this.modelBuffers.clear();
      for (const [relPath, baseline] of this.modelBaselines.entries()) {
        this.modelBuffers.set(relPath, baseline);
      }
      this.tabViewStates.clear();
      this.activeTabPath = this.sceneFilename;
    } else if (options?.activateTab || this.activeTabPath === prevSceneFilename) {
      this.activeTabPath = this.sceneFilename;
    }

    if (this.activeTabPath === this.sceneFilename) {
      this.textarea.value = yamlText;
      this.textarea.setAttribute("aria-label", `Scene YAML editor (${this.sceneFilename})`);
      this.syncOverlayScroll();
    }

    this.version += 1;
    this.syncTabsFromSceneImports();
    this.updateCursorInfo();
    return this.version;
  }

  getYaml(): string {
    if (this.activeTabPath === this.sceneFilename) {
      this.sceneYaml = this.textarea.value;
    }
    return this.sceneYaml;
  }

  getFilename(): string {
    return this.sceneFilename;
  }

  getDisplaySceneName(): string {
    return resolveSceneDisplayLabel({
      yamlText: this.getYaml(),
      uploadedFilename: this.uploadedSource?.filename,
      uploadedYaml: this.uploadedSource?.yaml,
      presetName: this.presetSource?.name,
      presetYaml: this.presetSource?.yaml,
    });
  }

  getVersion(): number {
    return this.version;
  }

  getLineCount(): number {
    const text = this.getYaml();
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

    const lineHeight = 20;
    this.textarea.scrollTop = Math.max(0, (clampedLine - 4) * lineHeight);
    this.syncOverlayScroll();

    if (this.pulseTimer !== null) {
      clearTimeout(this.pulseTimer);
    }
    this.pulsedLine = clampedLine;
    this.updateCursorInfo();
    this.pulseTimer = setTimeout(() => {
      this.pulseTimer = null;
      this.pulsedLine = null;
      this.renderCodeOverlay();
    }, 1100);
  }

  focusDiagnostic(diag: Diagnostic): void {
    const targetTab = this.resolveTabForFile(diag.file);
    if (targetTab !== this.activeTabPath) {
      this.switchTab(targetTab);
    }
    this.jumpTo(diag.line, diag.column);
  }

  private syncOverlayScroll(): void {
    if (this.highlightPreEl) {
      this.highlightPreEl.scrollTop = this.textarea.scrollTop;
      this.highlightPreEl.scrollLeft = this.textarea.scrollLeft;
    }
    if (this.gutterEl) {
      this.gutterEl.scrollTop = this.textarea.scrollTop;
    }
  }

  private getActiveTabDiagnosticsByLine(): Map<number, "error" | "warning"> {
    const map = new Map<number, "error" | "warning">();
    for (const d of this.lastDiagnostics) {
      if (this.resolveTabForFile(d.file) !== this.activeTabPath) continue;
      const lineNum = Math.max(1, d.line);
      const prev = map.get(lineNum);
      if (d.severity === "error" || prev === undefined) {
        map.set(lineNum, d.severity);
      }
    }
    return map;
  }

  private renderCodeOverlay(cursorLine?: number): void {
    if (!this.gutterEl && !this.highlightCodeEl) return;

    const text = this.textarea.value;
    const activeLine =
      cursorLine ??
      (this.textarea.value.slice(0, this.textarea.selectionStart ?? 0).split("\n").length || 1);
    const diagsByLine = this.getActiveTabDiagnosticsByLine();
    const diagSignature = `${this.activeTabPath}|${this.pulsedLine ?? ""}|${Array.from(diagsByLine.entries())
      .map(([ln, sev]) => `${ln}:${sev}`)
      .join(",")}`;

    const needsFullRebuild =
      text !== this.renderedOverlayValue || diagSignature !== this.renderedDiagSignature;

    if (!needsFullRebuild) {
      if (activeLine !== this.renderedActiveLine) {
        const prevIdx = this.renderedActiveLine - 1;
        const nextIdx = activeLine - 1;
        this.highlightCodeEl?.children[prevIdx]?.classList.remove("is-active");
        this.highlightCodeEl?.children[nextIdx]?.classList.add("is-active");
        this.gutterEl?.children[prevIdx]?.classList.remove("is-active");
        this.gutterEl?.children[nextIdx]?.classList.add("is-active");
        this.renderedActiveLine = activeLine;
      }
      return;
    }

    const lineHtmls = highlightYamlLines(text);
    const codeParts: string[] = [];
    const gutterParts: string[] = [];

    for (let i = 0; i < lineHtmls.length; i += 1) {
      const lineNum = i + 1;
      const sev = diagsByLine.get(lineNum);
      let cls = lineNum === activeLine ? " is-active" : "";
      if (sev === "error") cls += " is-error";
      else if (sev === "warning") cls += " is-warning";
      if (this.pulsedLine === lineNum) cls += " is-pulse";

      codeParts.push(`<span class="code-line${cls}">${lineHtmls[i] || " "}</span>`);
      gutterParts.push(`<div class="gutter-line${cls}">${lineNum}</div>`);
    }

    if (this.highlightCodeEl) {
      this.highlightCodeEl.innerHTML = codeParts.join("");
    }
    if (this.gutterEl) {
      this.gutterEl.innerHTML = gutterParts.join("");
    }

    this.renderedOverlayValue = text;
    this.renderedDiagSignature = diagSignature;
    this.renderedActiveLine = activeLine;
    this.syncOverlayScroll();
  }

  setDiagnostics(diagnostics: Diagnostic[], statusSummary?: string): void {
    this.lastDiagnostics = diagnostics;
    this.diagnosticsManuallyToggled = null;
    this.diagnosticsEl.removeAttribute("data-stale");
    if (statusSummary) {
      this.statusErrorLabel = null;
      this.statusSummary = statusSummary;
      this.syncCompilerPill();
    }

    const errors = diagnostics.filter((d) => d.severity === "error");
    const warnings = diagnostics.filter((d) => d.severity === "warning");
    const approxWarnings = warnings.filter((w) => w.code === "W_PREVIEW_APPROXIMATION");

    if (this.approxNoticeEl) {
      if (approxWarnings.length > 0) {
        this.approxNoticeEl.hidden = false;
        this.approxNoticeEl.textContent = `WebGL approx (${approxWarnings.length})`;
        this.approxNoticeEl.title = `WebGL preview approximates ${approxWarnings.length} Blender-only feature(s); click Export (redolt render scene.yaml) for full Cycles/EEVEE fidelity.`;
      } else {
        this.approxNoticeEl.hidden = true;
        this.approxNoticeEl.textContent = "";
      }
    }

    this.renderTabs();

    this.diagnosticsEl.innerHTML = "";
    this.diagnosticsEl.classList.remove("has-errors", "has-warnings");

    if (diagnostics.length === 0) {
      const okLine = document.createElement("div");
      okLine.className = "diag-empty";
      okLine.textContent = "✓ 0 errors, 0 warnings.";
      this.diagnosticsEl.appendChild(okLine);
      this.syncDiagnosticsTrayState();
      this.renderCodeOverlay();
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
      row.addEventListener("click", () => this.focusDiagnostic(d));

      const targetTab = this.resolveTabForFile(d.file);
      const locPrefix =
        targetTab !== this.sceneFilename ? `${this.shortLabel(targetTab)}:` : "";

      const badge = document.createElement("span");
      badge.className = "diag-code";
      badge.textContent = `${d.code} [${locPrefix}${d.line}:${d.column}]`;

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
    this.syncDiagnosticsTrayState();
    this.renderCodeOverlay();
  }

  private updateCursorInfo(): void {
    const pos = this.textarea.selectionStart ?? 0;
    const before = this.textarea.value.slice(0, pos);
    const lines = before.split("\n");
    const line = lines.length;
    const col = lines[lines.length - 1].length + 1;
    this.cursorEl.textContent = `${this.activeTabPath} · ln ${line}, col ${col} · v${this.version}`;
    this.renderCodeOverlay(line);
  }

  async buildAndDownloadZipBundle(): Promise<{
    bundle: Awaited<ReturnType<typeof buildSceneZipBlob>>["bundle"];
  }> {
    const sceneText = this.getYaml();
    if (this.activeTabPath !== this.sceneFilename) {
      this.modelBuffers.set(this.activeTabPath, this.textarea.value);
    }

    const modelBuffers: Record<string, string> = {};
    const dirtyModelPaths: string[] = [];
    for (const [relPath, baseline] of this.modelBaselines.entries()) {
      modelBuffers[relPath] = baseline;
    }
    for (const [relPath, buf] of this.modelBuffers.entries()) {
      modelBuffers[relPath] = buf;
      const baseline = this.modelBaselines.get(relPath);
      if (baseline === undefined || buf !== baseline) {
        dirtyModelPaths.push(relPath);
      }
    }

    const runBuild = () =>
      buildSceneZipBlob({
        sceneFilename: this.sceneFilename,
        sceneYaml: sceneText,
        modelBuffers,
        dirtyModelPaths,
        customModelPaths: this.customModelPaths,
        resolveModelSource: this.loadModelSource,
      });

    const { bundle, blob } = this.activity
      ? await this.activity.run("export", "Exporting ZIP…", runBuild)
      : await runBuild();

    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = bundle.zipFilename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);

    return { bundle };
  }

  async downloadBlenderExport(): Promise<void> {
    if (this.exportDoneTimer !== null) {
      clearTimeout(this.exportDoneTimer);
      this.exportDoneTimer = null;
    }
    this.exportBtn.disabled = true;
    this.exportBtn.setAttribute("aria-busy", "true");
    this.exportBtn.setAttribute("aria-label", "Export");
    this.exportBtn.classList.remove("is-done");
    this.exportBtn.innerHTML = "";
    const exportSpinner = document.createElement("span");
    exportSpinner.className = "redolt-spinner is-inline is-on-accent";
    exportSpinner.setAttribute("aria-hidden", "true");
    const exportText = document.createElement("span");
    exportText.textContent = "Exporting…";
    this.exportBtn.append(exportSpinner, exportText);

    try {
      const { bundle } = await this.buildAndDownloadZipBundle();

      const hintTextEl =
        this.exportHintEl.querySelector<HTMLElement>("#export-hint-text") ??
        this.exportHintEl;
      const issues = [...bundle.missingPaths, ...bundle.rejectedPaths];
      this.exportHintEl.classList.toggle("has-warning", issues.length > 0);
      if (issues.length > 0) {
        hintTextEl.textContent = `Downloaded ${bundle.zipFilename} (${bundle.entries.length} files). Warning: unresolved/skipped import(s): ${issues.join(", ")}`;
      } else {
        hintTextEl.textContent = `Downloaded ${bundle.zipFilename} (${bundle.entries.length} files) · Run: redolt check ${bundle.sceneFilename} && redolt render ${bundle.sceneFilename}`;
      }
      this.exportHintEl.hidden = false;

      this.exportBtn.classList.add("is-done");
      this.exportBtn.textContent = "✓ Downloaded";
      this.exportDoneTimer = setTimeout(() => {
        this.exportDoneTimer = null;
        this.exportBtn.classList.remove("is-done");
        this.exportBtn.textContent = "Export";
      }, 1800);
    } catch (error) {
      this.setStatusError("Export failed");
      this.exportBtn.classList.remove("is-done");
      this.exportBtn.textContent = "Export";
      const hintTextEl =
        this.exportHintEl.querySelector<HTMLElement>("#export-hint-text") ??
        this.exportHintEl;
      this.exportHintEl.classList.add("has-warning");
      hintTextEl.textContent = `Export failed: ${String(error)}`;
      this.exportHintEl.hidden = false;
    } finally {
      this.exportBtn.disabled = false;
      this.exportBtn.removeAttribute("aria-busy");
    }
  }

  downloadSceneYaml(): void {
    const blob = new Blob([this.getYaml()], { type: "text/yaml;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = this.sceneFilename || "scene.yaml";
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    const hintTextEl =
      this.exportHintEl.querySelector<HTMLElement>("#export-hint-text") ??
      this.exportHintEl;
    this.exportHintEl.classList.remove("has-warning");
    hintTextEl.textContent = `Downloaded ${this.sceneFilename} · Run locally with Blender: redolt render ${this.sceneFilename}`;
    this.exportHintEl.hidden = false;
  }
}
