import { validateScenePayloadLimits, validateYamlLimits } from "../worker/limits";
import type {
  CheckResponse,
  CompileResponse,
  Diagnostic,
  ModelInfo,
  SpatialSummary,
  WorkerRequest,
  WorkerResponse,
} from "../worker/protocol";

export type CompilerState = "BOOTING" | "READY" | "RESTARTING";

export interface WorkerLike {
  onmessage: ((event: MessageEvent<WorkerResponse>) => void) | null;
  onerror: ((event: ErrorEvent) => void) | null;
  postMessage: (message: WorkerRequest) => void;
  terminate: () => void;
}

export interface TransportCheckResult {
  ok: boolean;
  valid?: boolean;
  reason?: "E_NOT_READY" | "E_LIMIT_EXCEEDED" | "E_COMPILE_TIMEOUT" | "E_RATE_LIMITED" | "E_INTERNAL";
  retry_after_ms?: number;
  detail?: string;
  diagnostics: Diagnostic[];
  spatialSummary?: SpatialSummary;
  elapsedMs?: number;
}

export interface TransportCompileResult {
  ok: boolean;
  reason?: "E_NOT_READY" | "E_LIMIT_EXCEEDED" | "E_COMPILE_TIMEOUT" | "E_RATE_LIMITED" | "E_INTERNAL";
  retry_after_ms?: number;
  detail?: string;
  ir?: CompileResponse["ir"];
  irJson?: string;
  meshes?: Record<string, ArrayBuffer>;
  diagnostics: Diagnostic[];
  spatialSummary?: SpatialSummary;
  elapsedMs?: number;
}

export interface CallerStorageLike {
  getItem: (key: string) => string | null;
  setItem: (key: string, value: string) => void;
}

export interface StudioTransportOptions {
  baseUrl: string;
  workerFactory?: () => WorkerLike;
  callerStorage?: CallerStorageLike;
  callerStoragePrefix?: string;
  checkTimeoutMs?: number;
  compileTimeoutMs?: number;
  externalMaxChecksPerMinute?: number;
  rateWindowMs?: number;
  backoffBaseMs?: number;
  backoffMaxMs?: number;
  now?: () => number;
}

interface PendingCall {
  kind: "INIT" | "CHECK" | "COMPILE" | "LIST_MODELS";
  caller: string;
  timer: ReturnType<typeof setTimeout> | null;
  resolve: (value: unknown) => void;
}

interface CallerTracker {
  checkTimestamps: number[];
  timeoutStreak: number;
  cooldownUntil: number;
}

export const CHECK_TIMEOUT_MS = 5_000;
export const COMPILE_TIMEOUT_MS = 10_000;
export const COLD_BOOT_RETRY_MS = 2_000;
export const EXTERNAL_RATE_LIMIT_PER_MIN = 6;
export const RATE_WINDOW_MS = 60_000;
export const BACKOFF_BASE_MS = 15_000;
export const BACKOFF_MAX_MS = 60_000;

export class StudioTransport {
  private readonly baseUrl: string;
  private readonly workerFactory: () => WorkerLike;
  private readonly callerStorage?: CallerStorageLike;
  private readonly callerStoragePrefix: string;
  private readonly checkTimeoutMs: number;
  private readonly compileTimeoutMs: number;
  private readonly externalMaxChecksPerMinute: number;
  private readonly rateWindowMs: number;
  private readonly backoffBaseMs: number;
  private readonly backoffMaxMs: number;
  private readonly now: () => number;

  private state: CompilerState = "BOOTING";
  private worker: WorkerLike | null = null;
  private nextId = 1;
  private pending = new Map<string, PendingCall>();
  private callers = new Map<string, CallerTracker>();
  private stateListeners = new Set<(state: CompilerState, detail?: string) => void>();
  private readyWaiters = new Set<() => void>();
  private models: ModelInfo[] = [];
  private pyodideVersion: string | undefined;
  private lastSpatialSummary: SpatialSummary | null = null;
  private disposed = false;

  constructor(options: StudioTransportOptions) {
    this.baseUrl = options.baseUrl;
    this.workerFactory =
      options.workerFactory ??
      (() =>
        new Worker(new URL("../worker/compiler.worker.ts", import.meta.url), {
          type: "module",
        }));
    this.callerStorage = options.callerStorage;
    this.callerStoragePrefix = options.callerStoragePrefix ?? "redolt:caller_guard:";
    this.checkTimeoutMs = options.checkTimeoutMs ?? CHECK_TIMEOUT_MS;
    this.compileTimeoutMs = options.compileTimeoutMs ?? COMPILE_TIMEOUT_MS;
    this.externalMaxChecksPerMinute =
      options.externalMaxChecksPerMinute ?? EXTERNAL_RATE_LIMIT_PER_MIN;
    this.rateWindowMs = options.rateWindowMs ?? RATE_WINDOW_MS;
    this.backoffBaseMs = options.backoffBaseMs ?? BACKOFF_BASE_MS;
    this.backoffMaxMs = options.backoffMaxMs ?? BACKOFF_MAX_MS;
    this.now = options.now ?? (() => Date.now());
  }

  getState(): CompilerState {
    return this.state;
  }

  getModels(): ModelInfo[] {
    return this.models;
  }

  getPyodideVersion(): string | undefined {
    return this.pyodideVersion;
  }

  getLastSpatialSummary(): SpatialSummary | null {
    if (this.lastSpatialSummary) {
      return this.lastSpatialSummary;
    }
    if (this.callerStorage) {
      try {
        const raw = this.callerStorage.getItem(`${this.callerStoragePrefix}spatial_summary`);
        if (raw) {
          this.lastSpatialSummary = JSON.parse(raw) as SpatialSummary;
          return this.lastSpatialSummary;
        }
      } catch {
        // Ignore storage read errors cleanly.
      }
    }
    return null;
  }

  private cacheSpatialSummary(summary?: SpatialSummary): void {
    if (!summary) return;
    this.lastSpatialSummary = summary;
    if (this.callerStorage) {
      try {
        this.callerStorage.setItem(
          `${this.callerStoragePrefix}spatial_summary`,
          JSON.stringify(summary),
        );
      } catch {
        // Ignore storage write errors cleanly.
      }
    }
  }

  onStateChange(listener: (state: CompilerState, detail?: string) => void): () => void {
    this.stateListeners.add(listener);
    listener(this.state);
    return () => {
      this.stateListeners.delete(listener);
    };
  }

  private setState(next: CompilerState, detail?: string): void {
    this.state = next;
    for (const listener of this.stateListeners) {
      listener(next, detail);
    }
    if (next === "READY") {
      for (const waiter of this.readyWaiters) {
        waiter();
      }
      this.readyWaiters.clear();
    }
  }

  async start(): Promise<void> {
    if (this.disposed) return;
    await this.spawnWorker("BOOTING");
  }

  dispose(): void {
    this.disposed = true;
    for (const call of this.pending.values()) {
      if (call.timer !== null) {
        clearTimeout(call.timer);
      }
      call.resolve({
        ok: false,
        reason: "E_NOT_READY",
        retry_after_ms: COLD_BOOT_RETRY_MS,
        diagnostics: [],
      });
    }
    this.pending.clear();
    this.worker?.terminate();
    this.worker = null;
  }

  async whenReady(timeoutMs = 30_000): Promise<boolean> {
    if (this.state === "READY") {
      return true;
    }
    return new Promise((resolve) => {
      let done = false;
      const timer = setTimeout(() => {
        if (!done) {
          done = true;
          this.readyWaiters.delete(onReady);
          resolve(false);
        }
      }, timeoutMs);

      const onReady = () => {
        if (!done) {
          done = true;
          clearTimeout(timer);
          resolve(true);
        }
      };
      this.readyWaiters.add(onReady);
    });
  }

  private async spawnWorker(initialState: "BOOTING" | "RESTARTING"): Promise<void> {
    if (this.disposed) return;
    this.setState(initialState);
    this.worker?.terminate();

    const worker = this.workerFactory();
    this.worker = worker;

    worker.onmessage = (event: MessageEvent<WorkerResponse>) => {
      this.handleWorkerMessage(worker, event.data);
    };
    worker.onerror = (event: ErrorEvent) => {
      if (this.worker !== worker) return;
      const msg = "message" in event && event.message ? event.message : "Worker crashed";
      this.rejectAllPending({
        ok: false,
        reason: "E_INTERNAL",
        diagnostics: [
          {
            code: "E_INTERNAL",
            severity: "error",
            line: 1,
            column: 1,
            path: "<worker>",
            message: msg,
          },
        ],
      });
      if (!this.disposed) {
        void this.spawnWorker("RESTARTING");
      }
    };

    const initId = `init_${this.nextId++}`;
    await new Promise<void>((resolve) => {
      this.pending.set(initId, {
        kind: "INIT",
        caller: "local",
        timer: null,
        resolve: () => resolve(),
      });
      worker.postMessage({
        id: initId,
        type: "INIT",
        baseUrl: this.baseUrl,
      });
    });
  }

  private handleWorkerMessage(sourceWorker: WorkerLike, msg: WorkerResponse): void {
    if (this.worker !== sourceWorker) {
      return;
    }
    const call = this.pending.get(msg.id);
    if (!call) {
      return;
    }
    this.pending.delete(msg.id);
    if (call.timer !== null) {
      clearTimeout(call.timer);
    }

    if (msg.type === "READY") {
      if (msg.ok) {
        this.pyodideVersion = msg.pyodideVersion;
        if (Array.isArray(msg.models)) {
          this.models = msg.models;
        }
        this.setState("READY");
      } else {
        this.setState("RESTARTING", msg.error);
      }
      call.resolve(msg);
      return;
    }

    if (msg.type === "CHECK_RESULT") {
      this.cacheSpatialSummary(msg.spatialSummary);
      call.resolve({
        ok: msg.ok,
        valid: msg.valid,
        reason: msg.reason as TransportCheckResult["reason"],
        diagnostics: msg.diagnostics,
        spatialSummary: msg.spatialSummary,
        elapsedMs: msg.elapsedMs,
      } satisfies TransportCheckResult);
      return;
    }

    if (msg.type === "COMPILE_RESULT") {
      this.cacheSpatialSummary(msg.spatialSummary);
      call.resolve({
        ok: msg.ok,
        reason: msg.reason as TransportCompileResult["reason"],
        ir: msg.ir,
        irJson: msg.irJson,
        meshes: msg.meshes,
        diagnostics: msg.diagnostics,
        spatialSummary: msg.spatialSummary,
        elapsedMs: msg.elapsedMs,
      } satisfies TransportCompileResult);
      return;
    }

    if (msg.type === "LIST_MODELS_RESULT") {
      if (msg.ok) {
        this.models = msg.models;
      }
      call.resolve(msg.models);
    }
  }

  private rejectAllPending(fallback: { ok: false; reason: "E_COMPILE_TIMEOUT" | "E_INTERNAL"; diagnostics: Diagnostic[] }): void {
    for (const [id, call] of this.pending.entries()) {
      this.pending.delete(id);
      if (call.timer !== null) {
        clearTimeout(call.timer);
      }
      call.resolve(fallback);
    }
  }

  private getOrCreateCaller(caller: string): CallerTracker {
    if (this.callerStorage && caller !== "local") {
      try {
        const raw = this.callerStorage.getItem(`${this.callerStoragePrefix}${caller}`);
        if (raw) {
          const parsed = JSON.parse(raw) as Partial<CallerTracker>;
          const loaded: CallerTracker = {
            checkTimestamps: Array.isArray(parsed.checkTimestamps)
              ? parsed.checkTimestamps.filter((n): n is number => typeof n === "number")
              : [],
            timeoutStreak: typeof parsed.timeoutStreak === "number" ? parsed.timeoutStreak : 0,
            cooldownUntil: typeof parsed.cooldownUntil === "number" ? parsed.cooldownUntil : 0,
          };
          this.callers.set(caller, loaded);
          return loaded;
        }
      } catch {
        // Fallback cleanly to in-memory map if storage is unavailable or corrupt.
      }
    }
    let tracker = this.callers.get(caller);
    if (!tracker) {
      tracker = { checkTimestamps: [], timeoutStreak: 0, cooldownUntil: 0 };
      this.callers.set(caller, tracker);
    }
    return tracker;
  }

  private saveCaller(caller: string, tracker: CallerTracker): void {
    this.callers.set(caller, tracker);
    if (this.callerStorage && caller !== "local") {
      try {
        this.callerStorage.setItem(
          `${this.callerStoragePrefix}${caller}`,
          JSON.stringify(tracker),
        );
      } catch {
        // Ignore storage quota / privacy mode restrictions cleanly.
      }
    }
  }

  /** Inspect rate limit and cooldown state without recording a new attempt. */
  peekCallerAccess(caller: string): { ok: true } | { ok: false; reason: "E_RATE_LIMITED"; retry_after_ms: number; detail: string } {
    if (caller === "local") {
      return { ok: true };
    }
    const nowMs = this.now();
    const tracker = this.getOrCreateCaller(caller);

    if (nowMs < tracker.cooldownUntil) {
      const retryMs = Math.max(1, tracker.cooldownUntil - nowMs);
      return {
        ok: false,
        reason: "E_RATE_LIMITED",
        retry_after_ms: retryMs,
        detail: `Caller '${caller}' is in timeout cooldown; retry after ${retryMs} ms.`,
      };
    }

    const recent = tracker.checkTimestamps.filter((ts) => nowMs - ts < this.rateWindowMs);
    if (recent.length >= this.externalMaxChecksPerMinute) {
      const oldest = recent[0];
      const retryMs = Math.max(1, this.rateWindowMs - (nowMs - oldest));
      return {
        ok: false,
        reason: "E_RATE_LIMITED",
        retry_after_ms: retryMs,
        detail: `Rate limit (${this.externalMaxChecksPerMinute} checks/minute) exceeded for '${caller}'.`,
      };
    }
    return { ok: true };
  }

  private checkCallerGuard(caller: string): { ok: true } | { ok: false; reason: "E_RATE_LIMITED"; retry_after_ms: number; detail: string } {
    if (caller === "local") {
      return { ok: true };
    }
    const nowMs = this.now();
    const tracker = this.getOrCreateCaller(caller);
    const peek = this.peekCallerAccess(caller);
    if (!peek.ok) {
      return peek;
    }

    tracker.checkTimestamps = tracker.checkTimestamps.filter((ts) => nowMs - ts < this.rateWindowMs);
    tracker.checkTimestamps.push(nowMs);
    this.saveCaller(caller, tracker);
    return { ok: true };
  }

  private recordTimeout(caller: string): void {
    const tracker = this.getOrCreateCaller(caller);
    tracker.timeoutStreak += 1;
    const cooldownMs = Math.min(
      this.backoffMaxMs,
      this.backoffBaseMs * Math.pow(2, tracker.timeoutStreak - 1),
    );
    tracker.cooldownUntil = this.now() + cooldownMs;
    this.saveCaller(caller, tracker);
  }

  private clearTimeoutStreak(caller: string): void {
    const tracker = this.callers.get(caller) ?? this.getOrCreateCaller(caller);
    if (tracker.timeoutStreak !== 0) {
      tracker.timeoutStreak = 0;
      this.saveCaller(caller, tracker);
    }
  }

  private handleCallTimeout(id: string, kind: "CHECK" | "COMPILE", caller: string): void {
    const call = this.pending.get(id);
    if (!call) return;
    this.pending.delete(id);

    this.recordTimeout(caller);

    const activeWorker = this.worker;
    this.worker = null;
    activeWorker?.terminate();

    const timeoutDiag: Diagnostic = {
      code: "E_COMPILE_TIMEOUT",
      severity: "error",
      line: 1,
      column: 1,
      path: "<worker>",
      message: `${kind} exceeded timeout (${kind === "CHECK" ? this.checkTimeoutMs : this.compileTimeoutMs} ms); worker restarted.`,
    };

    call.resolve({
      ok: false,
      reason: "E_COMPILE_TIMEOUT",
      detail: timeoutDiag.message,
      diagnostics: [timeoutDiag],
    });

    this.rejectAllPending({
      ok: false,
      reason: "E_COMPILE_TIMEOUT",
      diagnostics: [timeoutDiag],
    });

    if (!this.disposed) {
      void this.spawnWorker("RESTARTING");
    }
  }

  async check(
    yaml: string,
    options: {
      verifyGeometry?: boolean;
      fileLabel?: string;
      caller?: string;
      modelOverrides?: Record<string, string>;
    } = {},
  ): Promise<TransportCheckResult> {
    const caller = options.caller ?? "local";
    const guard = this.checkCallerGuard(caller);
    if (!guard.ok) {
      return {
        ok: false,
        reason: guard.reason,
        retry_after_ms: guard.retry_after_ms,
        detail: guard.detail,
        diagnostics: [],
      };
    }

    if (this.state !== "READY" || !this.worker) {
      return {
        ok: false,
        reason: "E_NOT_READY",
        retry_after_ms: COLD_BOOT_RETRY_MS,
        detail: `Compiler state is ${this.state}; retry after ${COLD_BOOT_RETRY_MS} ms.`,
        diagnostics: [],
      };
    }

    const modelOverrides =
      options.modelOverrides && Object.keys(options.modelOverrides).length > 0
        ? options.modelOverrides
        : undefined;
    const limitCheck = modelOverrides
      ? validateScenePayloadLimits(yaml, modelOverrides)
      : validateYamlLimits(yaml);
    if (!limitCheck.ok) {
      const detail = limitCheck.detail ?? "YAML input limit exceeded.";
      return {
        ok: false,
        valid: false,
        reason: "E_LIMIT_EXCEEDED",
        detail,
        diagnostics: [
          {
            code: "E_LIMIT_EXCEEDED",
            severity: "error",
            line: 1,
            column: 1,
            path: "<root>",
            message: detail,
          },
        ],
      };
    }

    const id = `chk_${this.nextId++}`;
    const result = await new Promise<TransportCheckResult>((resolve) => {
      const timer = setTimeout(() => {
        this.handleCallTimeout(id, "CHECK", caller);
      }, this.checkTimeoutMs);

      this.pending.set(id, {
        kind: "CHECK",
        caller,
        timer,
        resolve: (v) => resolve(v as TransportCheckResult),
      });

      this.worker!.postMessage({
        id,
        type: "CHECK",
        yaml,
        verifyGeometry: options.verifyGeometry ?? false,
        fileLabel: options.fileLabel ?? "scene.yaml",
        modelOverrides,
      });
    });

    if (result.reason !== "E_COMPILE_TIMEOUT") {
      this.clearTimeoutStreak(caller);
    }
    return result;
  }

  async compile(
    yaml: string,
    options: {
      fileLabel?: string;
      caller?: string;
      modelOverrides?: Record<string, string>;
    } = {},
  ): Promise<TransportCompileResult> {
    const caller = options.caller ?? "local";
    const guard = this.checkCallerGuard(caller);
    if (!guard.ok) {
      return {
        ok: false,
        reason: guard.reason,
        retry_after_ms: guard.retry_after_ms,
        detail: guard.detail,
        diagnostics: [],
      };
    }

    if (this.state !== "READY" || !this.worker) {
      return {
        ok: false,
        reason: "E_NOT_READY",
        retry_after_ms: COLD_BOOT_RETRY_MS,
        detail: `Compiler state is ${this.state}; retry after ${COLD_BOOT_RETRY_MS} ms.`,
        diagnostics: [],
      };
    }

    const modelOverrides =
      options.modelOverrides && Object.keys(options.modelOverrides).length > 0
        ? options.modelOverrides
        : undefined;
    const limitCheck = modelOverrides
      ? validateScenePayloadLimits(yaml, modelOverrides)
      : validateYamlLimits(yaml);
    if (!limitCheck.ok) {
      const detail = limitCheck.detail ?? "YAML input limit exceeded.";
      return {
        ok: false,
        reason: "E_LIMIT_EXCEEDED",
        detail,
        diagnostics: [
          {
            code: "E_LIMIT_EXCEEDED",
            severity: "error",
            line: 1,
            column: 1,
            path: "<root>",
            message: detail,
          },
        ],
      };
    }

    const id = `cmp_${this.nextId++}`;
    const result = await new Promise<TransportCompileResult>((resolve) => {
      const timer = setTimeout(() => {
        this.handleCallTimeout(id, "COMPILE", caller);
      }, this.compileTimeoutMs);

      this.pending.set(id, {
        kind: "COMPILE",
        caller,
        timer,
        resolve: (v) => resolve(v as TransportCompileResult),
      });

      this.worker!.postMessage({
        id,
        type: "COMPILE",
        yaml,
        fileLabel: options.fileLabel ?? "scene.yaml",
        modelOverrides,
      });
    });

    if (result.reason !== "E_COMPILE_TIMEOUT") {
      this.clearTimeoutStreak(caller);
    }
    return result;
  }

  async listModels(modelOverrides?: Record<string, string>): Promise<ModelInfo[]> {
    if (this.state !== "READY" || !this.worker) {
      return this.models;
    }
    const cleanOverrides =
      modelOverrides && Object.keys(modelOverrides).length > 0 ? modelOverrides : undefined;
    const id = `mdl_${this.nextId++}`;
    return new Promise<ModelInfo[]>((resolve) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        resolve(this.models);
      }, this.checkTimeoutMs);

      this.pending.set(id, {
        kind: "LIST_MODELS",
        caller: "local",
        timer,
        resolve: (v) => resolve(v as ModelInfo[]),
      });

      this.worker!.postMessage({
        id,
        type: "LIST_MODELS",
        modelOverrides: cleanOverrides,
      });
    });
  }
}
