import "./styles.css";
import {
  BUNDLED_EXAMPLES,
  bindStudioActions,
  type ActionDefinition,
  type ModelCatalogEntry,
} from "./actions/site-actions";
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
  load_example_scene: {
    title: "Load bundled example scene?",
    sentence: "This will replace your current editor YAML and compile the selected example into the 3D viewport.",
    confirm: "Load example scene",
    decline: "Keep current scene",
  },
};

const GREETING =
  "I can inspect or validate Redolt YAML with the client-side Pyodide Stage 1 compiler, list bundled parametric models, frame the 3D camera, and apply confirmed YAML or example scene updates.";

const BUNDLED_MODEL_FILES = [
  "audio_console",
  "audio_dial",
  "iphone_v2",
  "lowpoly_owl",
  "potted_plant",
  "robot",
  "studio_plinth",
];

const BUILTIN_MODELS: ModelCatalogEntry[] = [
  { name: "builtin:bottle", source: "builtin", path: "builtin:bottle", params: ["radius", "height"] },
  { name: "builtin:device_body", source: "builtin", path: "builtin:device_body", params: ["width", "depth", "height"] },
  { name: "builtin:gear", source: "builtin", path: "builtin:gear", params: ["teeth", "module", "thickness"] },
  { name: "builtin:pedestal", source: "builtin", path: "builtin:pedestal", params: ["radius", "height"] },
];

function parseModelParams(yamlText: string): string[] {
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

async function loadFallbackModelCatalog(baseUrl: string): Promise<ModelCatalogEntry[]> {
  const entries = await Promise.all(
    BUNDLED_MODEL_FILES.map(async (name): Promise<ModelCatalogEntry> => {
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
  const copy = DIALOGS[action] ?? {
    title: `Confirm ${action}?`,
    sentence: "Confirm this scene mutation before applying it.",
    confirm: "Confirm",
    decline: "Decline",
  };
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
      statusEl.textContent = needsKey
        ? "Assistant needs your AI provider key. Add it in AI model settings below, or run Scripted replay above."
        : "Assistant connected to this page.";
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
    onCheck: () => void runCheckNow(),
    onCompile: () => void runCompileNow(),
  });

  transport.onStateChange((state, detail) => {
    editor.setCompilerState(state, detail);
  });

  runCheckNow = async () => {
    const res = await transport.check(editor.getYaml(), {
      verifyGeometry: false,
      fileLabel: editor.getFilename(),
      caller: "local",
    });
    if (res.ok) {
      editor.setDiagnostics(res.diagnostics, `Compiler Ready (checked in ${res.elapsedMs ?? 0} ms)`);
    } else if (res.diagnostics.length > 0) {
      editor.setDiagnostics(res.diagnostics);
    }
  };

  runCompileNow = async () => {
    const yaml = editor.getYaml();
    const res = await transport.compile(yaml, {
      fileLabel: editor.getFilename(),
      caller: "local",
    });
    if (res.ok && res.ir && res.meshes) {
      await viewport.loadCompiledScene(
        editor.getFilename().replace(/\.ya?ml$/i, ""),
        res.ir,
        res.meshes,
      );
      editor.setDiagnostics(res.diagnostics, `Compiler Ready (compiled in ${res.elapsedMs ?? 0} ms)`);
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

  // Mount Open Agentic Web assistant first so #ns-key/#ns-input/#ns-send exist
  // before preload meshes and Pyodide worker downloads compete for connections.
  await bootAssistant(siteBase);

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

  // Start background Pyodide worker boot after assistant & preload begin
  void transport.start();
}

void main();
