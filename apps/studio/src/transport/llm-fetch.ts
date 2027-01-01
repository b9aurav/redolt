/**
 * Provider-agnostic BYOK Chat Completions fetch guard & stream assembler for Redolt Studio.
 * - Zero hostname checks: applies uniformly across OpenRouter, Google AI Studio,
 *   OpenAI, localhost, and arbitrary OpenAI-compatible endpoints.
 * - Sends `stream: true`, `max_tokens: 8192`, and `reasoning_effort: "low"` (when omitted),
 *   never injects hardcoded `temperature`, and never auto-retries `401`/`402`/`403`/`429`/`5xx`.
 * - Enforces a 60s TTFT / idle-chunk watchdog timer (reset whenever a chunk arrives),
 *   composed cleanly with the 180s active run budget and Stop AbortSignal.
 * - Parses SSE (`data:` chunks until `[DONE]`) and falls back cleanly on `application/json`
 *   (or HTTP 400 `stream` rejection via the `(endpoint, model)` capability cache).
 * - Preserves unknown provider fields (`reasoning_content`, `reasoning`, `extra_content`,
 *   per-tool-call `extra_content`) across multi-turn tool calls, and logs full HTTP/payload
 *   diagnostics (`httpStatus`, `streamed`, `fallbackRetried`, sanitized error snippet, and
 *   exact outgoing `requestPayload` keys) to `EXECUTION LOG`.
 */

export const DEFAULT_BYOK_MAX_TOKENS = 8192;
export const DEFAULT_BYOK_REASONING_EFFORT = "low" as const;
export const LLM_CALL_TIMEOUT_MS = 60_000;
export const LLM_CALL_TIMEOUT_MESSAGE =
  "The AI model did not respond within 60 seconds on this step. Try again or switch to a faster model in ⚙ AI model settings.";
const MAX_ERROR_SNIPPET_CHARS = 500;

export type UnsupportedLlmParam = "reasoning_effort" | "max_tokens" | "stream";

export interface AssembledToolCall {
  id?: string;
  type?: string;
  function: {
    name: string;
    arguments: string;
    [key: string]: unknown;
  };
  [key: string]: unknown;
}

export interface AssembledAssistantMessage {
  role: "assistant";
  content: string | null;
  tool_calls?: AssembledToolCall[];
  reasoning_content?: unknown;
  reasoning?: unknown;
  extra_content?: unknown;
  [key: string]: unknown;
}

export interface AssembledChatCompletion {
  message: AssembledAssistantMessage;
  finishReason: string | null;
  usage: unknown;
  model: string | null;
}

export interface LlmRequestMeta {
  url: string;
  model?: string;
  stream?: boolean;
  max_tokens?: number;
  reasoning_effort?: unknown;
  temperature?: number;
  httpStatus: number | null;
  streamed: boolean;
  fallbackRetried: boolean;
  errorBodySnippet?: string;
  fallbackStripped?: UnsupportedLlmParam[];
}

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return Boolean(v) && typeof v === "object" && !Array.isArray(v);
}

function sanitizeErrorSnippet(raw: string, maxLen = MAX_ERROR_SNIPPET_CHARS): string {
  const scrubbed = String(raw || "")
    .replace(/(Bearer\s+)[A-Za-z0-9._-]+/gi, "$1<redacted>")
    .replace(/\b(sk-[A-Za-z0-9_-]{8,}|AIza[A-Za-z0-9_-]{12,})\b/g, "<redacted>")
    .replace(/\s+/g, " ")
    .trim();
  if (!scrubbed) return "";
  return scrubbed.length > maxLen ? `${scrubbed.slice(0, maxLen - 1)}…` : scrubbed;
}

export function normalizeEndpointKey(rawUrl: string): string {
  const trimmed = String(rawUrl || "").trim();
  if (!trimmed) return "";
  try {
    const parsed = new URL(trimmed, "https://localhost");
    const origin = parsed.origin === "null" ? "" : parsed.origin.toLowerCase();
    const pathname = parsed.pathname.replace(/\/+$/, "");
    return `${origin}${pathname}`;
  } catch {
    return trimmed.replace(/[?#].*$/, "").replace(/\/+$/, "").toLowerCase();
  }
}

export function buildCapabilityCacheKey(endpoint: string, model: unknown): string {
  const normEndpoint = normalizeEndpointKey(endpoint);
  const normModel = typeof model === "string" ? model.trim().toLowerCase() : "";
  return `${normEndpoint}::${normModel}`;
}

export class LlmParamCapabilityCache {
  private readonly unsupportedByKey = new Map<string, Set<UnsupportedLlmParam>>();

  getUnsupported(endpoint: string, model: unknown): ReadonlySet<UnsupportedLlmParam> {
    const key = buildCapabilityCacheKey(endpoint, model);
    return this.unsupportedByKey.get(key) ?? EMPTY_PARAM_SET;
  }

  markUnsupported(endpoint: string, model: unknown, param: UnsupportedLlmParam): void {
    const key = buildCapabilityCacheKey(endpoint, model);
    let set = this.unsupportedByKey.get(key);
    if (!set) {
      set = new Set<UnsupportedLlmParam>();
      this.unsupportedByKey.set(key, set);
    }
    set.add(param);
  }

  clear(): void {
    this.unsupportedByKey.clear();
  }
}

const EMPTY_PARAM_SET: ReadonlySet<UnsupportedLlmParam> = new Set<UnsupportedLlmParam>();

export function buildLlmTracePayload(meta: LlmRequestMeta): Record<string, unknown> {
  const payload: Record<string, unknown> = {};
  if (meta.model !== undefined) {
    payload.model = meta.model;
  }
  if (meta.stream !== undefined) {
    payload.stream = meta.stream;
  }
  if (meta.max_tokens !== undefined) {
    payload.max_tokens = meta.max_tokens;
  }
  if (meta.reasoning_effort !== undefined) {
    payload.reasoning_effort = meta.reasoning_effort;
  }
  if (meta.temperature !== undefined) {
    payload.temperature = meta.temperature;
  }
  if (meta.fallbackStripped && meta.fallbackStripped.length > 0) {
    payload.fallback_stripped = [...meta.fallbackStripped];
  }
  return payload;
}

export function attachLlmMetaToTrace(
  trace: { spans?: Map<string, Record<string, unknown>> } | undefined,
  meta: LlmRequestMeta,
): boolean {
  const spans = trace?.spans;
  if (!spans) return false;
  let latestSpan: Record<string, unknown> | null = null;
  for (const span of spans.values()) {
    if (span.kind === "model_call" && span.status === "running") {
      latestSpan = span;
    }
  }
  if (!latestSpan) return false;
  latestSpan.requestPayload = buildLlmTracePayload(meta);
  latestSpan.httpStatus = meta.httpStatus;
  latestSpan.streamed = meta.streamed;
  latestSpan.fallbackRetried = meta.fallbackRetried;
  if (meta.errorBodySnippet) {
    latestSpan.responseText = meta.errorBodySnippet;
  }
  return true;
}

export function isChatCompletionsRequest(
  rawUrl: string,
  parsedBody?: Record<string, unknown> | null,
): boolean {
  try {
    const parsed = new URL(rawUrl, "https://localhost");
    const pathname = parsed.pathname.replace(/\/+$/, "").toLowerCase();
    if (pathname.endsWith("/chat/completions")) {
      return true;
    }
  } catch {
    if (
      String(rawUrl || "")
        .replace(/[?#].*$/, "")
        .replace(/\/+$/, "")
        .toLowerCase()
        .endsWith("/chat/completions")
    ) {
      return true;
    }
  }
  return Boolean(
    parsedBody &&
      Array.isArray(parsedBody.messages) &&
      typeof parsedBody.model === "string",
  );
}

export function prepareByokChatPayload(
  payload: Record<string, unknown>,
  unsupported?: ReadonlySet<UnsupportedLlmParam>,
  maxTokensCap = DEFAULT_BYOK_MAX_TOKENS,
): Record<string, unknown> {
  const next: Record<string, unknown> = { ...payload };

  // Never inject a hardcoded temperature; only preserve explicit caller temperature.
  if (payload.temperature === undefined) {
    delete next.temperature;
  }

  if (unsupported?.has("stream")) {
    delete next.stream;
  } else if (payload.stream === undefined) {
    next.stream = true;
  }

  if (unsupported?.has("max_tokens")) {
    delete next.max_tokens;
  } else {
    const rawMax = payload.max_tokens;
    if (typeof rawMax === "number" && Number.isFinite(rawMax) && rawMax > 0) {
      next.max_tokens = Math.min(Math.floor(rawMax), maxTokensCap);
    } else if (rawMax === undefined) {
      next.max_tokens = maxTokensCap;
    }
  }

  if (unsupported?.has("reasoning_effort")) {
    delete next.reasoning_effort;
  } else if (payload.reasoning_effort === undefined) {
    next.reasoning_effort = DEFAULT_BYOK_REASONING_EFFORT;
  }

  return next;
}

export function prepareByokChatRequestBody(
  rawBody: unknown,
  urlStr: string,
  unsupported?: ReadonlySet<UnsupportedLlmParam>,
): { body: string; parsed: Record<string, unknown> } | null {
  if (typeof rawBody !== "string" || !rawBody.trim()) return null;
  try {
    const parsed = JSON.parse(rawBody) as unknown;
    if (!isPlainObject(parsed)) {
      return null;
    }
    if (!isChatCompletionsRequest(urlStr, parsed)) {
      return null;
    }
    const next = prepareByokChatPayload(parsed, unsupported);
    return { body: JSON.stringify(next), parsed: next };
  } catch {
    return null;
  }
}

function mergeExtensionValue(prev: unknown, incoming: unknown): unknown {
  if (incoming === undefined) return prev;
  if (typeof incoming === "string") {
    return `${typeof prev === "string" ? prev : ""}${incoming}`;
  }
  if (isPlainObject(incoming)) {
    const base = isPlainObject(prev) ? { ...prev } : {};
    for (const [k, v] of Object.entries(incoming)) {
      base[k] = mergeExtensionValue(base[k], v);
    }
    return base;
  }
  return incoming;
}

function selectToolCallSlot(
  toolCalls: AssembledToolCall[],
  piece: Record<string, unknown>,
  slots: { byIndex: Map<number | null, number>; byId: Map<string, number> },
): number {
  const index = typeof piece.index === "number" && Number.isInteger(piece.index) ? piece.index : null;
  const pieceId = typeof piece.id === "string" && piece.id ? piece.id : undefined;
  const pieceFn = isPlainObject(piece.function) ? piece.function : undefined;
  const pieceFnName = typeof pieceFn?.name === "string" ? pieceFn.name : undefined;

  let slot = pieceId ? slots.byId.get(pieceId) : undefined;
  if (slot === undefined) {
    slot = slots.byIndex.get(index);
    const call = slot === undefined ? undefined : toolCalls[slot];
    const secondName = Boolean(index === null && pieceFnName && call?.function?.name);
    if (slot === undefined || !call || (pieceId && call.id) || secondName) {
      slot = index !== null && !toolCalls[index] ? index : toolCalls.length;
    }
  }
  const resolvedSlot = slot;
  slots.byIndex.set(index, resolvedSlot);
  if (pieceId) slots.byId.set(pieceId, resolvedSlot);
  return resolvedSlot;
}

const STANDARD_DELTA_KEYS = new Set(["role", "content", "tool_calls"]);
const STANDARD_TC_KEYS = new Set(["index", "id", "type", "function"]);
const STANDARD_MSG_KEYS = new Set(["role", "content", "tool_calls"]);

export interface SseChatAssembler {
  pushBytes: (chunkText: string) => void;
  pushChunk: (jsonObj: unknown) => void;
  finish: () => AssembledChatCompletion;
}

export function createSseChatAssembler(): SseChatAssembler {
  const decoderTextState = { buf: "" };
  let content = "";
  let sawContent = false;
  const toolCalls: AssembledToolCall[] = [];
  const slots = { byIndex: new Map<number | null, number>(), byId: new Map<string, number>() };
  const messageExtensions: Record<string, unknown> = {};
  let finishReason: string | null = null;
  let usage: unknown = null;
  let model: string | null = null;

  const pushChunk = (jsonObj: unknown) => {
    if (!isPlainObject(jsonObj)) return;
    if (typeof jsonObj.model === "string" && jsonObj.model) model = jsonObj.model;
    if (jsonObj.usage !== undefined && jsonObj.usage !== null) usage = jsonObj.usage;
    const choices = Array.isArray(jsonObj.choices) ? jsonObj.choices : null;
    const choice = choices && isPlainObject(choices[0]) ? choices[0] : null;
    if (!choice) return;
    if (typeof choice.finish_reason === "string" && choice.finish_reason) {
      finishReason = choice.finish_reason;
    }

    const delta = isPlainObject(choice.delta)
      ? choice.delta
      : isPlainObject(choice.message)
        ? choice.message
        : null;
    if (!delta) return;

    if (typeof delta.content === "string" && delta.content.length > 0) {
      content += delta.content;
      sawContent = true;
    }

    if (Array.isArray(delta.tool_calls)) {
      for (const rawTc of delta.tool_calls) {
        if (!isPlainObject(rawTc)) continue;
        const idx = selectToolCallSlot(toolCalls, rawTc, slots);
        if (!toolCalls[idx]) {
          toolCalls[idx] = {
            id: typeof rawTc.id === "string" ? rawTc.id : undefined,
            type: typeof rawTc.type === "string" ? rawTc.type : "function",
            function: { name: "", arguments: "" },
          };
        }
        const target = toolCalls[idx];
        if (typeof rawTc.id === "string" && rawTc.id) target.id = rawTc.id;
        if (typeof rawTc.type === "string" && rawTc.type) target.type = rawTc.type;
        if (isPlainObject(rawTc.function)) {
          if (typeof rawTc.function.name === "string") {
            target.function.name += rawTc.function.name;
          }
          if (typeof rawTc.function.arguments === "string") {
            target.function.arguments += rawTc.function.arguments;
          }
          for (const [fk, fv] of Object.entries(rawTc.function)) {
            if (fk !== "name" && fk !== "arguments") {
              target.function[fk] = mergeExtensionValue(target.function[fk], fv);
            }
          }
        }
        for (const [tk, tv] of Object.entries(rawTc)) {
          if (!STANDARD_TC_KEYS.has(tk)) {
            target[tk] = mergeExtensionValue(target[tk], tv);
          }
        }
      }
    }

    // Preserve message-level extensions (e.g., reasoning_content, reasoning, extra_content)
    for (const [mk, mv] of Object.entries(delta)) {
      if (!STANDARD_DELTA_KEYS.has(mk)) {
        messageExtensions[mk] = mergeExtensionValue(messageExtensions[mk], mv);
      }
    }
  };

  const processLine = (line: string) => {
    const trimmed = line.trim();
    if (!trimmed || !trimmed.startsWith("data:")) return;
    const payload = trimmed.slice(5).trim();
    if (!payload || payload === "[DONE]") return;
    try {
      pushChunk(JSON.parse(payload));
    } catch {
      // Ignore malformed SSE keep-alive/comment lines
    }
  };

  const pushBytes = (chunkText: string) => {
    if (!chunkText) return;
    decoderTextState.buf += chunkText;
    let nl = decoderTextState.buf.indexOf("\n");
    while (nl >= 0) {
      const line = decoderTextState.buf.slice(0, nl);
      decoderTextState.buf = decoderTextState.buf.slice(nl + 1);
      processLine(line);
      nl = decoderTextState.buf.indexOf("\n");
    }
  };

  const finish = (): AssembledChatCompletion => {
    if (decoderTextState.buf.trim()) {
      processLine(decoderTextState.buf);
      decoderTextState.buf = "";
    }
    const finalToolCalls = toolCalls
      .filter(Boolean)
      .map((tc) => ({
        ...tc,
        function: {
          ...tc.function,
          arguments:
            typeof tc.function.arguments === "string" && tc.function.arguments.trim()
              ? tc.function.arguments
              : "{}",
        },
      }));
    const message: AssembledAssistantMessage = {
      role: "assistant",
      content: sawContent ? content : null,
      ...(finalToolCalls.length > 0 ? { tool_calls: finalToolCalls } : {}),
      ...messageExtensions,
    };
    return { message, finishReason, usage, model };
  };

  return { pushBytes, pushChunk, finish };
}

export function parseSseChatCompletion(rawSse: string): AssembledChatCompletion {
  const assembler = createSseChatAssembler();
  assembler.pushBytes(rawSse);
  return assembler.finish();
}

export function parseJsonChatCompletion(rawJson: unknown): AssembledChatCompletion {
  if (!isPlainObject(rawJson)) {
    return {
      message: { role: "assistant", content: null },
      finishReason: null,
      usage: null,
      model: null,
    };
  }
  const model = typeof rawJson.model === "string" ? rawJson.model : null;
  const usage = rawJson.usage ?? null;
  const choices = Array.isArray(rawJson.choices) ? rawJson.choices : [];
  const choice = isPlainObject(choices[0]) ? choices[0] : null;
  const finishReason =
    choice && typeof choice.finish_reason === "string" ? choice.finish_reason : null;
  const msgRaw = choice && isPlainObject(choice.message) ? choice.message : {};

  const message: AssembledAssistantMessage = {
    role: "assistant",
    content: typeof msgRaw.content === "string" ? msgRaw.content : null,
  };
  if (Array.isArray(msgRaw.tool_calls) && msgRaw.tool_calls.length > 0) {
    message.tool_calls = msgRaw.tool_calls
      .filter(isPlainObject)
      .map((tc) => {
        const fnRaw = isPlainObject(tc.function) ? tc.function : {};
        const cloneTc: AssembledToolCall = {
          ...tc,
          id: typeof tc.id === "string" ? tc.id : undefined,
          type: typeof tc.type === "string" ? tc.type : "function",
          function: {
            ...fnRaw,
            name: typeof fnRaw.name === "string" ? fnRaw.name : "",
            arguments:
              typeof fnRaw.arguments === "string" && fnRaw.arguments.trim()
                ? fnRaw.arguments
                : "{}",
          },
        };
        return cloneTc;
      });
  }
  for (const [k, v] of Object.entries(msgRaw)) {
    if (!STANDARD_MSG_KEYS.has(k) && v !== undefined) {
      message[k] = v;
    }
  }
  return { message, finishReason, usage, model };
}

function toolCallGroupKey(toolCalls: Array<Record<string, unknown>>): string {
  return toolCalls
    .map((tc, i) => {
      const id = typeof tc.id === "string" && tc.id ? tc.id : `#${i}`;
      const fn = isPlainObject(tc.function) ? tc.function : undefined;
      const name = typeof fn?.name === "string" ? fn.name : "";
      return `${id}:${name}`;
    })
    .join("|");
}

export class AssistantExtensionStore {
  private readonly msgExtByTurnKey = new Map<string, Record<string, unknown>>();
  private readonly tcExtById = new Map<string, Record<string, unknown>>();

  recordCompletion(completion: AssembledChatCompletion): void {
    const msg = completion.message;
    const toolCalls = Array.isArray(msg.tool_calls) ? msg.tool_calls : [];
    const msgExtensions: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(msg)) {
      if (!STANDARD_MSG_KEYS.has(k) && v !== undefined) {
        msgExtensions[k] = v;
      }
    }
    if (Object.keys(msgExtensions).length > 0 && toolCalls.length > 0) {
      const groupKey = toolCallGroupKey(toolCalls);
      this.msgExtByTurnKey.set(groupKey, msgExtensions);
      while (this.msgExtByTurnKey.size > 64) {
        const firstKey = this.msgExtByTurnKey.keys().next().value;
        if (firstKey === undefined) break;
        this.msgExtByTurnKey.delete(firstKey);
      }
    }
    for (const tc of toolCalls) {
      if (typeof tc.id !== "string" || !tc.id) continue;
      const tcExt: Record<string, unknown> = {};
      for (const [tk, tv] of Object.entries(tc)) {
        if (!STANDARD_TC_KEYS.has(tk) && tv !== undefined) {
          tcExt[tk] = tv;
        }
      }
      if (Object.keys(tcExt).length > 0) {
        this.tcExtById.set(tc.id, tcExt);
        while (this.tcExtById.size > 256) {
          const firstKey = this.tcExtById.keys().next().value;
          if (firstKey === undefined) break;
          this.tcExtById.delete(firstKey);
        }
      }
    }
  }

  rehydrateMessages(messages: unknown[]): unknown[] {
    return messages.map((rawMsg) => {
      if (!isPlainObject(rawMsg)) return rawMsg;
      if (rawMsg.role !== "assistant" || !Array.isArray(rawMsg.tool_calls) || rawMsg.tool_calls.length === 0) {
        return rawMsg;
      }
      const nextMsg: Record<string, unknown> = { ...rawMsg };
      const groupKey = toolCallGroupKey(rawMsg.tool_calls.filter(isPlainObject));
      const storedMsgExt = this.msgExtByTurnKey.get(groupKey);
      if (storedMsgExt) {
        for (const [mk, mv] of Object.entries(storedMsgExt)) {
          if (nextMsg[mk] === undefined) {
            nextMsg[mk] = mv;
          }
        }
      }
      nextMsg.tool_calls = rawMsg.tool_calls.map((rawTc) => {
        if (!isPlainObject(rawTc)) return rawTc;
        const tcId = typeof rawTc.id === "string" ? rawTc.id : "";
        const storedTcExt = tcId ? this.tcExtById.get(tcId) : undefined;
        if (!storedTcExt) return rawTc;
        const nextTc: Record<string, unknown> = { ...rawTc };
        for (const [tk, tv] of Object.entries(storedTcExt)) {
          if (nextTc[tk] === undefined) {
            nextTc[tk] = tv;
          }
        }
        return nextTc;
      });
      return nextMsg;
    });
  }
}

function completionToSseResponse(completion: AssembledChatCompletion, status: number): Response {
  const msg = completion.message;
  const msgExt: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(msg)) {
    if (!STANDARD_MSG_KEYS.has(k) && v !== undefined) {
      msgExt[k] = v;
    }
  }
  const chunk = {
    id: "chatcmpl-studio",
    object: "chat.completion.chunk",
    model: completion.model ?? undefined,
    choices: [
      {
        index: 0,
        delta: {
          role: "assistant",
          ...(msg.content !== null ? { content: msg.content } : {}),
          ...(msg.tool_calls?.length
            ? {
                tool_calls: msg.tool_calls.map((tc, index) => ({
                  index,
                  ...tc,
                })),
              }
            : {}),
          ...msgExt,
        },
        finish_reason: completion.finishReason ?? (msg.tool_calls?.length ? "tool_calls" : "stop"),
      },
    ],
    ...(completion.usage ? { usage: completion.usage } : {}),
  };
  const sseBody = `data: ${JSON.stringify(chunk)}\n\ndata: [DONE]\n\n`;
  return new Response(sseBody, {
    status,
    headers: { "Content-Type": "text/event-stream" },
  });
}

function isMaxTokensRejected400(errorText: string): boolean {
  const text = String(errorText || "");
  if (!/\bmax_tokens\b/i.test(text)) return false;
  return /(unsupported|unknown|unrecognized|invalid|invalid_argument|not\s+allow|extra\s+inputs|unexpected|disallowed|forbidden|max_completion_tokens|use\s+'?max_completion_tokens|not\s+permitted|additional)/i.test(
    text,
  );
}

function isStreamRejected400(errorText: string): boolean {
  const text = String(errorText || "");
  if (!/\bstream(?:ing)?\b/i.test(text)) return false;
  return /(unsupported|unknown|unrecognized|invalid|invalid_argument|not\s+allow|not\s+support|disabled|forbidden|disallowed|must\s+be\s+false)/i.test(
    text,
  );
}

function isUnsupportedParam400(errorText: string): boolean {
  const text = String(errorText || "");
  return /(reasoning_effort|invalid_argument|unsupported|unknown|unrecognized|invalid|not\s+allow|extra\s+inputs|unexpected|disallowed|forbidden|additional\s+properties|not\s+permitted)/i.test(
    text,
  );
}

function selectParamToStripOn400(
  currentPayload: Record<string, unknown>,
  errorText: string,
  alreadyStrippedCount: number,
): UnsupportedLlmParam | null {
  if (currentPayload.max_tokens !== undefined && isMaxTokensRejected400(errorText)) {
    return "max_tokens";
  }
  if (currentPayload.stream !== undefined && isStreamRejected400(errorText)) {
    return "stream";
  }
  if (
    currentPayload.reasoning_effort !== undefined &&
    (isUnsupportedParam400(errorText) || alreadyStrippedCount === 0)
  ) {
    return "reasoning_effort";
  }
  return null;
}

type FetchLike = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

const INSTALLED_MARKER = Symbol.for("redolt.studio.byokLlmFetchWrapped");
const MAX_FALLBACK_RETRIES = 2;

export interface LlmFetchMiddlewareOptions {
  target?: { fetch?: FetchLike };
  capabilityCache?: LlmParamCapabilityCache;
  extensionStore?: AssistantExtensionStore;
  callTimeoutMs?: number;
  getRunSignal?: () => AbortSignal | undefined;
  onRequest?: (meta: LlmRequestMeta) => void;
}

function composeAbortSignals(signals: Array<AbortSignal | undefined>): {
  signal: AbortSignal;
  cleanup: () => void;
} {
  const controller = new AbortController();
  const listeners: Array<{ src: AbortSignal; fn: () => void }> = [];

  for (const src of signals) {
    if (!src) continue;
    if (src.aborted) {
      controller.abort(src.reason);
      break;
    }
    const onAbort = () => controller.abort(src.reason);
    src.addEventListener("abort", onAbort, { once: true });
    listeners.push({ src, fn: onAbort });
  }

  return {
    signal: controller.signal,
    cleanup: () => {
      for (const { src, fn } of listeners) {
        src.removeEventListener("abort", fn);
      }
    },
  };
}

export function installLlmFetchMiddleware(
  opts: LlmFetchMiddlewareOptions = {},
): () => void {
  const target = opts.target ?? (globalThis as unknown as { fetch?: FetchLike });
  const originalFetch = target.fetch;
  if (typeof originalFetch !== "function") {
    return () => {};
  }
  if ((originalFetch as unknown as Record<symbol, unknown>)[INSTALLED_MARKER]) {
    return () => {};
  }

  const cache = opts.capabilityCache ?? new LlmParamCapabilityCache();
  const extStore = opts.extensionStore ?? new AssistantExtensionStore();
  const callTimeoutMs = opts.callTimeoutMs ?? LLM_CALL_TIMEOUT_MS;

  const buildMeta = (
    urlStr: string,
    payload: Record<string, unknown>,
    extra: {
      httpStatus: number | null;
      streamed: boolean;
      fallbackRetried: boolean;
      errorBodySnippet?: string;
      stripped: UnsupportedLlmParam[];
    },
  ): LlmRequestMeta => ({
    url: urlStr,
    model: typeof payload.model === "string" ? payload.model : undefined,
    stream: typeof payload.stream === "boolean" ? payload.stream : undefined,
    max_tokens:
      typeof payload.max_tokens === "number" && Number.isFinite(payload.max_tokens)
        ? payload.max_tokens
        : undefined,
    reasoning_effort: payload.reasoning_effort,
    temperature:
      typeof payload.temperature === "number" && Number.isFinite(payload.temperature)
        ? payload.temperature
        : undefined,
    httpStatus: extra.httpStatus,
    streamed: extra.streamed,
    fallbackRetried: extra.fallbackRetried,
    ...(extra.errorBodySnippet ? { errorBodySnippet: extra.errorBodySnippet } : {}),
    ...(extra.stripped.length > 0 ? { fallbackStripped: [...extra.stripped] } : {}),
  });

  const performAttempt = async (
    urlStr: string,
    input: RequestInfo | URL,
    init: RequestInit | undefined,
    payload: Record<string, unknown>,
    strippedThisCall: UnsupportedLlmParam[],
  ): Promise<{
    kind: "response";
    resp: Response;
  }> => {
    const perCallController = new AbortController();
    const initSignal =
      init?.signal ??
      (typeof Request !== "undefined" && input instanceof Request ? input.signal : undefined);
    const composed = composeAbortSignals([
      initSignal,
      opts.getRunSignal?.(),
      perCallController.signal,
    ]);

    let timedOut = false;
    let watchdogId: ReturnType<typeof setTimeout> | null = null;
    const armWatchdog = () => {
      if (watchdogId !== null) {
        globalThis.clearTimeout(watchdogId);
        watchdogId = null;
      }
      if (Number.isFinite(callTimeoutMs) && callTimeoutMs > 0) {
        watchdogId = globalThis.setTimeout(() => {
          timedOut = true;
          perCallController.abort(new DOMException(LLM_CALL_TIMEOUT_MESSAGE, "TimeoutError"));
        }, callTimeoutMs);
      }
    };
    const cleanupAll = () => {
      if (watchdogId !== null) {
        globalThis.clearTimeout(watchdogId);
        watchdogId = null;
      }
      composed.cleanup();
    };

    const fallbackRetried = strippedThisCall.length > 0;
    opts.onRequest?.(
      buildMeta(urlStr, payload, {
        httpStatus: null,
        streamed: payload.stream === true,
        fallbackRetried,
        stripped: strippedThisCall,
      }),
    );

    armWatchdog();

    let resp: Response;
    try {
      resp = await originalFetch(input, {
        ...init,
        body: JSON.stringify(payload),
        signal: composed.signal,
      });
    } catch (err) {
      cleanupAll();
      const thrown =
        timedOut || (perCallController.signal.aborted && !initSignal?.aborted)
          ? new DOMException(LLM_CALL_TIMEOUT_MESSAGE, "TimeoutError")
          : composed.signal.aborted && composed.signal.reason instanceof Error
            ? composed.signal.reason
            : err;
      opts.onRequest?.(
        buildMeta(urlStr, payload, {
          httpStatus: null,
          streamed: false,
          fallbackRetried,
          errorBodySnippet: sanitizeErrorSnippet(
            thrown instanceof Error ? thrown.message : String(thrown),
          ),
          stripped: strippedThisCall,
        }),
      );
      throw thrown;
    }

    if (composed.signal.aborted) {
      const reason = composed.signal.reason;
      cleanupAll();
      const thrown =
        reason instanceof Error
          ? reason
          : new DOMException(
              timedOut ? LLM_CALL_TIMEOUT_MESSAGE : String(reason || "Request aborted."),
              timedOut ? "TimeoutError" : "AbortError",
            );
      opts.onRequest?.(
        buildMeta(urlStr, payload, {
          httpStatus: resp.status ?? null,
          streamed: false,
          fallbackRetried,
          errorBodySnippet: sanitizeErrorSnippet(thrown.message),
          stripped: strippedThisCall,
        }),
      );
      throw thrown;
    }

    // Non-2xx response: read raw error body for snippet / 400 fallback inspection and never auto-retry 429/5xx
    if (!resp.ok) {
      cleanupAll();
      const errText = await resp.clone().text().catch(() => "");
      opts.onRequest?.(
        buildMeta(urlStr, payload, {
          httpStatus: resp.status,
          streamed: false,
          fallbackRetried,
          errorBodySnippet: sanitizeErrorSnippet(errText),
          stripped: strippedThisCall,
        }),
      );
      return { kind: "response", resp };
    }

    const contentType = (resp.headers?.get?.("content-type") || "").toLowerCase();

    // JSON response fallback (e.g., provider returned application/json even when stream: true,
    // or returned JSON after stream was stripped by 400 fallback)
    if (contentType.includes("application/json")) {
      cleanupAll();
      const rawText = await resp.text();
      let completion: AssembledChatCompletion = {
        message: { role: "assistant", content: null },
        finishReason: null,
        usage: null,
        model: null,
      };
      let parsedJson: unknown = null;
      try {
        parsedJson = JSON.parse(rawText);
        completion = parseJsonChatCompletion(parsedJson);
        extStore.recordCompletion(completion);
      } catch {
        // Ignore unparseable JSON; leave empty completion
      }
      opts.onRequest?.(
        buildMeta(urlStr, payload, {
          httpStatus: resp.status,
          streamed: false,
          fallbackRetried,
          stripped: strippedThisCall,
        }),
      );
      // If caller requested SSE or default runtime Expects SSE (`payload.stream === true` or stream stripped),
      // bridge JSON completion to SSE when runtime reads SSE, unless caller explicitly asked stream: false.
      const nextResp =
        payload.stream === false
          ? new Response(rawText, { status: resp.status, statusText: resp.statusText, headers: resp.headers })
          : completionToSseResponse(completion, resp.status);
      return { kind: "response", resp: nextResp };
    }

    // Streaming SSE response: tee/parse chunks while resetting the 60s idle watchdog on every chunk
    if (contentType.includes("text/event-stream") && resp.body && typeof ReadableStream === "function") {
      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      const assembler = createSseChatAssembler();
      let cleaned = false;

      const finishStreamWatchdog = () => {
        if (cleaned) return;
        cleaned = true;
        composed.signal.removeEventListener("abort", onAbort);
        cleanupAll();
      };

      let onAbort = () => {
        void reader.cancel(composed.signal.reason).catch(() => {});
        finishStreamWatchdog();
      };

      const passThroughStream = new ReadableStream<Uint8Array>({
        start(controller) {
          onAbort = () => {
            const abortErr =
              timedOut || (perCallController.signal.aborted && !initSignal?.aborted)
                ? new DOMException(LLM_CALL_TIMEOUT_MESSAGE, "TimeoutError")
                : composed.signal.reason instanceof Error
                  ? composed.signal.reason
                  : new DOMException("Stream aborted.", "AbortError");
            opts.onRequest?.(
              buildMeta(urlStr, payload, {
                httpStatus: resp.status,
                streamed: true,
                fallbackRetried,
                errorBodySnippet: sanitizeErrorSnippet(abortErr.message),
                stripped: strippedThisCall,
              }),
            );
            try {
              controller.error(abortErr);
            } catch {
              // Stream may already be closed
            }
            void reader.cancel(abortErr).catch(() => {});
            finishStreamWatchdog();
          };
          if (composed.signal.aborted) {
            onAbort();
            return;
          }
          composed.signal.addEventListener("abort", onAbort, { once: true });
        },
        async pull(controller) {
          try {
            const { done, value } = await reader.read();
            if (done) {
              const tail = decoder.decode();
              if (tail) assembler.pushBytes(tail);
              const assembled = assembler.finish();
              extStore.recordCompletion(assembled);
              finishStreamWatchdog();
              opts.onRequest?.(
                buildMeta(urlStr, payload, {
                  httpStatus: resp.status,
                  streamed: true,
                  fallbackRetried,
                  stripped: strippedThisCall,
                }),
              );
              controller.close();
              return;
            }
            if (value && value.byteLength > 0) {
              // Valid bytes arrived: reset the 60s idle-chunk watchdog!
              armWatchdog();
              assembler.pushBytes(decoder.decode(value, { stream: true }));
              controller.enqueue(value);
            }
          } catch (err) {
            finishStreamWatchdog();
            opts.onRequest?.(
              buildMeta(urlStr, payload, {
                httpStatus: resp.status,
                streamed: true,
                fallbackRetried,
                errorBodySnippet: sanitizeErrorSnippet(
                  err instanceof Error ? err.message : String(err),
                ),
                stripped: strippedThisCall,
              }),
            );
            controller.error(err);
          }
        },
        cancel(reason) {
          finishStreamWatchdog();
          return reader.cancel(reason);
        },
      });

      return {
        kind: "response",
        resp: new Response(passThroughStream, {
          status: resp.status,
          statusText: resp.statusText,
          headers: resp.headers,
        }),
      };
    }

    // Minimal response without explicit content-type / body (e.g., simple test stubs)
    cleanupAll();
    opts.onRequest?.(
      buildMeta(urlStr, payload, {
        httpStatus: resp.status,
        streamed: false,
        fallbackRetried,
        stripped: strippedThisCall,
      }),
    );
    return { kind: "response", resp };
  };

  const wrappedFetch: FetchLike = async (input, init) => {
    const urlStr =
      typeof input === "string"
        ? input
        : input instanceof URL
          ? input.href
          : input.url;
    const method = (
      init?.method ??
      (typeof Request !== "undefined" && input instanceof Request ? input.method : "GET")
    ).toUpperCase();

    if (method === "POST" && typeof init?.body === "string") {
      let parsedRaw: Record<string, unknown> | null = null;
      try {
        const candidate = JSON.parse(init.body) as unknown;
        if (isPlainObject(candidate)) {
          parsedRaw = candidate;
        }
      } catch {
        parsedRaw = null;
      }

      if (parsedRaw && isChatCompletionsRequest(urlStr, parsedRaw)) {
        const modelName = parsedRaw.model;
        const withExtensions = Array.isArray(parsedRaw.messages)
          ? { ...parsedRaw, messages: extStore.rehydrateMessages(parsedRaw.messages) }
          : parsedRaw;
        const cachedUnsupported = cache.getUnsupported(urlStr, modelName);
        let currentPayload = prepareByokChatPayload(withExtensions, cachedUnsupported);
        const strippedThisCall: UnsupportedLlmParam[] = [];

        let outcome = await performAttempt(urlStr, input, init, currentPayload, strippedThisCall);

        for (let attempt = 0; attempt < MAX_FALLBACK_RETRIES; attempt += 1) {
          if (outcome.resp.status !== 400) {
            return outcome.resp;
          }
          const errText = await outcome.resp.clone().text().catch(() => "");
          const paramToStrip = selectParamToStripOn400(
            currentPayload,
            errText,
            strippedThisCall.length,
          );
          if (!paramToStrip) {
            return outcome.resp;
          }

          cache.markUnsupported(urlStr, modelName, paramToStrip);
          strippedThisCall.push(paramToStrip);
          currentPayload = { ...currentPayload };
          delete currentPayload[paramToStrip];

          outcome = await performAttempt(urlStr, input, init, currentPayload, strippedThisCall);
        }

        return outcome.resp;
      }
    }

    return originalFetch(input, init);
  };

  (wrappedFetch as unknown as Record<symbol, unknown>)[INSTALLED_MARKER] = true;
  target.fetch = wrappedFetch;

  return () => {
    if (target.fetch === wrappedFetch) {
      target.fetch = originalFetch;
    }
  };
}
