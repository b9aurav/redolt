/**
 * Navbar `Examples` popover menu controller for Redolt Studio.
 * Replaces the stale `<select>` + `Load` pair so the navbar button label always
 * remains "Examples" even after switching to New Scene or custom files.
 */

export interface ExamplesMenuOptions {
  buttonEl: HTMLButtonElement;
  popoverEl: HTMLElement;
  examples: string[];
  onSelect: (exampleKey: string) => void | Promise<void>;
  documentTarget?: Document;
}

export interface ExamplesMenuController {
  isOpen: () => boolean;
  setOpen: (open: boolean) => void;
  setExamples: (keys: string[]) => void;
  destroy: () => void;
}

export function createExamplesMenuController(
  opts: ExamplesMenuOptions,
): ExamplesMenuController {
  const { buttonEl, popoverEl, onSelect } = opts;
  const doc = opts.documentTarget ?? (typeof document !== "undefined" ? document : undefined);
  let currentExamples = [...opts.examples];
  let open = false;

  const setOpen = (nextOpen: boolean) => {
    open = Boolean(nextOpen);
    popoverEl.hidden = !open;
    buttonEl.setAttribute("aria-expanded", open ? "true" : "false");
  };

  const renderItems = () => {
    const itemEls: HTMLElement[] = [];
    for (const key of currentExamples) {
      const btn = (doc ? doc.createElement("button") : buttonEl.ownerDocument.createElement("button")) as HTMLButtonElement;
      btn.type = "button";
      btn.className = "examples-menu-item";
      btn.setAttribute("role", "menuitem");
      btn.dataset.exampleKey = key;
      btn.textContent = key;
      btn.addEventListener("click", () => {
        setOpen(false);
        void onSelect(key);
      });
      itemEls.push(btn);
    }
    popoverEl.replaceChildren(...itemEls);
  };

  const onButtonClick = () => {
    setOpen(!open);
  };

  const onDocPointerDown = (event: Event) => {
    if (!open) return;
    const target = event.target as Node | null;
    if (!target) return;
    if (popoverEl.contains(target) || buttonEl.contains(target)) return;
    setOpen(false);
  };

  const onDocKeyDown = (event: Event) => {
    if (!open) return;
    const key = (event as KeyboardEvent).key;
    if (key === "Escape") {
      (event as KeyboardEvent).preventDefault?.();
      setOpen(false);
      buttonEl.focus?.();
    }
  };

  buttonEl.addEventListener("click", onButtonClick);
  doc?.addEventListener("pointerdown", onDocPointerDown);
  doc?.addEventListener("keydown", onDocKeyDown);

  renderItems();
  setOpen(false);

  return {
    isOpen: () => open,
    setOpen,
    setExamples: (keys: string[]) => {
      currentExamples = [...keys];
      renderItems();
    },
    destroy: () => {
      buttonEl.removeEventListener("click", onButtonClick);
      doc?.removeEventListener("pointerdown", onDocPointerDown);
      doc?.removeEventListener("keydown", onDocKeyDown);
    },
  };
}
