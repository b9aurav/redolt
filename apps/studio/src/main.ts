import "./styles.css";
import { ActivityTracker } from "./activity-tracker";
import {
  ConfirmationManager,
  isTimeoutOrAbortError,
  PausableRunTimer,
  RUN_ACTIVE_BUDGET_MS,
  RUN_OUT_OF_TIME_MESSAGE,
} from "./actions/confirm-queue";
import {
  AgentStepStatusTracker,
  formatLiveStatusText,
  normalizeRunTimeoutMessage,
  type TraceEventLike,
} from "./actions/run-status";
import {
  BUNDLED_EXAMPLES,
  bindStudioActions,
  createTurnCheckLimiter,
  normalizeApplyBundleSummary,
  pickSceneYamlArg,
  previewYamlPatchesSync,
  validateActionDraftBeforeConfirm,
  type ActionDefinition,
  type ModelCatalogEntry,
  type StudioActionContext,
} from "./actions/site-actions";
import {
  STUDIO_SYNC_CHANNEL,
} from "./bridge/update-window";
import {
  loadBundledModelSource,
  loadExampleCatalog,
  loadFallbackModelCatalog,
  type BundledExampleEntry,
} from "./catalog/models";
import { StudioTransport } from "./transport/studio-transport";
import {
  attachLlmMetaToTrace,
  installLlmFetchMiddleware,
  LLM_CALL_TIMEOUT_MS,
} from "./transport/llm-fetch";
import { StudioEditor } from "./ui/editor";
import { installStudioComposerAndIcons } from "./ui/composer";
import { createExamplesMenuController } from "./ui/examples-menu";
import { ExportModalController } from "./ui/export-modal";
import {
  formatProviderName,
  LlmStatusController,
} from "./actions/llm-status";
import { CameraViewPreset, StudioViewport } from "./ui/viewport";
import {
  MAX_CUSTOM_MODEL_FILES,
  parseModelOverrides,
  validateModelOverridePath,
  validateSceneFilename,
  validateScenePayloadLimits,
  validateYamlLimits,
} from "./worker/limits";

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
  modelOverride?: string;
  routerOverride?: string;
  top?: { llm?: { baseUrl?: string } };
  trace?: EventTarget;
  onActionConfirm: (items: ActionItem[]) => Promise<boolean>;
  onConsent: (info: unknown) => Promise<unknown>;
}

const DIALOGS: Record<string, DialogCopy> = {
  update_scene_yaml: {
    title: "Apply scene YAML update?",
    sentence: "Validates, compiles, and replaces the current scene YAML in Redolt Studio.",
    confirm: "Apply YAML update",
    decline: "Keep current YAML",
  },
  update_model_yaml: {
    title: "Apply model YAML update?",
    sentence: "Validates, compiles, and creates or updates the model tab in Redolt Studio.",
    confirm: "Apply model update",
    decline: "Keep current model",
  },
  apply_bundle: {
    title: "Apply scene & model update?",
    sentence: "Applies validated scene and model YAML files to Redolt Studio.",
    confirm: "Apply bundle",
    decline: "Keep current files",
  },
  patch_yaml: {
    title: "Apply YAML patch?",
    sentence: "Applies validated dot-path updates to Redolt Studio files.",
    confirm: "Apply patch",
    decline: "Keep current files",
  },
  load_example_scene: {
    title: "Load bundled example scene?",
    sentence: "Replaces editor YAML and compiles the chosen example into the viewport.",
    confirm: "Load example scene",
    decline: "Keep current scene",
  },
};

const MODEL_TIER_RECOMMENDATION =
  "Recommended: Use a strong tool-calling coding model, such as frontier API models (Gemini, Claude, GPT) or 24B+ open-weight coding models (e.g., Qwen3-Coder 30B+, Devstral 24B+), for accurate 3D YAML authoring. Small (<14B) or lite models may struggle with strict schema validation and 3D spatial math.";

const GREETING =
  "I can inspect and audit Redolt 3D scenes, create or edit parametric .model.yaml parts, adjust materials, lighting, and animation timelines, and frame the 3D camera—validated locally before any confirmed edit.";

interface ConfirmReviewOptions {
  hasModelPath?: (relPath: string) => boolean;
  sceneFilename?: string;
  getSceneYaml?: () => string;
  getModelYaml?: (relPath: string) => string | null;
}

function reviewDetails(
  action: string,
  args: Record<string, unknown>,
  options?: ConfirmReviewOptions,
): Record<string, string> & { refusal?: string } {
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
  if (action === "apply_bundle") {
    const parsedModels = parseModelOverrides(args.models);
    if (!parsedModels.ok) {
      return { refusal: parsedModels.message };
    }
    const pickedScene = pickSceneYamlArg(args);
    const sceneYaml = pickedScene.ok && typeof pickedScene.value === "string" ? pickedScene.value : "";
    const limit = validateScenePayloadLimits(sceneYaml, parsedModels.overrides);
    if (!limit.ok) {
      return { refusal: limit.detail ?? limit.message ?? "Bundle payload exceeds Studio limits." };
    }
    const files: string[] = [];
    const targetFiles: Array<{ path: string; isNew: boolean }> = [];
    const previews: string[] = [];
    for (const [relPath, yaml] of Object.entries(parsedModels.overrides)) {
      const exists = options?.hasModelPath ? options.hasModelPath(relPath) : true;
      const lines = yaml === "" ? 0 : yaml.split(/\r?\n/).length;
      files.push(`${relPath} [${exists ? "update" : "create"}] (${lines} lines)`);
      targetFiles.push({ path: relPath, isNew: !exists });
      previews.push(`# ${relPath} (${exists ? "update" : "create"})\n${yaml}`);
    }
    if (sceneYaml.trim().length > 0) {
      const sceneName = options?.sceneFilename ?? "scene.yaml";
      const lines = sceneYaml.split(/\r?\n/).length;
      files.push(`${sceneName} [update] (${lines} lines)`);
      targetFiles.push({ path: sceneName, isNew: false });
      previews.push(`# ${sceneName} (update)\n${sceneYaml}`);
    }
    const resolvedSummary = normalizeApplyBundleSummary(args.summary, targetFiles);
    const details: Record<string, string> = {
      Files: files.join("\n"),
      "Payload size": `${limit.bytes} bytes (${limit.lines} lines)`,
      "Bundle preview": previews.join("\n\n"),
      Summary: resolvedSummary,
    };
    return details;
  }
  if (action === "patch_yaml") {
    const rawDiffs = Array.isArray(args.diffs)
      ? (args.diffs as Array<{ file?: string; path?: string; oldValue?: string; newValue?: string }>)
      : null;
    if (rawDiffs && rawDiffs.length > 0) {
      const files = Array.isArray(args.files) ? (args.files as string[]) : [];
      const diffLines = rawDiffs.map(
        (d) => `${d.file ?? ""} · ${d.path ?? ""}: ${d.oldValue ?? ""} -> ${d.newValue ?? ""}`,
      );
      return {
        Summary:
          typeof args.summary === "string" && args.summary.trim()
            ? args.summary.trim()
            : `Patch ${files.length || 1} file(s) (${rawDiffs.length} edits)`,
        ...(files.length > 0 ? { Files: files.join("\n") } : {}),
        Changes: diffLines.join("\n"),
      };
    }
    if (options?.getSceneYaml && options?.getModelYaml) {
      const preview = previewYamlPatchesSync(
        {
          sceneFilename: options.sceneFilename ?? "scene.yaml",
          sceneYaml: options.getSceneYaml(),
          getModelYaml: options.getModelYaml,
          hasWorkspaceModel: options.hasModelPath,
        },
        args.patches,
      );
      if (!preview.ok) {
        return { refusal: preview.message };
      }
      return {
        Summary: preview.summary,
        Files: preview.patchedFiles.join("\n"),
        Changes: preview.diffs
          .map((d) => `${d.file} · ${d.path}: ${d.oldValue} -> ${d.newValue}`)
          .join("\n"),
      };
    }
    const count = Array.isArray(args.patches) ? args.patches.length : 0;
    return {
      Summary: `Apply ${count} YAML patch(es)`,
    };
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

function openConfirmationDialog(
  content: DialogContent,
  cancelOpts?: {
    signal?: AbortSignal;
    registerCloser?: (fn: (reason: string) => void) => () => void;
  },
): Promise<boolean> {
  if (cancelOpts?.signal?.aborted) {
    return Promise.resolve(false);
  }
  return new Promise((resolve) => {
    let settled = false;
    let aborted = false;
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
    confirmBtn.addEventListener("click", () => {
      if (aborted || cancelOpts?.signal?.aborted) {
        dialog.close("aborted");
        return;
      }
      dialog.close("confirm");
    });

    const declineBtn = document.createElement("button");
    declineBtn.type = "button";
    declineBtn.className = "assistant-decline";
    declineBtn.textContent = content.decline;
    declineBtn.addEventListener("click", () => dialog.close("decline"));

    const unregisterCloser = cancelOpts?.registerCloser?.(() => {
      aborted = true;
      if (dialog.open) {
        dialog.close("aborted");
      } else {
        cleanupAndResolve(false);
      }
    });

    const onAbort = () => {
      aborted = true;
      if (dialog.open) {
        dialog.close("aborted");
      } else {
        cleanupAndResolve(false);
      }
    };
    cancelOpts?.signal?.addEventListener("abort", onAbort, { once: true });

    const cleanupAndResolve = (confirmed: boolean) => {
      if (settled) return;
      settled = true;
      unregisterCloser?.();
      cancelOpts?.signal?.removeEventListener("abort", onAbort);
      dialog.remove();
      resolve(confirmed);
    };

    dialog.addEventListener("close", () => {
      const confirmed = dialog.returnValue === "confirm" && !aborted && !cancelOpts?.signal?.aborted;
      cleanupAndResolve(confirmed);
    });

    dialog.append(exact, confirmBtn, declineBtn);
    document.body.append(dialog);
    dialog.showModal();
  });
}

function confirmStudioAction(
  action: string,
  args: Record<string, unknown>,
  options?: ConfirmReviewOptions & {
    signal?: AbortSignal;
    registerCloser?: (fn: (reason: string) => void) => () => void;
  },
): Promise<boolean> {
  const details = reviewDetails(action, args, options);
  if (details.refusal) {
    throw new Error(details.refusal);
  }
  const baseCopy = DIALOGS[action] ?? {
    title: `Confirm ${action}?`,
    sentence: "Confirm this scene mutation before applying it.",
    confirm: "Confirm",
    decline: "Decline",
  };
  let copy = baseCopy;
  if (action === "update_model_yaml" && details["Model file"]) {
    const modelPath = details["Model file"];
    const exists = options?.hasModelPath ? options.hasModelPath(modelPath) : true;
    copy = exists
      ? {
        ...baseCopy,
        title: `Update ${modelPath}?`,
        sentence: "Validates, compiles, and updates this model tab in Redolt Studio.",
      }
      : {
        title: `Create ${modelPath}?`,
        sentence: "Validates, compiles, and adds this model tab in Redolt Studio.",
        confirm: "Create model file",
        decline: "Do not create",
      };
  } else if (action === "apply_bundle" && details.Files) {
    const count = details.Files.split("\n").filter(Boolean).length;
    copy = {
      ...baseCopy,
      title: count > 1 ? `Apply ${count} files?` : baseCopy.title,
    };
  } else if (action === "patch_yaml" && details.Summary) {
    copy = {
      ...baseCopy,
      title: `${details.Summary}?`,
    };
  }
  return openConfirmationDialog(
    {
      ...copy,
      details,
      exact: `${action} on ${window.location.origin} (irreversible)\n${JSON.stringify(args, null, 2)}`,
    },
    { signal: options?.signal, registerCloser: options?.registerCloser },
  );
}

function keepFocusInChat(): void {
  if (document.activeElement === document.body || document.activeElement === null) {
    document.querySelector<HTMLElement>("#ns-input")?.focus();
  }
}

function needsByokKey(engine: RuntimeEngine): boolean {
  return !engine.mockLLM && !engine.publisherFundedLLM && (!engine.byokKey || engine.byokKey === "demo");
}

async function bootAssistant(
  siteBase: string,
  options?: {
    hasModelPath?: (relPath: string) => boolean;
    sceneFilename?: () => string;
    actionContext?: StudioActionContext;
    llmStatus?: LlmStatusController;
    getLatestLlmHttp?: () => {
      url?: string;
      model?: string;
      httpStatus?: number | null;
      errorBodySnippet?: string;
    } | null;
    onBadgeSync?: () => void;
    onTraceReady?: (trace: (EventTarget & { spans?: Map<string, Record<string, unknown>> }) | undefined) => void;
    runSignalRef?: { current?: AbortSignal };
  },
): Promise<void> {
  try {
    const runtimeIndexUrl = new URL("runtime/index.js", siteBase).href;
    const runtimeMod = (await import(/* @vite-ignore */ runtimeIndexUrl)) as {
      boot: (selector: string, opts: { originUrl: string; sandboxWorkerUrl: string }) => Promise<{
        engine: RuntimeEngine;
        trace?: EventTarget & { spans?: Map<string, Record<string, unknown>> };
      }>;
    };
    const booted = await runtimeMod.boot("#agent-app", {
      originUrl: siteBase,
      sandboxWorkerUrl: new URL("runtime/sandbox-worker.js", siteBase).href,
    });
    const engine = booted.engine;
    const trace = booted.trace ?? engine.trace;
    options?.onTraceReady?.(trace as (EventTarget & { spans?: Map<string, Record<string, unknown>> }) | undefined);
    const defaultReview = engine.onActionConfirm;
    const defaultConsent = engine.onConsent;
    const confirmMgr = new ConfirmationManager();
    const statusTracker = new AgentStepStatusTracker();
    const llmStatus = options?.llmStatus;
    let activeRunController: AbortController | null = null;
    let activeUserStop = false;
    let activeBudgetTimeout = false;
    let runLiveActive = false;
    let liveStatusTimer: ReturnType<typeof setInterval> | null = null;
    const stopRunWaiters = new Set<() => void>();

    const wakeStopWaiters = () => {
      for (const fn of stopRunWaiters) fn();
      stopRunWaiters.clear();
    };

    const msgsContainer = document.getElementById("ns-msgs");
    const sendButtonEl = document.getElementById("ns-send") as HTMLButtonElement | null;
    let stopBtn = document.getElementById("studio-stop-btn") as HTMLButtonElement | null;
    if (!stopBtn && sendButtonEl?.parentElement) {
      stopBtn = document.createElement("button");
      stopBtn.id = "studio-stop-btn";
      stopBtn.type = "button";
      stopBtn.className = "studio-stop-btn";
      stopBtn.textContent = "Stop";
      stopBtn.title = "Stop the current agent run immediately";
      stopBtn.hidden = true;
      sendButtonEl.parentElement.insertBefore(stopBtn, sendButtonEl.nextSibling);
    }

    const agentRootEl = document.getElementById("agent-app");
    if (agentRootEl) {
      installStudioComposerAndIcons({
        root: agentRootEl,
        stopButton: stopBtn,
      });
    }

    let liveStatusEl = document.getElementById("studio-live-status") as HTMLDivElement | null;
    let liveStatusTextEl = liveStatusEl?.querySelector<HTMLSpanElement>(".studio-live-text") ?? null;
    if (!liveStatusEl && msgsContainer) {
      liveStatusEl = document.createElement("div");
      liveStatusEl.id = "studio-live-status";
      liveStatusEl.className = "ns-msg bot studio-live-status";
      liveStatusEl.setAttribute("role", "status");
      liveStatusEl.setAttribute("aria-live", "polite");
      liveStatusEl.setAttribute("aria-atomic", "true");
      liveStatusEl.hidden = true;
      const spinner = document.createElement("span");
      spinner.className = "studio-live-spinner";
      spinner.setAttribute("aria-hidden", "true");
      liveStatusTextEl = document.createElement("span");
      liveStatusTextEl.className = "studio-live-text";
      liveStatusEl.append(spinner, liveStatusTextEl);
      msgsContainer.appendChild(liveStatusEl);
    }

    const syncLiveStatusMount = () => {
      if (!liveStatusEl || !msgsContainer) return;
      if (!runLiveActive) {
        liveStatusEl.hidden = true;
        return;
      }
      liveStatusEl.hidden = false;
      const turnStatusBubble = msgsContainer.querySelector<HTMLElement>(".ns-turn-status");
      if (turnStatusBubble) {
        if (liveStatusEl.nextElementSibling !== turnStatusBubble) {
          msgsContainer.insertBefore(liveStatusEl, turnStatusBubble);
        }
      } else if (msgsContainer.lastElementChild !== liveStatusEl) {
        msgsContainer.appendChild(liveStatusEl);
      }
    };

    const runTimer = new PausableRunTimer(RUN_ACTIVE_BUDGET_MS, () => {
      activeBudgetTimeout = true;
      activeRunController?.abort(new DOMException(RUN_OUT_OF_TIME_MESSAGE, "TimeoutError"));
      confirmMgr.abortActive("TimeoutError: 180 seconds active budget exceeded");
      wakeStopWaiters();
      llmStatus?.recordFailure({ error: RUN_OUT_OF_TIME_MESSAGE });
      options?.onBadgeSync?.();
    });

    const renderLiveStatus = () => {
      if (!liveStatusEl || !liveStatusTextEl) return;
      syncLiveStatusMount();
      if (!runLiveActive) return;
      liveStatusTextEl.textContent = formatLiveStatusText(
        statusTracker.getLabel(),
        runTimer.getElapsedActiveMs(),
        runTimer.isPaused(),
      );
      if (msgsContainer) {
        msgsContainer.scrollTop = msgsContainer.scrollHeight;
      }
    };

    const setRunUiActive = (active: boolean) => {
      runLiveActive = active;
      if (stopBtn) {
        stopBtn.hidden = !active;
        stopBtn.disabled = false;
      }
      if (liveStatusTimer !== null) {
        clearInterval(liveStatusTimer);
        liveStatusTimer = null;
      }
      if (active) {
        renderLiveStatus();
        liveStatusTimer = setInterval(renderLiveStatus, 250);
      } else if (liveStatusEl) {
        liveStatusEl.hidden = true;
      }
    };

    const stopActiveRun = () => {
      if (!runLiveActive && !activeRunController) return;
      activeUserStop = true;
      if (stopBtn) stopBtn.disabled = true;
      activeRunController?.abort(new DOMException("Stopped by user.", "AbortError"));
      confirmMgr.abortActive("Stopped by user.");
      runTimer.end();
      setRunUiActive(false);
      wakeStopWaiters();
    };

    stopBtn?.addEventListener("click", () => stopActiveRun());

    // Raise the vendored runtime's 90s top-turn deadline to match Redolt Studio's 180s active budget
    // cleanly without touching files under public/runtime/.
    const runtimeEngineExt = engine as RuntimeEngine & {
      _makeCtx?: (ctxArgs: {
        isTop?: boolean;
        composition?: { deadline?: number; clock?: { resume?: () => void } };
        [key: string]: unknown;
      }) => unknown;
      streamTurn?: (userText: string, opts?: Record<string, unknown>) => AsyncIterable<unknown> & {
        steer?: (text: string) => boolean;
      };
    };
    if (typeof runtimeEngineExt._makeCtx === "function") {
      const origMakeCtx = runtimeEngineExt._makeCtx.bind(engine);
      runtimeEngineExt._makeCtx = (ctxArgs) => {
        if (ctxArgs?.isTop && ctxArgs.composition && typeof ctxArgs.composition.deadline === "number") {
          ctxArgs.composition.deadline += RUN_ACTIVE_BUDGET_MS - 90_000;
          ctxArgs.composition.clock?.resume?.();
        }
        return origMakeCtx(ctxArgs);
      };
    }
    if (typeof runtimeEngineExt.streamTurn === "function") {
      const origStreamTurn = runtimeEngineExt.streamTurn.bind(engine);
      runtimeEngineExt.streamTurn = (userText: string, opts?: Record<string, unknown>) => {
        const controller = new AbortController();
        activeRunController = controller;
        activeUserStop = false;
        activeBudgetTimeout = false;
        if (options?.runSignalRef) {
          options.runSignalRef.current = controller.signal;
        }
        setRunUiActive(true);
        const origStream = origStreamTurn(userText, opts);
        const wrapped = {
          steer: origStream.steer ? (t: string) => origStream.steer!(t) : undefined,
          async *[Symbol.asyncIterator]() {
            const iter = origStream[Symbol.asyncIterator]();
            try {
              while (true) {
                if (activeUserStop) {
                  yield { type: "turn.completed", result: { text: "Stopped by user.", presentation: null } };
                  return;
                }
                const nextResult = await new Promise<{ kind: "next"; val: IteratorResult<unknown> } | { kind: "stop" }>(
                  (resolve, reject) => {
                    let settled = false;
                    const onWake = () => {
                      if (settled) return;
                      settled = true;
                      stopRunWaiters.delete(onWake);
                      resolve({ kind: "stop" });
                    };
                    stopRunWaiters.add(onWake);
                    iter.next().then(
                      (val) => {
                        if (settled) return;
                        settled = true;
                        stopRunWaiters.delete(onWake);
                        resolve({ kind: "next", val });
                      },
                      (err) => {
                        if (settled) return;
                        settled = true;
                        stopRunWaiters.delete(onWake);
                        reject(err);
                      },
                    );
                  },
                );
                if (nextResult.kind === "stop") {
                  if (activeUserStop) {
                    void iter.return?.().catch(() => {});
                    yield { type: "turn.completed", result: { text: "Stopped by user.", presentation: null } };
                    return;
                  }
                  if (activeBudgetTimeout) {
                    void iter.return?.().catch(() => {});
                    throw new Error(RUN_OUT_OF_TIME_MESSAGE);
                  }
                  continue;
                }
                if (nextResult.val.done) return;
                const ev = nextResult.val.value as { type?: string; error?: string } | undefined;
                if (ev?.type === "turn.failed" && ev.error) {
                  ev.error = normalizeRunTimeoutMessage(ev.error);
                }
                yield ev;
              }
            } catch (err) {
              if (activeUserStop) {
                yield { type: "turn.completed", result: { text: "Stopped by user.", presentation: null } };
                return;
              }
              if (activeBudgetTimeout) {
                throw new Error(RUN_OUT_OF_TIME_MESSAGE);
              }
              const msg = err instanceof Error ? err.message : String(err ?? "");
              const normalized = normalizeRunTimeoutMessage(msg);
              if (normalized !== msg) {
                throw new Error(normalized);
              }
              throw err;
            } finally {
              if (activeRunController === controller) {
                activeRunController = null;
                if (options?.runSignalRef) {
                  options.runSignalRef.current = undefined;
                }
              }
              runTimer.end();
              setRunUiActive(false);
            }
          },
        };
        return wrapped;
      };
    }

    const readConfiguredProviderAndModel = () => {
      const routerEl = document.getElementById("ns-router") as HTMLInputElement | null;
      const modelEl = document.getElementById("ns-model") as HTMLInputElement | null;
      const providerUrl =
        engine.top?.llm?.baseUrl ||
        engine.routerOverride ||
        routerEl?.value?.trim() ||
        "";
      const model =
        engine.modelOverride ||
        modelEl?.value?.trim() ||
        "";
      return {
        hasKey: !needsByokKey(engine),
        isMock: Boolean(engine.mockLLM),
        provider: providerUrl ? formatProviderName(providerUrl) : "",
        model,
      };
    };

    if (llmStatus) {
      llmStatus.setCredentials(readConfiguredProviderAndModel());
      options?.onBadgeSync?.();
    }

    trace?.addEventListener("event", (rawEvent: Event) => {
      const ev = (rawEvent as CustomEvent<TraceEventLike & {
        endpoint?: string;
        model?: string;
        respModel?: string;
        httpStatus?: number | null;
        mock?: boolean;
        responseText?: string;
      }>).detail;
      if (!ev) return;
      if (ev.kind === "run" && ev.phase === "start") {
        confirmMgr.startRun();
        runTimer.start();
        statusTracker.handleTraceEvent(ev);
        setRunUiActive(true);
        options?.actionContext?.checkLimiter?.reset();
      } else if (ev.kind === "model_call" && ev.phase === "end") {
        statusTracker.handleTraceEvent(ev);
        const meta = options?.getLatestLlmHttp?.();
        const provider = ev.endpoint || meta?.url;
        const model = ev.respModel || ev.model || meta?.model;
        const httpStatus = ev.httpStatus ?? meta?.httpStatus ?? null;
        if (ev.status === "error") {
          llmStatus?.recordFailure({
            httpStatus,
            error: ev.error ?? ev.responseText ?? meta?.errorBodySnippet,
            provider,
            model,
            userStopped: activeUserStop,
          });
        } else if (ev.mock || engine.mockLLM) {
          llmStatus?.setCredentials({ hasKey: !needsByokKey(engine), isMock: true, provider, model });
        } else {
          llmStatus?.recordSuccess({ httpStatus: httpStatus ?? 200, provider, model });
        }
        options?.onBadgeSync?.();
        renderLiveStatus();
      } else if (ev.kind === "run" && ev.phase === "end") {
        runTimer.end();
        setRunUiActive(false);
        if (activeUserStop) {
          llmStatus?.restoreBaseline("Stopped by user");
          options?.onBadgeSync?.();
        } else if (ev.status === "error" || isTimeoutOrAbortError(ev.error)) {
          confirmMgr.abortActive(String(ev.error || "run_ended"));
          if (activeBudgetTimeout || isTimeoutOrAbortError(ev.error)) {
            llmStatus?.recordFailure({ error: ev.error ?? RUN_OUT_OF_TIME_MESSAGE });
            options?.onBadgeSync?.();
          }
        }
      } else {
        statusTracker.handleTraceEvent(ev);
        renderLiveStatus();
      }
    });

    const agentAppRoot = document.getElementById("agent-app");
    agentAppRoot?.addEventListener("click", (event) => {
      const target = event.target as HTMLElement | null;
      if (!target) return;
      if (target.closest("#ns-newchat")) {
        runTimer.end();
        setRunUiActive(false);
        confirmMgr.abortActive("new_chat");
        options?.actionContext?.checkLimiter?.reset();
        llmStatus?.restoreBaseline();
        options?.onBadgeSync?.();
        return;
      }
      if (target.closest("#ns-apply, #ns-save-profile, #ns-delete-profile")) {
        queueMicrotask(() => {
          const creds = readConfiguredProviderAndModel();
          llmStatus?.resetForSetupChange({
            hasKey: creds.hasKey,
            provider: creds.provider,
            model: creds.model,
          });
          options?.onBadgeSync?.();
        });
      }
    });
    agentAppRoot?.addEventListener("change", (event) => {
      const target = event.target as HTMLElement | null;
      if (!target?.closest("#ns-profile-select")) return;
      queueMicrotask(() => {
        const creds = readConfiguredProviderAndModel();
        llmStatus?.resetForSetupChange({
          hasKey: creds.hasKey,
          provider: creds.provider,
          model: creds.model,
        });
        options?.onBadgeSync?.();
      });
    });

    engine.onActionConfirm = (items: ActionItem[]) => {
      const { runId, signal } = confirmMgr.getCurrentRun();
      return confirmMgr.enqueue(
        async (runSignal) => {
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
          if (runSignal.aborted) return false;
          let confirmed = false;
          const own = items.length === 1 && items[0].origin === pageOrigin;
          if (own && Object.hasOwn(DIALOGS, items[0].action)) {
            const item = items[0];
            if (options?.actionContext) {
              statusTracker.setValidating(true);
              renderLiveStatus();
              let validationFailure: Awaited<ReturnType<typeof validateActionDraftBeforeConfirm>>;
              try {
                validationFailure = await validateActionDraftBeforeConfirm(
                  options.actionContext,
                  item.action,
                  item.arguments || {},
                  "local",
                );
              } finally {
                statusTracker.setValidating(false);
                renderLiveStatus();
              }
              if (runSignal.aborted) return false;
              if (validationFailure) {
                const err = new Error(
                  String(validationFailure.message || "YAML failed validation."),
                ) as Error & { toolResult?: string };
                err.toolResult = JSON.stringify(validationFailure);
                throw err;
              }
            }
            statusTracker.setModalWaiting(true);
            try {
              confirmed = await runTimer.withPaused(() => {
                renderLiveStatus();
                return confirmStudioAction(item.action, item.arguments || {}, {
                  hasModelPath: options?.hasModelPath,
                  sceneFilename: options?.sceneFilename?.(),
                  getSceneYaml: options?.actionContext
                    ? () => options.actionContext!.editor.getYaml()
                    : undefined,
                  getModelYaml: options?.actionContext
                    ? (rel) => options.actionContext!.editor.getModelYaml(rel)
                    : undefined,
                  signal: runSignal,
                  registerCloser: (fn) => confirmMgr.registerActiveModal(fn),
                });
              });
            } finally {
              statusTracker.setModalWaiting(false);
              renderLiveStatus();
            }
          } else {
            statusTracker.setModalWaiting(true);
            try {
              confirmed = await runTimer.withPaused(() => {
                renderLiveStatus();
                return defaultReview(items);
              });
            } finally {
              statusTracker.setModalWaiting(false);
              renderLiveStatus();
            }
          }
          keepFocusInChat();
          return confirmed && !runSignal.aborted;
        },
        { runId, signal },
      );
    };

    engine.onConsent = async (info: unknown) => {
      statusTracker.setModalWaiting(true);
      try {
        const decision = await runTimer.withPaused(() => {
          renderLiveStatus();
          return defaultConsent(info);
        });
        keepFocusInChat();
        return decision;
      } finally {
        statusTracker.setModalWaiting(false);
        renderLiveStatus();
      }
    };

    const needsKey = needsByokKey(engine);
    if (!needsKey) {
      const first = document.querySelector("#ns-msgs .ns-msg.bot");
      if (first) {
        first.textContent = GREETING;
      }
    }
    const settingsBody = document.querySelector("#agent-app .ns-settings-body");
    if (settingsBody && !settingsBody.querySelector("[data-studio-tier-note]")) {
      const note = document.createElement("div");
      note.className = "studio-model-tier-note";
      note.dataset.studioTierNote = "settings";
      const strong = document.createElement("strong");
      strong.textContent = "Model tier: ";
      note.append(strong, MODEL_TIER_RECOMMENDATION.replace(/^Recommended:\s*/i, ""));
      const inUse = settingsBody.querySelector("#ns-in-use");
      if (inUse?.nextSibling) {
        settingsBody.insertBefore(note, inUse.nextSibling);
      } else {
        settingsBody.prepend(note);
      }
    }
    const msgsEl = document.getElementById("ns-msgs");
    if (msgsEl && !msgsEl.querySelector("[data-studio-tier-note]")) {
      const chatNote = document.createElement("div");
      chatNote.className = "studio-chat-tier-note";
      chatNote.dataset.studioTierNote = "welcome";
      chatNote.textContent = MODEL_TIER_RECOMMENDATION;
      msgsEl.append(chatNote);
    }
  } catch (error) {
    console.error("Assistant startup failed", error);
  }
}

async function main(): Promise<void> {
  const siteBase = new URL(import.meta.env.BASE_URL, window.location.origin).href;

  const activity = new ActivityTracker();
  const checkLimiter = createTurnCheckLimiter();
  const transport = new StudioTransport({ baseUrl: siteBase });

  const viewport = new StudioViewport({
    container: document.getElementById("viewport-wrap")!,
    wrapperEl: document.getElementById("viewport-wrapper"),
    baseUrl: siteBase,
    statusEl: document.getElementById("viewport-status"),
    frameLabelEl: document.getElementById("frame-label"),
    playBtnEl: document.getElementById("play-btn") as HTMLButtonElement,
    scrubEl: document.getElementById("frame-scrub") as HTMLInputElement,
    modeBtnEl: document.getElementById("mode-btn") as HTMLButtonElement,
    fullscreenBtnEl: document.getElementById("fullscreen-btn") as HTMLButtonElement,
  });

  let runCheckNow: () => Promise<void> = async () => { };
  let runCompileNow: () => Promise<boolean> = async () => false;
  let exportModal: ExportModalController | null = null;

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
    deleteFileBtn: document.getElementById("delete-file-btn") as HTMLButtonElement,
    problemsToggleBtn: document.getElementById("problems-toggle") as HTMLButtonElement,
    gutterEl: document.getElementById("editor-gutter"),
    highlightPreEl: document.getElementById("yaml-highlight"),
    highlightCodeEl: document.getElementById("yaml-highlight-code"),
    activity,
    loadModelSource: (relPath) => loadBundledModelSource(siteBase, relPath),
    onCheck: () => void runCheckNow(),
    onCompile: () => void runCompileNow(),
    onExport: () => exportModal?.open(),
  });

  exportModal = new ExportModalController({
    getSceneFilename: () => editor.getFilename(),
    getTimelineState: () => viewport.getTimelineState(),
    getCanvas: () => viewport.getCanvas(),
    ensureCompiled: async () => {
      if (transport.getState() === "READY") {
        return runCompileNow();
      }
      return viewport.hasCompiledScene();
    },
    startPlaybackFromZero: () => viewport.startPreviewPlaybackFromZero(),
    restorePlaybackState: (prevFrame, prevPlaying) =>
      viewport.restorePlaybackState(prevFrame, prevPlaying),
    downloadBundleZip: () => editor.buildAndDownloadZipBundle(),
  });

  let endBootTask: (() => void) | null = activity.begin("pyodide-boot", "Loading Pyodide…");

  transport.onStateChange((state, detail) => {
    if (state === "READY") {
      endBootTask?.();
      endBootTask = null;
      editor.setStatusError(null);
    } else if (state === "RESTARTING") {
      if (detail) {
        endBootTask?.();
        endBootTask = null;
        editor.setStatusError("Compiler error");
      } else if (!endBootTask) {
        endBootTask = activity.begin("pyodide-boot", "Restarting compiler…");
      }
    } else if (!endBootTask) {
      endBootTask = activity.begin("pyodide-boot", "Loading Pyodide…");
    }
    editor.setCompilerState(state, detail);
  });

  runCheckNow = async () => {
    const activeFile = editor.getActiveTabPath();
    const modelOverrides = editor.getModelOverrides();
    await activity.run(
      "check",
      `Checking ${activeFile === editor.getFilename() ? activeFile : activeFile.replace(/^models\//, "")}…`,
      async () => {
        try {
          const res = await transport.check(editor.getYaml(), {
            verifyGeometry: false,
            fileLabel: editor.getFilename(),
            caller: "local",
            modelOverrides,
          });
          if (res.ok) {
            editor.setDiagnostics(res.diagnostics, `Ready · checked in ${res.elapsedMs ?? 0} ms`);
          } else {
            if (res.reason !== "E_NOT_READY") {
              editor.setStatusError(res.reason === "E_COMPILE_TIMEOUT" ? "Check timed out" : "Compiler error");
            }
            if (res.diagnostics.length > 0) {
              editor.setDiagnostics(res.diagnostics);
            }
          }
        } catch (error) {
          editor.setStatusError("Check failed");
          throw error;
        }
      },
      { file: activeFile },
    );
  };

  runCompileNow = async (): Promise<boolean> => {
    const activeFile = editor.getActiveTabPath();
    const yaml = editor.getYaml();
    const modelOverrides = editor.getModelOverrides();
    return activity.run(
      "compile",
      `Compiling ${activeFile === editor.getFilename() ? activeFile : activeFile.replace(/^models\//, "")}…`,
      async () => {
        try {
          const res = await transport.compile(yaml, {
            fileLabel: editor.getFilename(),
            caller: "local",
            modelOverrides,
          });
          if (res.ok && res.ir && res.meshes) {
            await viewport.loadCompiledScene(
              editor.getDisplaySceneName(),
              res.ir,
              res.meshes,
            );
            editor.setDiagnostics(res.diagnostics, `Ready · compiled in ${res.elapsedMs ?? 0} ms`);
            return true;
          } else {
            if (res.reason !== "E_NOT_READY") {
              editor.setStatusError(res.reason === "E_COMPILE_TIMEOUT" ? "Compile timed out" : "Compiler error");
            }
            if (res.diagnostics.length > 0) {
              editor.setDiagnostics(res.diagnostics);
            }
            return false;
          }
        } catch (error) {
          editor.setStatusError("Compile failed");
          throw error;
        }
      },
      { file: activeFile },
    );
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
  const examplesCatalog: Record<string, BundledExampleEntry> = { ...BUNDLED_EXAMPLES };
  const surfaceNotice = (message: string, variant: "warning" | "info" = "warning") => {
    const hintEl = document.getElementById("export-hint");
    const hintTextEl = document.getElementById("export-hint-text") ?? hintEl;
    if (!hintEl || !hintTextEl) return;
    hintEl.classList.toggle("has-warning", variant === "warning");
    hintTextEl.textContent = message;
    hintEl.hidden = false;
  };
  const actionContext: StudioActionContext = {
    editor,
    viewport,
    transport,
    baseUrl: siteBase,
    fallbackModels,
    examplesCatalog,
    activity,
    checkLimiter,
    onSceneLoaded: () => exportModal?.clearStatus(),
    onNotice: surfaceNotice,
  };
  const actionDefs = bindStudioActions(actionContext);
  const actionsByName = new Map<string, ActionDefinition>(
    actionDefs.map((def) => [def.name, def]),
  );

  const syncExamplesCatalog = (
    nextCatalog: Record<string, BundledExampleEntry>,
    menuCtrl?: ReturnType<typeof createExamplesMenuController> | null,
  ) => {
    for (const k of Object.keys(examplesCatalog)) {
      delete examplesCatalog[k];
    }
    Object.assign(examplesCatalog, nextCatalog);

    const keys = Object.keys(examplesCatalog);
    const loadDef = actionsByName.get("load_example_scene");
    const exampleProp = (
      loadDef?.inputSchema as { properties?: { example?: { enum?: string[] } } } | undefined
    )?.properties?.example;
    if (exampleProp && Array.isArray(exampleProp.enum)) {
      exampleProp.enum.splice(0, exampleProp.enum.length, ...keys);
    }
    menuCtrl?.setExamples(keys);
  };

  // Wire "+ New" file popover (create new .model.yaml or standalone .yaml scene)
  const newFileBtn = document.getElementById("new-file-btn") as HTMLButtonElement | null;
  const newSceneBtn = document.getElementById("new-scene-btn") as HTMLButtonElement | null;
  const newFilePopover = document.getElementById("new-file-popover") as HTMLElement | null;
  const newKindModelBtn = document.getElementById("new-kind-model") as HTMLButtonElement | null;
  const newKindSceneBtn = document.getElementById("new-kind-scene") as HTMLButtonElement | null;
  const newFileDesc = document.getElementById("new-file-desc") as HTMLElement | null;
  const newSlugInput = document.getElementById("new-file-slug") as HTMLInputElement | null;
  const newFilePreview = document.getElementById("new-file-preview") as HTMLElement | null;
  const newFileError = document.getElementById("new-file-error") as HTMLElement | null;
  const newFileImportRow = document.getElementById("new-file-import-row") as HTMLElement | null;
  const newFileImportCheck = document.getElementById("new-file-import") as HTMLInputElement | null;
  const newFileCancelBtn = document.getElementById("new-file-cancel") as HTMLButtonElement | null;
  const newFileCreateBtn = document.getElementById("new-file-create") as HTMLButtonElement | null;

  let newFileKind: "model" | "scene" = "model";

  const validateNewFileInputs = (): { ok: true } | { ok: false; error: string } => {
    const rawSlug = (newSlugInput?.value ?? "").trim();
    const previewSlug = rawSlug || (newFileKind === "model" ? "custom_knob" : "custom_scene");
    if (newFileKind === "model") {
      const candidate =
        previewSlug.startsWith("models/") || previewSlug.endsWith(".model.yaml")
          ? previewSlug
          : `models/${previewSlug}.model.yaml`;
      if (newFilePreview) newFilePreview.textContent = candidate;
      if (!rawSlug) {
        return { ok: false, error: "Enter a lowercase slug (e.g. custom_knob)." };
      }
      const pathCheck = validateModelOverridePath(candidate);
      if (!pathCheck.ok) {
        return { ok: false, error: pathCheck.detail };
      }
      if (editor.hasModel(pathCheck.normalized)) {
        return { ok: false, error: `'${pathCheck.normalized}' already exists.` };
      }
      if (editor.getCustomModels().length >= MAX_CUSTOM_MODEL_FILES) {
        return { ok: false, error: `Maximum ${MAX_CUSTOM_MODEL_FILES} custom models reached.` };
      }
      return { ok: true };
    }
    const candidate = previewSlug.endsWith(".yaml") ? previewSlug : `${previewSlug}.yaml`;
    if (newFilePreview) newFilePreview.textContent = candidate;
    if (!rawSlug) {
      return { ok: false, error: "Enter a lowercase slug (e.g. custom_scene)." };
    }
    const sceneCheck = validateSceneFilename(candidate);
    if (!sceneCheck.ok) {
      return { ok: false, error: sceneCheck.detail };
    }
    if (sceneCheck.normalized === editor.getFilename()) {
      return { ok: false, error: `Scene '${sceneCheck.normalized}' is already open.` };
    }
    return { ok: true };
  };

  const syncNewFileUi = (showEmptyError = false) => {
    newKindModelBtn?.classList.toggle("is-active", newFileKind === "model");
    newKindSceneBtn?.classList.toggle("is-active", newFileKind === "scene");
    if (newFileImportRow) {
      newFileImportRow.hidden = newFileKind !== "model";
    }
    if (newFileDesc) {
      newFileDesc.hidden = newFileKind !== "scene";
    }
    if (newSlugInput) {
      newSlugInput.placeholder = newFileKind === "model" ? "custom_knob" : "my_scene";
    }
    const raw = (newSlugInput?.value ?? "").trim();
    const res = validateNewFileInputs();
    if (newFileError) {
      if (!res.ok && (raw.length > 0 || showEmptyError)) {
        newFileError.textContent = res.error;
        newFileError.hidden = false;
      } else {
        newFileError.textContent = "";
        newFileError.hidden = true;
      }
    }
    if (newFileCreateBtn) {
      newFileCreateBtn.disabled = raw.length === 0 || !res.ok;
    }
  };

  const suggestSceneSlug = (): string => {
    const active = editor.getFilename();
    if (active !== "my_scene.yaml") return "my_scene";
    for (let i = 2; i <= 99; i += 1) {
      const candidate = `my_scene_${i}`;
      if (`${candidate}.yaml` !== active) return candidate;
    }
    return "custom_scene";
  };

  const setNewPopoverOpen = (
    open: boolean,
    opts?: { kind?: "model" | "scene"; prefillSlug?: string },
  ) => {
    if (!newFilePopover || !newFileBtn) return;
    if (opts?.kind) {
      newFileKind = opts.kind;
    }
    newFilePopover.hidden = !open;
    newFileBtn.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) {
      if (newSlugInput) {
        newSlugInput.value = opts?.prefillSlug ?? "";
      }
      if (newFileImportCheck) newFileImportCheck.checked = true;
      syncNewFileUi(false);
      newSlugInput?.focus();
      if (opts?.prefillSlug) {
        newSlugInput?.select();
      }
    }
  };

  const submitNewFile = () => {
    const rawSlug = (newSlugInput?.value ?? "").trim();
    const check = validateNewFileInputs();
    if (!check.ok) {
      syncNewFileUi(true);
      return;
    }
    const result =
      newFileKind === "model"
        ? editor.createNewModel(rawSlug, { importIntoScene: Boolean(newFileImportCheck?.checked) })
        : editor.createNewScene(rawSlug);
    if (!result.ok) {
      if (newFileError) {
        newFileError.textContent = result.error;
        newFileError.hidden = false;
      }
      return;
    }
    setNewPopoverOpen(false);
    if (newFileKind === "scene") {
      exportModal?.clearStatus();
    }
    if (transport.getState() === "READY") {
      void runCompileNow();
    }
  };

  newFileBtn?.addEventListener("click", () => {
    setNewPopoverOpen(Boolean(newFilePopover?.hidden));
  });
  newSceneBtn?.addEventListener("click", () => {
    setNewPopoverOpen(true, { kind: "scene", prefillSlug: suggestSceneSlug() });
  });
  newKindModelBtn?.addEventListener("click", () => {
    newFileKind = "model";
    syncNewFileUi(false);
    newSlugInput?.focus();
  });
  newKindSceneBtn?.addEventListener("click", () => {
    newFileKind = "scene";
    syncNewFileUi(false);
    newSlugInput?.focus();
  });
  newSlugInput?.addEventListener("input", () => syncNewFileUi(false));
  newSlugInput?.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      submitNewFile();
    } else if (event.key === "Escape") {
      event.preventDefault();
      setNewPopoverOpen(false);
    }
  });
  newFileCancelBtn?.addEventListener("click", () => setNewPopoverOpen(false));
  newFileCreateBtn?.addEventListener("click", () => submitNewFile());

  // Wire Examples popover menu (button label stays "Examples" regardless of loaded scene)
  const examplesMenuBtn = document.getElementById("examples-menu-btn") as HTMLButtonElement | null;
  const examplesMenuPopover = document.getElementById("examples-menu-popover") as HTMLElement | null;
  const examplesMenu =
    examplesMenuBtn && examplesMenuPopover
      ? createExamplesMenuController({
          buttonEl: examplesMenuBtn,
          popoverEl: examplesMenuPopover,
          examples: Object.keys(examplesCatalog),
          onSelect: async (key) => {
            if (!Object.hasOwn(examplesCatalog, key)) return;
            const loadAction = actionsByName.get("load_example_scene");
            if (!loadAction) return;
            const res = (await loadAction.execute({ example: key }, { callerOrigin: "local" })) as { ok?: boolean };
            if (res?.ok === false) {
              editor.setStatusError("Load failed");
            }
          },
        })
      : null;

  // Subscribe UI surfaces to centralized ActivityTracker
  const topbarProgressEl = document.getElementById("topbar-progress");
  const viewportActivityBadgeEl = document.getElementById("viewport-activity-badge");
  const viewportActivityLabelEl = document.getElementById("viewport-activity-label");
  const viewportVeilEl = document.getElementById("viewport-veil");
  const checkBtnEl = document.getElementById("check-btn") as HTMLButtonElement | null;
  const compileBtnEl = document.getElementById("compile-btn") as HTMLButtonElement | null;
  const resetFileBtnEl = document.getElementById("reset-file-btn") as HTMLButtonElement | null;
  const deleteFileBtnEl = document.getElementById("delete-file-btn") as HTMLButtonElement | null;

  const setBtnBusy = (btn: HTMLButtonElement | null, immediateBusy: boolean, showSpinner: boolean, alsoDisabled = immediateBusy) => {
    if (!btn) return;
    if (immediateBusy) {
      btn.setAttribute("aria-busy", "true");
    } else {
      btn.removeAttribute("aria-busy");
    }
    btn.classList.toggle("is-busy", immediateBusy && showSpinner);
    if (alsoDisabled) {
      btn.disabled = true;
    }
  };

  activity.subscribe((snap) => {
    editor.setActivityState(snap);

    topbarProgressEl?.classList.toggle("is-active", snap.showBarSpinner);

    const isCheckBusy = snap.byKind.check > 0;
    const isCompileBusy = snap.byKind.compile > 0;
    const isLoadSceneBusy = snap.byKind["load-scene"] > 0;
    const isReady = transport.getState() === "READY";

    if (examplesMenuBtn) {
      setBtnBusy(examplesMenuBtn, isLoadSceneBusy, snap.showBarSpinner, false);
      examplesMenuBtn.disabled = isLoadSceneBusy;
    }
    if (newFileCreateBtn) {
      setBtnBusy(newFileCreateBtn, isCompileBusy, snap.showBarSpinner, false);
    }
    setBtnBusy(checkBtnEl, isCheckBusy, snap.showBarSpinner, false);
    if (checkBtnEl) checkBtnEl.disabled = !isReady || isCheckBusy;
    setBtnBusy(compileBtnEl, isCompileBusy, snap.showBarSpinner, false);
    if (compileBtnEl) compileBtnEl.disabled = !isReady || isCompileBusy;
    setBtnBusy(resetFileBtnEl, isCompileBusy, snap.showBarSpinner, false);
    setBtnBusy(deleteFileBtnEl, isCompileBusy, snap.showBarSpinner, false);

    // Non-blocking 3D viewport activity badge & gentle veil (>250ms compiles/loads)
    const vpTask = snap.activeTasks.find(
      (t) =>
        t.kind === "compile" ||
        t.kind === "load-scene" ||
        t.kind === "pyodide-boot",
    );
    if (viewportActivityBadgeEl && viewportActivityLabelEl) {
      if (vpTask && snap.showBarSpinner) {
        viewportActivityBadgeEl.hidden = false;
        viewportActivityLabelEl.textContent =
          vpTask.kind === "pyodide-boot" ? "Initializing compiler…" : vpTask.label;
      } else {
        viewportActivityBadgeEl.hidden = true;
      }
    }
    viewportVeilEl?.classList.toggle("is-active", snap.showViewportDim);
  });

  // Wire Swiss-grid chrome controls (badge collapse, toast dismiss, splitter)
  const vpStatusBtn = document.getElementById("viewport-status");
  vpStatusBtn?.addEventListener("click", () => {
    vpStatusBtn.classList.toggle("is-compact");
  });

  document.getElementById("export-hint-close")?.addEventListener("click", () => {
    document.getElementById("export-hint")?.setAttribute("hidden", "");
  });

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

  // Sync dynamic example catalog from py/manifest.json before registering actions with runtime
  syncExamplesCatalog(await loadExampleCatalog(siteBase), examplesMenu);

  // Sync top-bar Model pill & Assistant badge from shared LlmStatusController state machine
  const llmStatus = new LlmStatusController();
  const topbarModelBtn = document.getElementById("topbar-model-btn");
  const topbarModelLabel = document.getElementById("topbar-model-label");
  const agentAppEl = document.getElementById("agent-app");
  const devCloseBtn = document.getElementById("studio-dev-close") as HTMLButtonElement | null;

  const getDevToggle = () => agentAppEl?.querySelector<HTMLButtonElement>("#ns-devtoggle") ?? null;
  const getDevPanel = () => agentAppEl?.querySelector<HTMLElement>(".ns-dev") ?? null;
  const isDevOpen = () => agentAppEl?.dataset.dev === "true";

  let isSyncingLlmBadge = false;
  const syncTopbarModel = () => {
    if (devCloseBtn) {
      devCloseBtn.hidden = !isDevOpen();
    }
    const rendered = llmStatus.getRendered();
    const badge = agentAppEl?.querySelector<HTMLElement>(".ns-llmbadge");
    if (badge && !isSyncingLlmBadge) {
      isSyncingLlmBadge = true;
      try {
        const targetClass =
          rendered.assistantTone === "ok"
            ? "ns-llmbadge real"
            : rendered.assistantTone === "warn"
              ? "ns-llmbadge pending"
              : rendered.assistantTone === "err"
                ? rendered.kind === "mock"
                  ? "ns-llmbadge mock"
                  : "ns-llmbadge error"
                : "ns-llmbadge is-neutral";
        if (badge.className !== targetClass) {
          badge.className = targetClass;
        }
        if (badge.textContent !== rendered.assistantText) {
          badge.textContent = rendered.assistantText;
        }
        if (badge.title !== rendered.tooltip) {
          badge.title = rendered.tooltip;
        }
      } finally {
        isSyncingLlmBadge = false;
      }
    }
    if (topbarModelBtn && topbarModelLabel) {
      topbarModelBtn.classList.remove("is-ok", "is-warn", "is-err");
      if (rendered.navbarTone === "ok") {
        topbarModelBtn.classList.add("is-ok");
      } else if (rendered.navbarTone === "warn") {
        topbarModelBtn.classList.add("is-warn");
      } else if (rendered.navbarTone === "err") {
        topbarModelBtn.classList.add("is-err");
      }
      if (topbarModelLabel.textContent !== rendered.navbarText) {
        topbarModelLabel.textContent = rendered.navbarText;
      }
      const navTooltip = `${rendered.tooltip} (click to open AI model settings)`;
      if (topbarModelBtn.title !== navTooltip) {
        topbarModelBtn.title = navTooltip;
      }
    }
  };

  // Clamp Chat Completions `max_tokens` + `reasoning_effort` universally, enforce a 60s
  // per-LLM-call abort timeout composed with the active run signal, and log sanitized metadata.
  let activeTraceRef: (EventTarget & { spans?: Map<string, Record<string, unknown>> }) | undefined;
  let latestLlmHttpMeta: {
    url?: string;
    model?: string;
    httpStatus?: number | null;
    errorBodySnippet?: string;
  } | null = null;
  const runSignalRef: { current?: AbortSignal } = {};
  installLlmFetchMiddleware({
    callTimeoutMs: LLM_CALL_TIMEOUT_MS,
    getRunSignal: () => runSignalRef.current,
    onRequest: (meta) => {
      latestLlmHttpMeta = {
        url: meta.url,
        model: meta.model,
        httpStatus: meta.httpStatus,
        errorBodySnippet: meta.errorBodySnippet,
      };
      attachLlmMetaToTrace(activeTraceRef, meta);
    },
  });

  // Mount Open Agentic Web assistant first so #ns-key/#ns-input/#ns-send exist
  // before preload meshes and Pyodide worker downloads compete for connections.
  await bootAssistant(siteBase, {
    hasModelPath: (relPath) => editor.hasModel(relPath),
    sceneFilename: () => editor.getFilename(),
    actionContext,
    llmStatus,
    getLatestLlmHttp: () => latestLlmHttpMeta,
    onBadgeSync: syncTopbarModel,
    onTraceReady: (trace) => {
      activeTraceRef = trace;
    },
    runSignalRef,
  });

  const settingsDisclosure = agentAppEl?.querySelector<HTMLDetailsElement>("details.ns-settings") ?? null;
  const settingsSummary = settingsDisclosure?.querySelector<HTMLElement>(":scope > summary") ?? null;

  if (agentAppEl) {
    syncTopbarModel();
    const obs = new MutationObserver(() => {
      if (!isSyncingLlmBadge) syncTopbarModel();
    });
    obs.observe(agentAppEl, { subtree: true, childList: true, characterData: true, attributes: true });
  }

  devCloseBtn?.addEventListener("click", () => {
    if (isDevOpen()) {
      getDevToggle()?.click();
    }
  });

  topbarModelBtn?.addEventListener("click", () => {
    if (isDevOpen()) getDevToggle()?.click();
    settingsSummary?.click();
  });

  document.addEventListener("pointerdown", (event) => {
    const target = event.target as Node | null;
    if (!target) return;
    if (
      newFilePopover &&
      !newFilePopover.hidden &&
      !newFilePopover.contains(target) &&
      !newFileBtn?.contains(target) &&
      !newSceneBtn?.contains(target)
    ) {
      setNewPopoverOpen(false);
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
    if (document.querySelector("dialog[open]")) return;
    if (newFilePopover && !newFilePopover.hidden) {
      setNewPopoverOpen(false);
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
      editor.setYaml(await yamlRes.text(), "audio_dial.yaml", { presetName: "audio_dial" });
      exportModal?.clearStatus();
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
          editor.setYaml(msg.yaml, undefined, { activateTab: true });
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
