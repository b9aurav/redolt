import type { CollectedSceneBundle } from "../export/bundle";
import {
  buildBlenderRenderGuide,
  checkVideoCaptureSupport,
  DEFAULT_PREVIEW_DURATION_SEC,
  formatPreviewCodecLabel,
  PREVIEW_CAPTURE_FPS,
  PreviewRecordingCancelledError,
  resolvePreviewDurationSec,
  startCanvasPreviewCapture,
  type MediaRecorderConstructorLike,
  type PreviewVideoCaptureController,
  type TimelineCaptureSummary,
} from "../export/preview-video";

export type ExportModalTab = "browser" | "blender";

export interface ExportModalDeps {
  getSceneFilename: () => string;
  getTimelineState: () => {
    hasCompiledScene: boolean;
    sceneName: string;
    durationSec: number;
    fps: number;
    frameStart: number;
    frameEnd: number;
    currentFrame: number;
    playing: boolean;
  };
  getCanvas: () => HTMLCanvasElement | null;
  ensureCompiled: () => Promise<boolean>;
  startPlaybackFromZero: () => { prevFrame: number; prevPlaying: boolean };
  restorePlaybackState: (prevFrame: number, prevPlaying: boolean) => void;
  downloadBundleZip: () => Promise<{ bundle: CollectedSceneBundle }>;
  recorderCtor?: MediaRecorderConstructorLike;
  triggerBlobDownload?: (blob: Blob, filename: string) => void;
  copyText?: (text: string) => Promise<void>;
  documentTarget?: Document;
}

function defaultTriggerDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function defaultCopyText(text: string): Promise<void> {
  if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.select();
  const ok = document.execCommand?.("copy") ?? false;
  ta.remove();
  if (!ok) {
    throw new Error("Clipboard access is unavailable.");
  }
}

export class ExportModalController {
  private readonly deps: ExportModalDeps;
  private readonly doc: Document;
  private readonly dialogEl: HTMLDialogElement;
  private readonly closeBtn: HTMLButtonElement;
  private readonly browserTabBtn: HTMLButtonElement;
  private readonly blenderTabBtn: HTMLButtonElement;
  private readonly browserPanel: HTMLElement;
  private readonly blenderPanel: HTMLElement;

  private readonly previewQualityNoteEl: HTMLElement;
  private readonly previewDurationEl: HTMLElement;
  private readonly previewFormatEl: HTMLElement;
  private readonly previewUnsupportedEl: HTMLElement;
  private readonly previewProgressWrap: HTMLElement;
  private readonly previewProgressBarEl: HTMLElement;
  private readonly previewProgressTextEl: HTMLElement;
  private readonly previewStatusEl: HTMLElement;
  private readonly previewDownloadBtn: HTMLButtonElement;
  private readonly previewCancelBtn: HTMLButtonElement;

  private readonly zipDownloadBtn: HTMLButtonElement;
  private readonly zipStatusEl: HTMLElement;
  private readonly prereqSummaryEl: HTMLElement;
  private readonly installCmdEl: HTMLElement;
  private readonly pathFallbackEl: HTMLElement;
  private readonly checkCmdEl: HTMLElement;
  private readonly renderCmdEl: HTMLElement;
  private readonly copyButtons: Array<{ step: "install" | "check" | "render"; btn: HTMLButtonElement }> = [];

  private activeTab: ExportModalTab = "browser";
  private recording = false;
  private downloadingZip = false;
  private activeCapture: PreviewVideoCaptureController | null = null;
  private currentGuide = buildBlenderRenderGuide("scene.yaml");
  private lastSceneKey = "";

  constructor(deps: ExportModalDeps) {
    this.deps = deps;
    this.doc = deps.documentTarget ?? document;

    const makeEl = <K extends keyof HTMLElementTagNameMap>(
      tag: K,
      opts?: { className?: string; id?: string; text?: string; attrs?: Record<string, string> },
    ): HTMLElementTagNameMap[K] => {
      const node = this.doc.createElement(tag);
      if (opts?.className) node.className = opts.className;
      if (opts?.id) node.id = opts.id;
      if (opts?.text !== undefined) node.textContent = opts.text;
      if (opts?.attrs) {
        for (const [k, v] of Object.entries(opts.attrs)) {
          node.setAttribute(k, v);
        }
      }
      return node;
    };

    const dialog = makeEl("dialog", {
      id: "export-modal",
      className: "export-modal",
      attrs: { "aria-labelledby": "export-modal-title", "aria-modal": "true" },
    });

    // Header
    const header = makeEl("div", { className: "export-modal-header" });
    const titleWrap = makeEl("div");
    const titleEl = makeEl("h2", { id: "export-modal-title", text: "Export Scene" });
    const subtitleEl = makeEl("p", {
      className: "export-modal-subtitle",
      text: "Download a quick browser WebGL preview video or export files for local Blender rendering.",
    });
    titleWrap.append(titleEl, subtitleEl);

    const closeBtn = makeEl("button", {
      className: "export-modal-close",
      text: "×",
      attrs: { type: "button", "aria-label": "Close export modal" },
    });
    closeBtn.type = "button";
    header.append(titleWrap, closeBtn);

    // Tabs
    const tabList = makeEl("div", {
      className: "export-modal-tabs",
      attrs: { role: "tablist", "aria-label": "Export options" },
    });
    const browserTabBtn = makeEl("button", {
      id: "export-tab-browser",
      className: "export-tab-btn is-active",
      text: "Quick Preview Video (Browser)",
      attrs: {
        type: "button",
        role: "tab",
        "aria-selected": "true",
        "aria-controls": "export-panel-browser",
      },
    });
    browserTabBtn.type = "button";
    const blenderTabBtn = makeEl("button", {
      id: "export-tab-blender",
      className: "export-tab-btn",
      text: "High-Quality Render (Blender)",
      attrs: {
        type: "button",
        role: "tab",
        "aria-selected": "false",
        "aria-controls": "export-panel-blender",
      },
    });
    blenderTabBtn.type = "button";
    tabList.append(browserTabBtn, blenderTabBtn);

    // Option A: Quick Preview Video (Browser)
    const browserPanel = makeEl("section", {
      id: "export-panel-browser",
      className: "export-panel",
      attrs: { role: "tabpanel", "aria-labelledby": "export-tab-browser" },
    });
    const previewQualityNoteEl = makeEl("p", { className: "export-note" });

    const metaGrid = makeEl("div", { className: "export-meta-grid" });
    const durItem = makeEl("div", { className: "export-meta-item" });
    const durLabel = makeEl("span", { className: "export-meta-label", text: "Duration" });
    const previewDurationEl = makeEl("span", { className: "export-meta-value" });
    durItem.append(durLabel, previewDurationEl);

    const fmtItem = makeEl("div", { className: "export-meta-item" });
    const fmtLabel = makeEl("span", { className: "export-meta-label", text: "Codec / File" });
    const previewFormatEl = makeEl("span", { className: "export-meta-value" });
    fmtItem.append(fmtLabel, previewFormatEl);
    metaGrid.append(durItem, fmtItem);

    const previewUnsupportedEl = makeEl("div", { className: "export-warning-box" });
    previewUnsupportedEl.hidden = true;

    const previewProgressWrap = makeEl("div", {
      className: "export-progress-wrap",
      attrs: { "aria-live": "polite" },
    });
    previewProgressWrap.hidden = true;
    const progressTrack = makeEl("div", { className: "export-progress-track" });
    const previewProgressBarEl = makeEl("div", { className: "export-progress-fill" });
    previewProgressBarEl.style.width = "0%";
    progressTrack.append(previewProgressBarEl);
    const previewProgressTextEl = makeEl("div", { className: "export-progress-text" });
    previewProgressWrap.append(progressTrack, previewProgressTextEl);

    const previewStatusEl = makeEl("div", {
      className: "export-status-line",
      attrs: { "aria-live": "polite" },
    });
    previewStatusEl.hidden = true;

    const actionsRow = makeEl("div", { className: "export-actions-row" });
    const previewDownloadBtn = makeEl("button", {
      className: "btn-accent export-primary-btn",
      text: "Download Preview Video",
      attrs: { type: "button" },
    });
    previewDownloadBtn.type = "button";
    const previewCancelBtn = makeEl("button", {
      className: "btn-ghost export-cancel-rec-btn",
      text: "Cancel",
      attrs: { type: "button" },
    });
    previewCancelBtn.type = "button";
    previewCancelBtn.hidden = true;
    actionsRow.append(previewDownloadBtn, previewCancelBtn);

    browserPanel.append(
      previewQualityNoteEl,
      metaGrid,
      previewUnsupportedEl,
      previewProgressWrap,
      previewStatusEl,
      actionsRow,
    );

    // Option B: High-Quality Render (Blender)
    const blenderPanel = makeEl("section", {
      id: "export-panel-blender",
      className: "export-panel",
      attrs: { role: "tabpanel", "aria-labelledby": "export-tab-blender" },
    });
    blenderPanel.hidden = true;

    const blenderNote = makeEl("p", {
      className: "export-note",
      text: "Local Blender rendering produces higher-resolution, full-lighting output (raytraced/area shadows, glass transmission, and post-processing) compared to the browser WebGL preview.",
    });
    const bundleBar = makeEl("div", { className: "export-bundle-bar" });
    const zipDownloadBtn = makeEl("button", {
      className: "btn-accent export-primary-btn",
      text: "Download YAML Bundle (.zip)",
      attrs: { type: "button" },
    });
    zipDownloadBtn.type = "button";
    const zipStatusEl = makeEl("span", {
      className: "export-status-inline",
      attrs: { "aria-live": "polite" },
    });
    zipStatusEl.hidden = true;
    bundleBar.append(zipDownloadBtn, zipStatusEl);

    const stepsList = makeEl("ol", { className: "export-steps" });

    const makeStepCard = (
      stepKey: "install" | "check" | "render",
      title: string,
      includeDesc: boolean,
    ) => {
      const card = makeEl("li", { className: "export-step-card" });
      const head = makeEl("div", { className: "export-step-head" });
      const titleSpan = makeEl("span", { className: "export-step-title", text: title });
      const copyBtn = makeEl("button", {
        className: "btn-ghost btn-sm export-copy-btn",
        text: "Copy",
        attrs: { type: "button", "data-copy-step": stepKey },
      });
      copyBtn.type = "button";
      this.copyButtons.push({ step: stepKey, btn: copyBtn });
      head.append(titleSpan, copyBtn);
      card.append(head);

      const descEl = includeDesc ? makeEl("p", { className: "export-step-desc" }) : null;
      if (descEl) card.append(descEl);
      const codeEl = makeEl("pre", { className: "export-code" });
      card.append(codeEl);
      const hintEl = includeDesc ? makeEl("p", { className: "export-step-hint" }) : null;
      if (hintEl) card.append(hintEl);
      stepsList.append(card);
      return { descEl, codeEl, hintEl };
    };

    const step1 = makeStepCard("install", "1. Prerequisites & One-Time Setup", true);
    const step2 = makeStepCard(
      "check",
      "2. Unzip the Bundle & Validate the Scene",
      false,
    );
    const step3 = makeStepCard(
      "render",
      "3. Render High-Quality Video (in the unzipped bundle folder)",
      false,
    );

    blenderPanel.append(blenderNote, bundleBar, stepsList);

    dialog.append(header, tabList, browserPanel, blenderPanel);
    this.doc.body.appendChild(dialog);

    this.dialogEl = dialog;
    this.closeBtn = closeBtn;
    this.browserTabBtn = browserTabBtn;
    this.blenderTabBtn = blenderTabBtn;
    this.browserPanel = browserPanel;
    this.blenderPanel = blenderPanel;

    this.previewQualityNoteEl = previewQualityNoteEl;
    this.previewDurationEl = previewDurationEl;
    this.previewFormatEl = previewFormatEl;
    this.previewUnsupportedEl = previewUnsupportedEl;
    this.previewProgressWrap = previewProgressWrap;
    this.previewProgressBarEl = previewProgressBarEl;
    this.previewProgressTextEl = previewProgressTextEl;
    this.previewStatusEl = previewStatusEl;
    this.previewDownloadBtn = previewDownloadBtn;
    this.previewCancelBtn = previewCancelBtn;

    this.zipDownloadBtn = zipDownloadBtn;
    this.zipStatusEl = zipStatusEl;
    this.prereqSummaryEl = step1.descEl!;
    this.installCmdEl = step1.codeEl;
    this.pathFallbackEl = step1.hintEl!;
    this.checkCmdEl = step2.codeEl;
    this.renderCmdEl = step3.codeEl;

    this.bindEvents();
  }

  private bindEvents(): void {
    this.closeBtn.addEventListener("click", () => {
      if (!this.recording) this.close();
    });

    this.dialogEl.addEventListener("cancel", (event) => {
      if (this.recording) {
        event.preventDefault();
      } else {
        this.close();
      }
    });

    this.dialogEl.addEventListener("click", (event) => {
      if (event.target === this.dialogEl && !this.recording) {
        this.close();
      }
    });

    this.browserTabBtn.addEventListener("click", () => {
      if (!this.recording) this.setTab("browser");
    });

    this.blenderTabBtn.addEventListener("click", () => {
      if (!this.recording) this.setTab("blender");
    });

    this.previewDownloadBtn.addEventListener("click", () => {
      void this.handleStartPreviewCapture();
    });

    this.previewCancelBtn.addEventListener("click", () => {
      this.activeCapture?.cancel();
    });

    this.zipDownloadBtn.addEventListener("click", () => {
      void this.handleDownloadBundleZip();
    });

    for (const { step, btn } of this.copyButtons) {
      btn.addEventListener("click", () => {
        const text =
          step === "install"
            ? this.currentGuide.installCommand
            : step === "check"
              ? this.currentGuide.validateCommand
              : this.currentGuide.renderCommand;
        if (!text) return;
        const copy = this.deps.copyText ?? defaultCopyText;
        void copy(text)
          .then(() => {
            btn.textContent = "Copied!";
            btn.classList.add("is-copied");
            setTimeout(() => {
              btn.textContent = "Copy";
              btn.classList.remove("is-copied");
            }, 1500);
          })
          .catch(() => {
            btn.textContent = "Copy failed";
            setTimeout(() => {
              btn.textContent = "Copy";
            }, 1500);
          });
      });
    }
  }

  getElement(): HTMLDialogElement {
    return this.dialogEl;
  }

  getControls() {
    return {
      closeBtn: this.closeBtn,
      browserTabBtn: this.browserTabBtn,
      blenderTabBtn: this.blenderTabBtn,
      browserPanel: this.browserPanel,
      blenderPanel: this.blenderPanel,
      previewDurationEl: this.previewDurationEl,
      previewFormatEl: this.previewFormatEl,
      previewUnsupportedEl: this.previewUnsupportedEl,
      previewProgressWrap: this.previewProgressWrap,
      previewProgressTextEl: this.previewProgressTextEl,
      previewStatusEl: this.previewStatusEl,
      previewDownloadBtn: this.previewDownloadBtn,
      previewCancelBtn: this.previewCancelBtn,
      zipDownloadBtn: this.zipDownloadBtn,
      zipStatusEl: this.zipStatusEl,
      installCmdEl: this.installCmdEl,
      checkCmdEl: this.checkCmdEl,
      renderCmdEl: this.renderCmdEl,
      copyButtons: this.copyButtons,
    };
  }

  isOpen(): boolean {
    return this.dialogEl.hasAttribute("open");
  }

  isRecording(): boolean {
    return this.recording;
  }

  setTab(tab: ExportModalTab): void {
    this.activeTab = tab;
    const isBrowser = tab === "browser";
    this.browserTabBtn.classList.toggle("is-active", isBrowser);
    this.blenderTabBtn.classList.toggle("is-active", !isBrowser);
    this.browserTabBtn.setAttribute("aria-selected", isBrowser ? "true" : "false");
    this.blenderTabBtn.setAttribute("aria-selected", !isBrowser ? "true" : "false");
    this.browserPanel.hidden = !isBrowser;
    this.blenderPanel.hidden = isBrowser;
  }

  refreshContent(): void {
    const timeline = this.deps.getTimelineState();
    const sceneFilename = this.deps.getSceneFilename() || "scene.yaml";
    const sceneKey = `${sceneFilename}::${timeline.sceneName}`;
    if (this.lastSceneKey && this.lastSceneKey !== sceneKey && !this.recording) {
      this.clearStatus();
    }
    this.lastSceneKey = sceneKey;

    const { durationSec, hasTimelineDuration } = resolvePreviewDurationSec(timeline);
    const canvas = this.deps.getCanvas();
    const width = canvas?.width || canvas?.clientWidth || 0;
    const height = canvas?.height || canvas?.clientHeight || 0;
    const resText = width > 0 && height > 0 ? `${width}x${height}` : "current viewport resolution";

    this.previewQualityNoteEl.textContent =
      `Captures a fast client-side WebGL preview directly from your browser viewport (${PREVIEW_CAPTURE_FPS} fps, ${resText}), suitable for quick sharing with zero server upload.`;

    this.previewDurationEl.textContent = hasTimelineDuration
      ? `${durationSec.toFixed(1)}s (from scene timeline)`
      : `${DEFAULT_PREVIEW_DURATION_SEC.toFixed(1)}s (default static preview)`;

    const support = checkVideoCaptureSupport(canvas, this.deps.recorderCtor);
    if (support.supported) {
      this.previewFormatEl.textContent = formatPreviewCodecLabel(support.mimeType);
      this.previewUnsupportedEl.hidden = true;
      this.previewDownloadBtn.disabled = this.recording;
    } else {
      this.previewFormatEl.textContent = "Unsupported in this browser";
      this.previewUnsupportedEl.textContent = support.reason;
      this.previewUnsupportedEl.hidden = false;
      this.previewDownloadBtn.disabled = true;
    }

    this.currentGuide = buildBlenderRenderGuide(sceneFilename);
    this.prereqSummaryEl.textContent = this.currentGuide.prerequisitesSummary;
    this.installCmdEl.textContent = this.currentGuide.installCommand;
    this.pathFallbackEl.textContent = this.currentGuide.pathFallbackNote;
    this.checkCmdEl.textContent = this.currentGuide.validateCommand;
    this.renderCmdEl.textContent = this.currentGuide.renderCommand;
  }

  clearStatus(): void {
    if (this.recording) return;
    this.previewStatusEl.textContent = "";
    delete this.previewStatusEl.dataset.tone;
    this.previewStatusEl.hidden = true;

    this.zipStatusEl.textContent = "";
    delete this.zipStatusEl.dataset.tone;
    this.zipStatusEl.hidden = true;
  }

  open(tab?: ExportModalTab): void {
    if (tab) this.setTab(tab);
    this.clearStatus();
    this.refreshContent();
    if (!this.isOpen()) {
      if (typeof this.dialogEl.showModal === "function") {
        this.dialogEl.showModal();
      } else {
        this.dialogEl.setAttribute("open", "");
      }
    }
  }

  close(): void {
    if (this.recording) return;
    this.clearStatus();
    if (typeof this.dialogEl.close === "function" && this.dialogEl.hasAttribute("open")) {
      this.dialogEl.close();
    } else {
      this.dialogEl.removeAttribute("open");
    }
  }

  private setRecordingUi(active: boolean): void {
    this.recording = active;
    this.dialogEl.classList.toggle("is-recording", active);
    this.closeBtn.disabled = active;
    this.browserTabBtn.disabled = active;
    this.blenderTabBtn.disabled = active;
    this.zipDownloadBtn.disabled = active || this.downloadingZip;
    this.previewDownloadBtn.disabled = active;
    this.previewCancelBtn.hidden = !active;
    this.previewProgressWrap.hidden = !active;
    if (!active) {
      this.previewProgressBarEl.style.width = "0%";
      this.previewProgressTextEl.textContent = "";
    }
  }

  private setPreviewStatus(message: string, tone: "ok" | "warn" | "err" = "ok"): void {
    this.previewStatusEl.textContent = message;
    this.previewStatusEl.dataset.tone = tone;
    this.previewStatusEl.hidden = !message;
  }

  private async handleStartPreviewCapture(): Promise<void> {
    if (this.recording) return;
    this.setPreviewStatus("");
    this.previewDownloadBtn.disabled = true;

    const compiledOk = await this.deps.ensureCompiled();
    this.refreshContent();
    if (!compiledOk) {
      this.setPreviewStatus("Fix scene compile errors before recording a preview video.", "err");
      this.refreshContent();
      return;
    }

    const canvas = this.deps.getCanvas();
    const support = checkVideoCaptureSupport(canvas, this.deps.recorderCtor);
    if (!canvas || !support.supported) {
      this.refreshContent();
      return;
    }

    const timeline: TimelineCaptureSummary = (() => {
      const state = this.deps.getTimelineState();
      const dur = resolvePreviewDurationSec(state);
      return {
        hasCompiledScene: state.hasCompiledScene,
        sceneName: state.sceneName,
        durationSec: dur.durationSec,
        hasTimelineDuration: dur.hasTimelineDuration,
        fps: state.fps,
        frameStart: state.frameStart,
        frameEnd: state.frameEnd,
      };
    })();

    const { prevFrame, prevPlaying } = this.deps.startPlaybackFromZero();
    this.setRecordingUi(true);

    try {
      const capture = startCanvasPreviewCapture({
        canvas,
        sceneName: this.deps.getSceneFilename() || timeline.sceneName,
        durationSec: timeline.durationSec,
        fps: PREVIEW_CAPTURE_FPS,
        recorderCtor: this.deps.recorderCtor,
        onProgress: (elapsedSec, totalSec) => {
          const pct = totalSec > 0 ? Math.min(100, Math.round((elapsedSec / totalSec) * 100)) : 0;
          this.previewProgressBarEl.style.width = `${pct}%`;
          this.previewProgressTextEl.textContent = `Recording ${elapsedSec.toFixed(1)}s / ${totalSec.toFixed(1)}s...`;
        },
      });
      this.activeCapture = capture;
      const result = await capture.promise;
      const download = this.deps.triggerBlobDownload ?? defaultTriggerDownload;
      download(result.blob, result.filename);
      const codecLabel = formatPreviewCodecLabel(result.mimeType);
      this.setPreviewStatus(
        `Saved ${result.filename} (${result.durationSec.toFixed(1)}s, ${codecLabel}).`,
        "ok",
      );
    } catch (error) {
      if (error instanceof PreviewRecordingCancelledError) {
        this.setPreviewStatus("Recording cancelled.", "warn");
      } else {
        this.setPreviewStatus(error instanceof Error ? error.message : String(error), "err");
      }
    } finally {
      this.activeCapture = null;
      this.deps.restorePlaybackState(prevFrame, prevPlaying);
      this.setRecordingUi(false);
      this.refreshContent();
    }
  }

  private async handleDownloadBundleZip(): Promise<void> {
    if (this.recording || this.downloadingZip) return;
    this.downloadingZip = true;
    this.zipDownloadBtn.disabled = true;
    this.zipStatusEl.hidden = false;
    this.zipStatusEl.dataset.tone = "info";
    this.zipStatusEl.textContent = "Building ZIP bundle...";
    try {
      const { bundle } = await this.deps.downloadBundleZip();
      const issues = [...bundle.missingPaths, ...bundle.rejectedPaths];
      if (issues.length > 0) {
        this.zipStatusEl.dataset.tone = "warn";
        this.zipStatusEl.textContent = `Downloaded ${bundle.zipFilename} (${bundle.entries.length} files). Skipped: ${issues.join(", ")}`;
      } else {
        this.zipStatusEl.dataset.tone = "ok";
        this.zipStatusEl.textContent = `Downloaded ${bundle.zipFilename} (${bundle.entries.length} files)`;
      }
    } catch (error) {
      this.zipStatusEl.dataset.tone = "err";
      this.zipStatusEl.textContent = `Export failed: ${error instanceof Error ? error.message : String(error)}`;
    } finally {
      this.downloadingZip = false;
      this.zipDownloadBtn.disabled = this.recording;
    }
  }

  dispose(): void {
    this.activeCapture?.cancel();
    this.dialogEl.remove();
  }
}
