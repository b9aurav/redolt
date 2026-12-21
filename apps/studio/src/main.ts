import "./styles.css";
import {
  BUNDLED_EXAMPLES,
  bindStudioActions,
  type ActionDefinition,
  type ModelCatalogEntry,
} from "./actions/site-actions";
import {
  STUDIO_SYNC_CHANNEL,
} from "./bridge/update-window";
import { loadBundledModelSource, loadFallbackModelCatalog } from "./catalog/models";
import { StudioTransport } from "./transport/studio-transport";
import { AgentReplayPanel } from "./ui/agent-panel";
import { BenchPanel } from "./ui/bench-panel";
import { StudioEditor } from "./ui/editor";
import { CameraViewPreset, StudioViewport } from "./ui/viewport";
import { validateYamlLimits } from "./worker/limits";

interface ActionItem {
  action: string;
  origin: string;
  effect: string;
  arguments: Record<string, unknown>;
}

interface DialogCopy {
  title: string;
  sentence: string;
  confirm: string;
  decline: string;
}

interface DialogContent extends DialogCopy {
  details: Record<string, string>;
  refusal?: string;
  exact: string;
}

interface RuntimeEngine {
  mockLLM?: boolean;
  publisherFundedLLM?: boolean;
  byokKey?: string;
  onActionConfirm: (items: ActionItem[]) => Promise<boolean>;
  onConsent: (info: unknown) => Promise<unknown>;
}

const DIALOGS: Record<string, DialogCopy> = {
  update_scene_yaml: {
    title: "Apply scene YAML update?",
    sentence: "This will validate, compile, and replace the current YAML text in Redolt Studio.",
    confirm: "Apply YAML update",
    decline: "Keep current YAML",
  },
  update_model_yaml: {
    title: "Apply model YAML update?",
    sentence: "This will validate, compile, and update the model tab in Redolt Studio.",
    confirm: "Apply model update",
    decline: "Keep current model",
  },
  load_example_scene: {
    title: "Load bundled example scene?",
    sentence: "This will replace your current editor YAML and compile the selected example into the 3D viewport.",
    confirm: "Load example scene",
    decline: "Keep current scene",
  },
};

const GREETING =
  "I can inspect or validate Redolt YAML with the client-side Pyodide Stage 1 compiler, list bundled parametric models, frame the 3D camera, and apply confirmed YAML or example scene updates.";

function reviewDetails(action: string, args: Record<string, unknown>): Record<string, string> & { refusal?: string } {
  if (action === "update_scene_yaml") {
    const yaml = typeof args.yaml === "string" ? args.yaml : "";
    const limit = validateYamlLimits(yaml);
    if (!limit.ok) {
      return { refusal: limit.detail ?? limit.message ?? "YAML payload exceeds Studio limits." };
    }
    const details: Record<string, string> = {
      "Payload size": `${limit.bytes} bytes (${limit.lines} lines)`,
      "YAML content": yaml,
    };
    if (typeof args.summary === "string" && args.summary.trim()) {
      details["Summary"] = args.summary.trim();
    }
    return details;
  }
  if (action === "update_model_yaml") {
    const rawPath = typeof args.path === "string" && args.path.trim() ? args.path.trim() : "<unspecified>";
    const yaml = typeof args.yaml === "string" ? args.yaml : "";
    const limit = validateYamlLimits(yaml);
    if (!limit.ok) {
      return { refusal: limit.detail ?? limit.message ?? "Model YAML payload exceeds Studio limits." };
    }
    const details: Record<string, string> = {
      "Model file": rawPath,
      "Payload size": `${limit.bytes} bytes (${limit.lines} lines)`,
      "Model YAML content": yaml,
    };
    if (typeof args.summary === "string" && args.summary.trim()) {
      details["Summary"] = args.summary.trim();
    }
    return details;
  }
  if (action === "load_example_scene") {
    const example = typeof args.example === "string" ? args.example : "";
    if (!example) {
      return { refusal: "Example name is required." };
    }
    return {
      Example: example,
      Effect: "Replaces current editor YAML and compiles example into viewport",
    };
  }
  return {};
}

function openConfirmationDialog(content: DialogContent): Promise<boolean> {
  return new Promise((resolve) => {
    const dialog = document.createElement("dialog");
    dialog.className = "assistant-review";
    dialog.setAttribute("aria-labelledby", "assistant-review-title");

    const heading = document.createElement("h2");
    heading.id = "assistant-review-title";
    heading.textContent = content.title;
    heading.tabIndex = -1;
    heading.autofocus = true;

    const sentence = document.createElement("p");
    sentence.textContent = content.sentence;
    dialog.append(heading, sentence);

    const exact = document.createElement("details");
    const exactLabel = document.createElement("summary");
    exactLabel.textContent = "Technical details";
    const exactText = document.createElement("pre");
    exactText.textContent = content.exact;
    exact.append(exactLabel, exactText);

    const entries = Object.entries(content.details);
    if (entries.length > 0) {
      const list = document.createElement("dl");
      for (const [label, value] of entries) {
        const dt = document.createElement("dt");
        dt.textContent = label;
        const dd = document.createElement("dd");
        dd.textContent = value;
        list.append(dt, dd);
      }
      dialog.append(list);
    } else {
      exact.open = true;
    }

    const confirmBtn = document.createElement("button");
    confirmBtn.type = "button";
    confirmBtn.textContent = content.confirm;
    confirmBtn.addEventListener("click", () => dialog.close("confirm"));

    const declineBtn = document.createElement("button");
    declineBtn.type = "button";
    declineBtn.className = "assistant-decline";
    declineBtn.textContent = content.decline;
    declineBtn.addEventListener("click", () => dialog.close("decline"));

    dialog.addEventListener("close", () => {
      const confirmed = dialog.returnValue === "confirm";
      dialog.remove();
      resolve(confirmed);
    });

    dialog.append(exact, confirmBtn, declineBtn);
    document.body.append(dialog);
    dialog.showModal();
  });
}

function confirmStudioAction(action: string, args: Record<string, unknown>): Promise<boolean> {
  const details = reviewDetails(action, args);
  if (details.refusal) {
    throw new Error(details.refusal);
  }
  const baseCopy = DIALOGS[action] ?? {
    title: `Confirm ${action}?`,
    sentence: "Confirm this scene mutation before applying it.",
    confirm: "Confirm",
    decline: "Decline",
  };
  const copy =
    action === "update_model_yaml" && details["Model file"]
      ? {
          ...baseCopy,
          title: `Apply model YAML update to ${details["Model file"]}?`,
        }
      : baseCopy;
  return openConfirmationDialog({
    ...copy,
    details,
    exact: `${action} on ${window.location.origin} (irreversible)\n${JSON.stringify(args, null, 2)}`,
  });
}

function keepFocusInChat(): void {
  if (document.activeElement === document.body || document.activeElement === null) {
    document.querySelector<HTMLElement>("#ns-input")?.focus();
  }
}

function needsByokKey(engine: RuntimeEngine): boolean {
  return !engine.mockLLM && !engine.publisherFundedLLM && (!engine.byokKey || engine.byokKey === "demo");
}

async function bootAssistant(siteBase: string): Promise<void> {
  const statusEl = document.querySelector<HTMLElement>("#assistant-status");
  try {
    const runtimeIndexUrl = new URL("runtime/index.js", siteBase).href;
    const runtimeMod = (await import(/* @vite-ignore */ runtimeIndexUrl)) as {
      boot: (selector: string, opts: { originUrl: string; sandboxWorkerUrl: string }) => Promise<{ engine: RuntimeEngine }>;
    };
    const booted = await runtimeMod.boot("#agent-app", {
      originUrl: siteBase,
      sandboxWorkerUrl: new URL("runtime/sandbox-worker.js", siteBase).href,
    });
    const engine = booted.engine;
    const defaultReview = engine.onActionConfirm;
    const defaultConsent = engine.onConsent;

    engine.onActionConfirm = async (items: ActionItem[]) => {
      const pageOrigin = new URL(document.URL).origin;
      if (items.length > 1) {
        for (const item of items) {
          if (item.origin === pageOrigin && Object.hasOwn(DIALOGS, item.action)) {
            throw new Error(
              `Nothing ran. "${DIALOGS[item.action].confirm}" requires its own confirmation.`,
            );
          }
        }
      }
      let confirmed = false;
      const own = items.length === 1 && items[0].origin === pageOrigin;
      if (own && Object.hasOwn(DIALOGS, items[0].action)) {
        const item = items[0];
        confirmed = await confirmStudioAction(item.action, item.arguments || {});
      } else {
        confirmed = await defaultReview(items);
      }
      keepFocusInChat();
      return confirmed;
    };

    engine.onConsent = async (info: unknown) => {
      const decision = await defaultConsent(info);
      keepFocusInChat();
      return decision;
    };

    const needsKey = needsByokKey(engine);
    if (statusEl) {
      if (needsKey) {
        statusEl.textContent = "Add your API key in ⚙ AI model settings, or open Replays ▾.";
        statusEl.classList.remove("is-connected");
      } else {
        statusEl.textContent = "Assistant connected.";
        statusEl.classList.add("is-connected");
      }
    }
    if (!needsKey) {
      const first = document.querySelector("#ns-msgs .ns-msg.bot");
      if (first) {
        first.textContent = GREETING;
      }
    }
  } catch (error) {
    if (statusEl) {
      statusEl.textContent =
        "The assistant could not load. You can still use the editor, Pyodide compiler, and viewport directly.";
    }
    console.error("Assistant startup failed", error);
  }
}

async function main(): Promise<void> {
  const siteBase = new URL(import.meta.env.BASE_URL, window.location.origin).href;

  const transport = new StudioTransport({ baseUrl: siteBase });

  const viewport = new StudioViewport({
    container: document.getElementById("viewport-wrap")!,
    baseUrl: siteBase,
    statusEl: document.getElementById("viewport-status"),
    frameLabelEl: document.getElementById("frame-label"),
    playBtnEl: document.getElementById("play-btn") as HTMLButtonElement,
    scrubEl: document.getElementById("frame-scrub") as HTMLInputElement,
    modeBtnEl: document.getElementById("mode-btn") as HTMLButtonElement,
  });

  let runCheckNow: () => Promise<void> = async () => {};
  let runCompileNow: () => Promise<void> = async () => {};

  const editor = new StudioEditor({
    textarea: document.getElementById("yaml-editor") as HTMLTextAreaElement,
    compilerStatusEl: document.getElementById("compiler-status")!,
    diagnosticsEl: document.getElementById("diagnostics-panel")!,
    cursorEl: document.getElementById("editor-cursor")!,
    exportBtn: document.getElementById("export-blender-btn") as HTMLButtonElement,
    exportHintEl: document.getElementById("export-hint")!,
    approxNoticeEl: document.getElementById("approx-notice"),
    checkBtn: document.getElementById("check-btn") as HTMLButtonElement,
    compileBtn: document.getElementById("compile-btn") as HTMLButtonElement,
    tabsEl: document.getElementById("editor-tabs"),
    resetFileBtn: document.getElementById("reset-file-btn") as HTMLButtonElement,
    problemsToggleBtn: document.getElementById("problems-toggle") as HTMLButtonElement,
    loadModelSource: (relPath) => loadBundledModelSource(siteBase, relPath),
    onCheck: () => void runCheckNow(),
    onCompile: () => void runCompileNow(),
  });

  transport.onStateChange((state, detail) => {
    editor.setCompilerState(state, detail);
  });

  runCheckNow = async () => {
    const modelOverrides = editor.getModelOverrides();
    const res = await transport.check(editor.getYaml(), {
      verifyGeometry: false,
      fileLabel: editor.getFilename(),
      caller: "local",
      modelOverrides,
    });
    if (res.ok) {
      editor.setDiagnostics(res.diagnostics, `Ready · checked in ${res.elapsedMs ?? 0} ms`);
    } else if (res.diagnostics.length > 0) {
      editor.setDiagnostics(res.diagnostics);
    }
  };

  runCompileNow = async () => {
    const yaml = editor.getYaml();
    const modelOverrides = editor.getModelOverrides();
    const res = await transport.compile(yaml, {
      fileLabel: editor.getFilename(),
      caller: "local",
      modelOverrides,
    });
    if (res.ok && res.ir && res.meshes) {
      await viewport.loadCompiledScene(
        editor.getFilename().replace(/\.ya?ml$/i, ""),
        res.ir,
        res.meshes,
      );
      editor.setDiagnostics(res.diagnostics, `Ready · compiled in ${res.elapsedMs ?? 0} ms`);
    } else if (res.diagnostics.length > 0) {
      editor.setDiagnostics(res.diagnostics);
    }
  };

  // Debounced live check when user edits YAML while compiler is READY
  let editTimer: ReturnType<typeof setTimeout> | null = null;
  editor.onEdit(() => {
    if (transport.getState() !== "READY") return;
    if (editTimer !== null) clearTimeout(editTimer);
    editTimer = setTimeout(() => {
      if (transport.getState() === "READY") {
        void runCheckNow();
      }
    }, 550);
  });

  document.querySelectorAll<HTMLButtonElement>("[data-cam-preset]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const preset = btn.dataset.camPreset as CameraViewPreset;
      if (preset) {
        viewport.setCameraView(preset);
      }
    });
  });

  const fallbackModels: ModelCatalogEntry[] = [];
  const actionDefs = bindStudioActions({
    editor,
    viewport,
    transport,
    baseUrl: siteBase,
    fallbackModels,
  });
  const actionsByName = new Map<string, ActionDefinition>(
    actionDefs.map((def) => [def.name, def]),
  );

  // Wire example loader button
  const exampleSelect = document.getElementById("example-select") as HTMLSelectElement;
  const loadExampleBtn = document.getElementById("load-example-btn") as HTMLButtonElement;
  loadExampleBtn.addEventListener("click", async () => {
    const key = exampleSelect.value;
    if (!Object.hasOwn(BUNDLED_EXAMPLES, key)) return;
    const loadAction = actionsByName.get("load_example_scene");
    if (!loadAction) return;
    await loadAction.execute({ example: key }, { callerOrigin: "local" });
  });

  // Mount Scripted Replay (real validator) & Benchmark Evidence drawer
  const replayMount = document.getElementById("replay-mount");
  if (replayMount) {
    new AgentReplayPanel({
      container: replayMount,
      depsFactory: ({ onLog, onStatus }) => ({
        transport,
        editor,
        actionsByName,
        confirmIrreversible: confirmStudioAction,
        onLog,
        onStatus,
      }),
    });
  }

  const benchMount = document.getElementById("bench-mount");
  if (benchMount) {
    new BenchPanel({
      container: benchMount,
      baseUrl: siteBase,
    });
  }

  // Wire Swiss-grid chrome controls (badge collapse, toast dismiss, Replays popover, Benchmarks drawer, splitter)
  const vpStatusBtn = document.getElementById("viewport-status");
  vpStatusBtn?.addEventListener("click", () => {
    vpStatusBtn.classList.toggle("is-compact");
  });

  document.getElementById("export-hint-close")?.addEventListener("click", () => {
    document.getElementById("export-hint")?.setAttribute("hidden", "");
  });

  const replaysPopover = document.getElementById("replays-popover") as HTMLDetailsElement | null;
  const benchToggle = document.getElementById("benchmarks-toggle") as HTMLButtonElement | null;
  const benchDrawer = document.getElementById("benchmarks-drawer") as HTMLElement | null;
  const benchCloseBtn = document.getElementById("bench-close-btn") as HTMLButtonElement | null;

  const setBenchOpen = (open: boolean) => {
    if (!benchDrawer || !benchToggle) return;
    benchDrawer.hidden = !open;
    benchToggle.setAttribute("aria-expanded", open ? "true" : "false");
  };
  benchToggle?.addEventListener("click", () => {
    if (replaysPopover) replaysPopover.open = false;
    setBenchOpen(Boolean(benchDrawer?.hidden));
  });
  benchCloseBtn?.addEventListener("click", () => setBenchOpen(false));

  const workspaceEl = document.getElementById("workspace");
  const splitterEl = document.getElementById("workspace-splitter");
  if (workspaceEl && splitterEl) {
    let dragging = false;
    const updateSplit = (clientX: number) => {
      const rect = workspaceEl.getBoundingClientRect();
      if (rect.width <= 0) return;
      const rightPx = Math.max(360, Math.min(rect.width - 420, rect.right - clientX));
      const leftPx = Math.max(420, rect.width - rightPx - 5);
      workspaceEl.style.setProperty("--left-col", `${leftPx}px`);
      workspaceEl.style.setProperty("--right-col", `${rightPx}px`);
    };
    splitterEl.addEventListener("pointerdown", (event) => {
      dragging = true;
      splitterEl.classList.add("dragging");
      document.body.style.cursor = "col-resize";
      try {
        splitterEl.setPointerCapture(event.pointerId);
      } catch {
        // Ignore pointer capture errors
      }
      event.preventDefault();
    });
    splitterEl.addEventListener("pointermove", (event) => {
      if (dragging) updateSplit(event.clientX);
    });
    const stopDrag = () => {
      if (!dragging) return;
      dragging = false;
      splitterEl.classList.remove("dragging");
      document.body.style.cursor = "";
    };
    splitterEl.addEventListener("pointerup", stopDrag);
    splitterEl.addEventListener("pointercancel", stopDrag);
  }

  // Mount Open Agentic Web assistant first so #ns-key/#ns-input/#ns-send exist
  // before preload meshes and Pyodide worker downloads compete for connections.
  await bootAssistant(siteBase);

  // Sync top-bar Model pill with runtime badge & delegate clicks/dismissal to runtime disclosure
  const topbarModelBtn = document.getElementById("topbar-model-btn");
  const topbarModelLabel = document.getElementById("topbar-model-label");
  const agentAppEl = document.getElementById("agent-app");
  const devCloseBtn = document.getElementById("studio-dev-close") as HTMLButtonElement | null;
  const settingsDisclosure = agentAppEl?.querySelector<HTMLDetailsElement>("details.ns-settings") ?? null;
  const settingsSummary = settingsDisclosure?.querySelector<HTMLElement>(":scope > summary") ?? null;

  const getDevToggle = () => agentAppEl?.querySelector<HTMLButtonElement>("#ns-devtoggle") ?? null;
  const getDevPanel = () => agentAppEl?.querySelector<HTMLElement>(".ns-dev") ?? null;
  const isDevOpen = () => agentAppEl?.dataset.dev === "true";

  const syncTopbarModel = () => {
    if (devCloseBtn) {
      devCloseBtn.hidden = !isDevOpen();
    }
    const badge = agentAppEl?.querySelector<HTMLElement>(".ns-llmbadge");
    if (!badge || !topbarModelBtn || !topbarModelLabel) return;
    const raw = (badge.textContent || "").trim();
    topbarModelBtn.classList.remove("is-ok", "is-warn", "is-err");
    if (badge.classList.contains("real")) {
      topbarModelBtn.classList.add("is-ok");
      topbarModelLabel.textContent = "Model · ready";
    } else if (badge.classList.contains("pending")) {
      topbarModelBtn.classList.add("is-warn");
      topbarModelLabel.textContent = "Model · configured";
    } else if (badge.classList.contains("error") || badge.classList.contains("mock")) {
      topbarModelBtn.classList.add("is-err");
      topbarModelLabel.textContent = badge.classList.contains("mock") ? "Model · mock" : "Model · key needed";
    } else {
      topbarModelLabel.textContent = raw || "Model · setup";
    }
    topbarModelBtn.title = raw ? `${raw} (click to open AI model settings)` : "Open AI model settings";
  };

  if (agentAppEl) {
    syncTopbarModel();
    const obs = new MutationObserver(() => syncTopbarModel());
    obs.observe(agentAppEl, { subtree: true, childList: true, characterData: true, attributes: true });
  }

  devCloseBtn?.addEventListener("click", () => {
    if (isDevOpen()) {
      getDevToggle()?.click();
    }
  });

  topbarModelBtn?.addEventListener("click", () => {
    if (replaysPopover) replaysPopover.open = false;
    setBenchOpen(false);
    if (isDevOpen()) getDevToggle()?.click();
    settingsSummary?.click();
  });

  document.addEventListener("pointerdown", (event) => {
    const target = event.target as Node | null;
    if (!target) return;
    if (replaysPopover?.open && !replaysPopover.contains(target)) {
      replaysPopover.open = false;
    }
    if (
      settingsDisclosure?.open &&
      !settingsDisclosure.contains(target) &&
      !topbarModelBtn?.contains(target)
    ) {
      settingsSummary?.click();
    }
    const devPanel = getDevPanel();
    const devToggle = getDevToggle();
    if (
      isDevOpen() &&
      devPanel &&
      !devPanel.contains(target) &&
      !devToggle?.contains(target) &&
      !devCloseBtn?.contains(target)
    ) {
      devToggle?.click();
    }
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (document.querySelector("dialog.assistant-review[open]")) return;
    if (replaysPopover?.open) {
      replaysPopover.open = false;
      return;
    }
    if (benchDrawer && !benchDrawer.hidden) {
      setBenchOpen(false);
      return;
    }
    if (isDevOpen()) {
      getDevToggle()?.click();
      return;
    }
    if (settingsDisclosure?.open) {
      settingsSummary?.click();
    }
  });

  // Load instant T=0 preload scene and fallback model catalog concurrently
  try {
    const [yamlRes, , loadedCatalog] = await Promise.all([
      fetch(`${siteBase}preload/audio_dial.yaml`, { cache: "no-store" }),
      viewport.loadPreload(
        "audio_dial",
        `${siteBase}preload/audio_dial.ir.json`,
        `${siteBase}preload/meshes/`,
      ),
      loadFallbackModelCatalog(siteBase),
    ]);
    fallbackModels.push(...loadedCatalog);
    if (yamlRes.ok) {
      editor.setYaml(await yamlRes.text(), "audio_dial.yaml");
    }
  } catch (error) {
    console.error("Failed to load preload scene", error);
    editor.setDiagnostics([
      {
        code: "E_PRELOAD",
        severity: "error",
        line: 1,
        column: 1,
        path: "<preload>",
        message: String(error),
      },
    ]);
  }

  // Sync confirmed YAML updates arriving from Redolt Studio's bridge confirmation popup
  try {
    if (typeof BroadcastChannel !== "undefined") {
      const ch = new BroadcastChannel(STUDIO_SYNC_CHANNEL);
      ch.addEventListener("message", (event) => {
        const msg = event.data as { type?: string; yaml?: string } | null;
        if (msg?.type === "CONFIRMED_YAML" && typeof msg.yaml === "string") {
          editor.setYaml(msg.yaml);
          if (transport.getState() === "READY") {
            void runCompileNow();
          }
        }
      });
    }
  } catch {
    // Ignore BroadcastChannel limitations.
  }

  // Start background Pyodide worker boot after assistant & preload begin
  void transport.start();
}

void main();
