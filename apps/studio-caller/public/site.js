// Minimal Open Agentic Web caller mount with consent-card focus and local-sample UI.

const GREETING =
  "I can read your product-shot brief here and, after your permission on the consent card, ask Redolt Studio across origins to validate YAML, inspect parametric models, or prepare a confirmed scene update.";

function needsKey(engine) {
  return (
    !engine.mockLLM &&
    !engine.publisherFundedLLM &&
    (!engine.byokKey || engine.byokKey === "demo")
  );
}

function keepFocusInChat() {
  const input = document.getElementById("ns-input");
  if (input && typeof input.focus === "function") {
    input.focus();
  }
}

function focusConsentCard() {
  const cards = document.querySelectorAll("#ns-msgs .ns-consent");
  const card = cards[cards.length - 1];
  const title = card ? card.querySelector(".ns-consent-title") : null;
  if (!title) return;
  card.setAttribute("role", "group");
  card.setAttribute("aria-label", title.textContent || "Partner consent");
  const active = document.activeElement;
  if (active && active !== document.body && !active.closest("#agent-app")) {
    return;
  }
  title.tabIndex = -1;
  title.focus();
}

async function bootCaller() {
  const statusEl = document.getElementById("assistant-status");
  const siteBase = new URL("./", import.meta.url).href;

  try {
    const { boot } = await import("./runtime/index.js");
    const booted = await boot("#agent-app", {
      originUrl: siteBase,
      sandboxWorkerUrl: new URL("runtime/sandbox-worker.js", siteBase).href,
    });

    const defaultConsent = booted.engine.onConsent;
    booted.engine.onConsent = async (info) => {
      const answerPromise = defaultConsent(info);
      focusConsentCard();
      const decision = await answerPromise;
      keepFocusInChat();
      return decision;
    };

    const keyMissing = needsKey(booted.engine);
    if (statusEl) {
      statusEl.textContent = keyMissing
        ? "Assistant needs your AI provider key. Add it in AI model settings below."
        : "Assistant connected.";
      statusEl.hidden = !keyMissing;
    }

    if (!keyMissing) {
      const first = document.querySelector("#ns-msgs .ns-msg.bot");
      if (first) {
        first.textContent = GREETING;
      }
    }
  } catch (error) {
    if (statusEl) {
      statusEl.textContent = "Assistant failed to load.";
    }
    console.error("Caller assistant boot failed:", error);
  }
}

function wireBriefForm() {
  const usePromptBtn = document.getElementById("ask-brief-btn");
  const briefInput = document.getElementById("brief-input");
  usePromptBtn?.addEventListener("click", () => {
    const chatInput = document.getElementById("ns-input");
    if (chatInput && "value" in chatInput && briefInput && "value" in briefInput) {
      chatInput.value = briefInput.value.trim();
      chatInput.dispatchEvent(new Event("input", { bubbles: true }));
      chatInput.focus();
    }
  });
}

wireBriefForm();
void bootCaller();
