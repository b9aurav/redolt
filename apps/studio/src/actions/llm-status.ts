/**
 * Shared LLM connection status state machine for Redolt Studio.
 * Decouples saved credential state from transient request failures so both the
 * Assistant header badge and the Navbar `Model` pill render consistent, non-truncating
 * labels with rich hover tooltips.
 */

export type LlmConnectionStatusKind =
  | "no_key"
  | "ready"
  | "connected"
  | "timed_out"
  | "call_failed"
  | "invalid_key"
  | "mock";

export type LlmStatusTone = "neutral" | "warn" | "ok" | "err";

export interface LlmRenderedStatus {
  kind: LlmConnectionStatusKind;
  assistantText: string;
  assistantTone: LlmStatusTone;
  navbarText: string;
  navbarTone: LlmStatusTone;
  tooltip: string;
}

export interface LlmStatusInit {
  hasKey: boolean;
  isMock?: boolean;
  provider?: string;
  model?: string;
}

export function formatProviderName(rawUrlOrHost?: string | null): string {
  const raw = String(rawUrlOrHost || "").trim();
  if (!raw || raw === "browser://mock") return "Built-in";
  let host = raw.toLowerCase();
  try {
    host = new URL(raw).hostname.toLowerCase();
  } catch {
    host = raw.replace(/^https?:\/\//i, "").split("/")[0].toLowerCase();
  }
  if (!host) return "Provider";
  if (host.includes("openrouter")) return "OpenRouter";
  if (host.includes("generativelanguage.googleapis.com")) return "Google AI Studio";
  if (host.includes("openai.com")) return "OpenAI";
  if (host.includes("anthropic.com")) return "Anthropic";
  if (host.includes("groq.com")) return "Groq";
  if (host.includes("otari.ai")) return "Otari";
  if (host === "localhost" || host === "127.0.0.1") return "Local endpoint";
  return host;
}

export function isAuthFailureStatus(httpStatus: number | null | undefined, errorText?: unknown): boolean {
  if (httpStatus === 401 || httpStatus === 403) return true;
  if (httpStatus !== undefined && httpStatus !== null && httpStatus !== 401 && httpStatus !== 403) {
    return false;
  }
  const msg = String(errorText ?? "");
  return /\bHTTP\s*(401|403)\b|\((401|403)\)/i.test(msg);
}

export function isTimeoutErrorLike(err: unknown): boolean {
  const msg = String(err ?? "");
  return /\b(?:60|90|180)\s*seconds|TimeoutError|timed out/i.test(msg);
}

export function isUserStopAbortLike(err: unknown): boolean {
  const msg = String(err ?? "");
  return /stopped by user|new_chat/i.test(msg);
}

export class LlmStatusController {
  private hasKey: boolean;
  private isMock: boolean;
  private verifiedConnected = false;
  private kind: LlmConnectionStatusKind;
  private provider: string;
  private model: string;
  private lastStatusDetail: string;

  constructor(init: LlmStatusInit = { hasKey: false }) {
    this.hasKey = Boolean(init.hasKey);
    this.isMock = Boolean(init.isMock);
    this.provider = init.provider ? formatProviderName(init.provider) : "";
    this.model = String(init.model || "").trim();
    this.kind = this.isMock ? "mock" : this.hasKey ? "ready" : "no_key";
    this.lastStatusDetail = this.isMock
      ? "Mock LLM"
      : this.hasKey
        ? "Key saved, not yet called"
        : "No API key saved";
  }

  setCredentials(opts: {
    hasKey: boolean;
    isMock?: boolean;
    provider?: string;
    model?: string;
    resetTransient?: boolean;
  }): void {
    const keyChanged = this.hasKey !== opts.hasKey || Boolean(opts.isMock) !== this.isMock;
    this.hasKey = Boolean(opts.hasKey);
    this.isMock = Boolean(opts.isMock);
    if (opts.provider !== undefined) {
      this.provider = opts.provider ? formatProviderName(opts.provider) : "";
    }
    if (opts.model !== undefined) {
      this.model = String(opts.model || "").trim();
    }

    if (this.isMock) {
      this.verifiedConnected = false;
      this.kind = "mock";
      this.lastStatusDetail = "Mock LLM";
      return;
    }

    if (!this.hasKey) {
      this.verifiedConnected = false;
      this.kind = "no_key";
      this.lastStatusDetail = "No API key saved";
      return;
    }

    if (keyChanged || opts.resetTransient) {
      this.verifiedConnected = false;
      this.kind = "ready";
      this.lastStatusDetail = "Key saved, not yet called";
    }
  }

  resetForSetupChange(opts: { hasKey: boolean; provider?: string; model?: string }): void {
    this.setCredentials({
      hasKey: opts.hasKey,
      isMock: false,
      provider: opts.provider,
      model: opts.model,
      resetTransient: true,
    });
  }

  recordSuccess(info?: { httpStatus?: number | null; provider?: string; model?: string }): void {
    if (info?.provider) this.provider = formatProviderName(info.provider);
    if (info?.model) this.model = String(info.model).trim();
    if (this.isMock) {
      this.kind = "mock";
      this.lastStatusDetail = "Mock LLM";
      return;
    }
    this.hasKey = true;
    this.verifiedConnected = true;
    this.kind = "connected";
    const code = info?.httpStatus ?? 200;
    this.lastStatusDetail = `HTTP ${code} OK`;
  }

  recordFailure(info: {
    httpStatus?: number | null;
    error?: unknown;
    provider?: string;
    model?: string;
    userStopped?: boolean;
  }): void {
    if (info.provider) this.provider = formatProviderName(info.provider);
    if (info.model) this.model = String(info.model).trim();

    if (info.userStopped || isUserStopAbortLike(info.error)) {
      this.restoreBaseline("Stopped by user");
      return;
    }
    if (!this.hasKey && !isAuthFailureStatus(info.httpStatus, info.error)) {
      this.kind = this.isMock ? "mock" : "no_key";
      return;
    }

    if (isAuthFailureStatus(info.httpStatus, info.error)) {
      this.verifiedConnected = false;
      this.kind = "invalid_key";
      const code = info.httpStatus ?? 401;
      this.lastStatusDetail = `HTTP ${code} — Check API key`;
      return;
    }

    if (isTimeoutErrorLike(info.error)) {
      this.kind = "timed_out";
      this.lastStatusDetail = "Request timed out";
      return;
    }

    this.kind = "call_failed";
    if (typeof info.httpStatus === "number" && info.httpStatus > 0) {
      this.lastStatusDetail = `HTTP ${info.httpStatus}`;
    } else {
      const msg = String(info.error ?? "").trim();
      this.lastStatusDetail = msg ? msg.slice(0, 120) : "Request failed";
    }
  }

  restoreBaseline(detail?: string): void {
    if (this.isMock) {
      this.kind = "mock";
    } else if (!this.hasKey) {
      this.kind = "no_key";
    } else if (this.verifiedConnected) {
      this.kind = "connected";
    } else {
      this.kind = "ready";
    }
    if (detail) {
      this.lastStatusDetail = detail;
    }
  }

  getRendered(): LlmRenderedStatus {
    const parts = [this.provider || "Provider", this.model || "default", this.lastStatusDetail].filter(
      Boolean,
    );
    const tooltip = parts.join(" · ");

    switch (this.kind) {
      case "no_key":
        return {
          kind: "no_key",
          assistantText: "No key",
          assistantTone: "neutral",
          navbarText: "Model · key needed",
          navbarTone: "neutral",
          tooltip,
        };
      case "ready":
        return {
          kind: "ready",
          assistantText: "Ready",
          assistantTone: "warn",
          navbarText: "Model · configured",
          navbarTone: "warn",
          tooltip,
        };
      case "connected":
        return {
          kind: "connected",
          assistantText: "Connected",
          assistantTone: "ok",
          navbarText: "Model · connected",
          navbarTone: "ok",
          tooltip,
        };
      case "timed_out":
        return {
          kind: "timed_out",
          assistantText: "Timed out",
          assistantTone: "warn",
          navbarText: this.verifiedConnected ? "Model · connected" : "Model · configured",
          navbarTone: this.verifiedConnected ? "ok" : "warn",
          tooltip,
        };
      case "call_failed":
        return {
          kind: "call_failed",
          assistantText: "Call failed",
          assistantTone: "warn",
          navbarText: "Model · configured",
          navbarTone: "warn",
          tooltip,
        };
      case "invalid_key":
        return {
          kind: "invalid_key",
          assistantText: "Invalid key",
          assistantTone: "err",
          navbarText: "Model · invalid key",
          navbarTone: "err",
          tooltip,
        };
      case "mock":
        return {
          kind: "mock",
          assistantText: "Mock",
          assistantTone: "err",
          navbarText: "Model · mock",
          navbarTone: "err",
          tooltip,
        };
    }
  }
}
