import "./styles.css";
import { bindStudioActions, type ModelCatalogEntry } from "./actions/site-actions";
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
    sentence: "This will replace the current YAML text in the Redolt Studio editor.",
    confirm: "Apply YAML update",
    decline: "Keep current YAML",
  },
  load_example_scene: {
    title: "Load bundled example scene?",
    sentence: "This will replace your current editor YAML and reload the 3D viewport with the selected example.",
    confirm: "Load example scene",
    decline: "Keep current scene",
  },
};

const GREETING =
  "I can inspect the active Redolt YAML, list bundled parametric models, frame the 3D camera, and propose confirmed YAML or example scene updates.";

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

async function loadModelCatalog(baseUrl: string): Promise<ModelCatalogEntry[]> {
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
      return { refusal: limit.message ?? "YAML payload exceeds Studio limits." };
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
      Effect: "Replaces current editor YAML and reloads viewport",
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
        const details = reviewDetails(item.action, item.arguments || {});
        if (details.refusal) {
          throw new Error(details.refusal);
        }
        const copy = DIALOGS[item.action];
        confirmed = await openConfirmationDialog({
          ...copy,
          details,
          exact: `${item.action} on ${item.origin} (${item.effect})\n${JSON.stringify(item.arguments, null, 2)}`,
        });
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
        ? "Assistant needs your AI provider key. Add it in AI model settings below."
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
        "The assistant could not load. You can still use the editor and viewport directly.";
    }
    console.error("Assistant startup failed", error);
  }
}

async function main(): Promise<void> {
  const siteBase = new URL(import.meta.env.BASE_URL, window.location.origin).href;

  const viewport = new StudioViewport({
    container: document.getElementById("viewport-wrap")!,
    baseUrl: siteBase,
    statusEl: document.getElementById("viewport-status"),
    frameLabelEl: document.getElementById("frame-label"),
    playBtnEl: document.getElementById("play-btn") as HTMLButtonElement,
    scrubEl: document.getElementById("frame-scrub") as HTMLInputElement,
    modeBtnEl: document.getElementById("mode-btn") as HTMLButtonElement,
  });

  const editor = new StudioEditor({
    textarea: document.getElementById("yaml-editor") as HTMLTextAreaElement,
    compilerStatusEl: document.getElementById("compiler-status")!,
    diagnosticsEl: document.getElementById("diagnostics-panel")!,
    cursorEl: document.getElementById("editor-cursor")!,
    exportBtn: document.getElementById("export-blender-btn") as HTMLButtonElement,
    exportHintEl: document.getElementById("export-hint")!,
  });

  document.querySelectorAll<HTMLButtonElement>("[data-cam-preset]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const preset = btn.dataset.camPreset as CameraViewPreset;
      if (preset) {
        viewport.setCameraView(preset);
      }
    });
  });

  const models = await loadModelCatalog(siteBase);
  bindStudioActions({
    editor,
    viewport,
    baseUrl: siteBase,
    models,
  });

  // Load precompiled audio_dial scene + YAML immediately
  try {
    const [yamlRes] = await Promise.all([
      fetch(`${siteBase}preload/audio_dial.yaml`, { cache: "no-store" }),
      viewport.loadPreload(
        "audio_dial",
        `${siteBase}preload/audio_dial.ir.json`,
        `${siteBase}preload/meshes/`,
      ),
    ]);
    if (yamlRes.ok) {
      editor.setYaml(await yamlRes.text(), "audio_dial.yaml");
    }
  } catch (error) {
    console.error("Failed to load preload scene", error);
    editor.setDiagnostics(
      [{ code: "E_PRELOAD", message: String(error), line: 1, column: 1 }],
      "Compiler: preload failed",
    );
  }

  await bootAssistant(siteBase);
}

void main();
