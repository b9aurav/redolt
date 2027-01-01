/**
 * Multiline auto-growing chat composer & inline button chrome wiring for Redolt Studio.
 * Keeps `public/runtime/` completely untouched by upgrading `.ns-inputbar` in place
 * and bridging the runtime's original `#ns-input` DOM reference transparently to the
 * visible `<textarea>`.
 */

import { applyButtonIconAndLabel, STUDIO_ICONS } from "./icons";

export const COMPOSER_MIN_HEIGHT_PX = 52;
export const COMPOSER_MAX_HEIGHT_PX = 150;

export interface ComposerKeyLike {
  key: string;
  shiftKey?: boolean;
  isComposing?: boolean;
  keyCode?: number;
}

export interface ComposerSubmitState {
  turnActive?: boolean;
  disabled?: boolean;
  value?: string;
}

export function shouldComposerSubmit(
  event: ComposerKeyLike,
  state: ComposerSubmitState = {},
): boolean {
  if (event.key !== "Enter") return false;
  if (event.shiftKey) return false;
  if (event.isComposing || event.keyCode === 229) return false;
  if (state.turnActive || state.disabled) return false;
  return Boolean((state.value ?? "").trim());
}

export function computeComposerBoxMetrics(
  scrollHeight: number,
  minPx = COMPOSER_MIN_HEIGHT_PX,
  maxPx = COMPOSER_MAX_HEIGHT_PX,
): { heightPx: number; overflowY: "hidden" | "auto" } {
  const safeScroll = Number.isFinite(scrollHeight) && scrollHeight > 0 ? scrollHeight : minPx;
  const heightPx = Math.min(maxPx, Math.max(minPx, Math.ceil(safeScroll)));
  return {
    heightPx,
    overflowY: safeScroll > maxPx ? "auto" : "hidden",
  };
}

export interface ResizableTextareaLike {
  value: string;
  scrollHeight: number;
  style: {
    height: string;
    overflowY: string;
  };
}

export function syncComposerTextareaSize(
  textarea: ResizableTextareaLike,
  minPx = COMPOSER_MIN_HEIGHT_PX,
  maxPx = COMPOSER_MAX_HEIGHT_PX,
): { heightPx: number; overflowY: "hidden" | "auto" } {
  if (!textarea.value) {
    return resetComposerTextareaSize(textarea, minPx);
  }
  textarea.style.height = "auto";
  const metrics = computeComposerBoxMetrics(textarea.scrollHeight, minPx, maxPx);
  textarea.style.height = `${metrics.heightPx}px`;
  textarea.style.overflowY = metrics.overflowY;
  return metrics;
}

export function resetComposerTextareaSize(
  textarea: ResizableTextareaLike,
  minPx = COMPOSER_MIN_HEIGHT_PX,
): { heightPx: number; overflowY: "hidden" } {
  textarea.style.height = `${minPx}px`;
  textarea.style.overflowY = "hidden";
  return { heightPx: minPx, overflowY: "hidden" };
}

export interface ComposerMountOptions {
  root: ParentNode;
  stopButton: HTMLButtonElement | null;
}

export interface InstalledComposerHandle {
  textarea: HTMLTextAreaElement;
  syncSize: () => void;
  resetSize: () => void;
}

function decorateStaticToggleIcons(root: ParentNode): void {
  const devBtn = root.querySelector<HTMLButtonElement>("#ns-devtoggle");
  if (devBtn) {
    const label = (devBtn.textContent || "Developer").replace(/^\s*⚙\s*/u, "").trim() || "Developer";
    applyButtonIconAndLabel(devBtn, STUDIO_ICONS.developer, label);
  }

  root.querySelectorAll<HTMLElement>("details.ns-settings > summary").forEach((summary) => {
    const label =
      (summary.textContent || "AI model settings").replace(/^\s*⚙\s*/u, "").trim() ||
      "AI model settings";
    applyButtonIconAndLabel(summary, STUDIO_ICONS.settings, label);
  });
}

export function installStudioComposerAndIcons(
  opts: ComposerMountOptions,
): InstalledComposerHandle | null {
  const { root, stopButton } = opts;
  decorateStaticToggleIcons(root);

  const inputBar = root.querySelector<HTMLElement>(".ns-inputbar");
  const origInput = root.querySelector<HTMLInputElement>("#ns-input");
  const sendBtn = root.querySelector<HTMLButtonElement>("#ns-send");
  const newChatBtn = root.querySelector<HTMLButtonElement>("#ns-newchat");
  if (!inputBar || !origInput || !sendBtn) return null;

  inputBar.classList.add("studio-composer");

  // Create the visible multiline auto-growing textarea and transfer `#ns-input`
  // onto it so DOM selectors, focus management, and conformance checks target it directly.
  const textarea = document.createElement("textarea");
  textarea.id = "ns-input";
  textarea.className = "ns-input studio-composer-textarea";
  textarea.rows = 2;
  textarea.placeholder = origInput.getAttribute("placeholder") || "Type a request…";
  textarea.value = origInput.value || "";
  textarea.disabled = origInput.disabled;
  textarea.setAttribute("aria-label", "Prompt request");

  origInput.removeAttribute("id");
  origInput.className = "studio-input-proxy";
  origInput.hidden = true;
  origInput.tabIndex = -1;
  origInput.setAttribute("aria-hidden", "true");

  // Bridge properties on the original <input> reference held by the vendored runtime closure.
  Object.defineProperty(origInput, "value", {
    configurable: true,
    get: () => textarea.value,
    set: (val: unknown) => {
      const next = String(val ?? "");
      textarea.value = next;
      if (!next) {
        resetComposerTextareaSize(textarea);
      } else {
        syncComposerTextareaSize(textarea);
      }
    },
  });
  Object.defineProperty(origInput, "disabled", {
    configurable: true,
    get: () => textarea.disabled,
    set: (val: unknown) => {
      textarea.disabled = Boolean(val);
    },
  });
  Object.defineProperty(origInput, "placeholder", {
    configurable: true,
    get: () => textarea.placeholder,
    set: (val: unknown) => {
      textarea.placeholder = String(val ?? "");
    },
  });
  origInput.focus = (focusOpts?: FocusOptions) => {
    textarea.focus(focusOpts);
  };

  // Compact footer row inside the composer box: shortcut hint left, action buttons right.
  const footer = document.createElement("div");
  footer.className = "studio-composer-footer";

  const hint = document.createElement("span");
  hint.className = "studio-composer-hint";
  hint.textContent = "Enter to send · Shift+Enter newline";

  const actions = document.createElement("div");
  actions.className = "studio-composer-actions";

  if (newChatBtn) {
    newChatBtn.removeAttribute("style");
    newChatBtn.classList.add("studio-btn-secondary");
    applyButtonIconAndLabel(newChatBtn, STUDIO_ICONS.newChat, "New chat");
    actions.appendChild(newChatBtn);
  }
  if (stopButton) {
    stopButton.classList.add("studio-btn-danger");
    applyButtonIconAndLabel(stopButton, STUDIO_ICONS.stop, "Stop");
    actions.appendChild(stopButton);
  }
  sendBtn.classList.add("studio-btn-primary");
  applyButtonIconAndLabel(sendBtn, STUDIO_ICONS.send, sendBtn.textContent || "Send");
  actions.appendChild(sendBtn);

  // Preserve the inline SVG icon whenever the runtime updates #ns-send textContent ("Send" <-> "Update").
  let syncingSendLabel = false;
  const syncSendIcon = () => {
    if (syncingSendLabel) return;
    const hasSvg = Boolean(sendBtn.querySelector("svg.studio-btn-icon"));
    const curText = (sendBtn.textContent || "Send").trim() || "Send";
    if (!hasSvg) {
      syncingSendLabel = true;
      applyButtonIconAndLabel(sendBtn, STUDIO_ICONS.send, curText);
      syncingSendLabel = false;
    }
  };
  if (typeof MutationObserver === "function") {
    const obs = new MutationObserver(() => syncSendIcon());
    obs.observe(sendBtn, { childList: true, characterData: true, subtree: true });
  }

  footer.append(hint, actions);
  inputBar.insertBefore(textarea, origInput);
  inputBar.appendChild(footer);

  resetComposerTextareaSize(textarea);

  textarea.addEventListener("input", () => {
    syncComposerTextareaSize(textarea);
  });

  textarea.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      textarea.blur();
      return;
    }
    if (event.key !== "Enter") return;
    if (event.isComposing || event.keyCode === 229) return;
    if (event.shiftKey) {
      if (typeof queueMicrotask === "function") {
        queueMicrotask(() => syncComposerTextareaSize(textarea));
      }
      return;
    }
    const turnActive = inputBar.dataset.turnActive === "true";
    if (
      shouldComposerSubmit(event, {
        turnActive,
        disabled: textarea.disabled || sendBtn.disabled,
        value: textarea.value,
      })
    ) {
      event.preventDefault();
      event.stopPropagation();
      sendBtn.click();
    } else if (!turnActive && !textarea.value.trim()) {
      event.preventDefault();
    }
  });

  newChatBtn?.addEventListener("click", () => {
    textarea.value = "";
    resetComposerTextareaSize(textarea);
  });

  return {
    textarea,
    syncSize: () => syncComposerTextareaSize(textarea),
    resetSize: () => resetComposerTextareaSize(textarea),
  };
}
