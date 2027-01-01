/**
 * Run-scoped FIFO confirmation queue with cancellation support for Agent timeouts
 * and "New chat" resets, plus a pausable 90-second active-execution budget controller
 * that suspends countdown while confirmation modals are awaiting visitor review.
 */

export const RUN_ACTIVE_BUDGET_MS = 180_000;
export const RUN_OUT_OF_TIME_MESSAGE =
  "The agents did not finish within the 180 seconds each message gets. Try again, or if your AI model is slow, choose a faster one in ⚙ AI model settings.";

export function isTimeoutOrAbortError(err: unknown): boolean {
  const msg = String(err ?? "");
  return /\b(?:90|180)\s*seconds|TimeoutError|timed out|abort|stopped by user/i.test(msg);
}

export interface TimerClock {
  now: () => number;
  setTimeout: (fn: () => void, ms: number) => ReturnType<typeof setTimeout>;
  clearTimeout: (id: ReturnType<typeof setTimeout>) => void;
}

const DEFAULT_CLOCK: TimerClock = {
  now: () => Date.now(),
  setTimeout: (fn, ms) => globalThis.setTimeout(fn, ms),
  clearTimeout: (id) => globalThis.clearTimeout(id),
};

export class PausableRunTimer {
  private readonly budgetMs: number;
  private readonly clock: TimerClock;
  private onTimeoutCallback?: () => void;
  private remainingMs: number;
  private activeBudgetMs: number;
  private activeStartedAt: number | null = null;
  private pausedDepth = 0;
  private ended = true;
  private hasStarted = false;
  private timedOut = false;
  private timer: ReturnType<typeof setTimeout> | null = null;

  constructor(
    budgetMs = RUN_ACTIVE_BUDGET_MS,
    onTimeout?: () => void,
    clock: TimerClock = DEFAULT_CLOCK,
  ) {
    this.budgetMs = budgetMs;
    this.activeBudgetMs = budgetMs;
    this.onTimeoutCallback = onTimeout;
    this.clock = clock;
    this.remainingMs = budgetMs;
  }

  private clearPendingTimer(): void {
    if (this.timer !== null) {
      this.clock.clearTimeout(this.timer);
      this.timer = null;
    }
  }

  private triggerTimeout(): void {
    if (this.ended || this.timedOut) return;
    this.clearPendingTimer();
    this.remainingMs = 0;
    this.activeStartedAt = null;
    this.timedOut = true;
    this.ended = true;
    this.onTimeoutCallback?.();
  }

  private arm(): void {
    this.clearPendingTimer();
    if (this.ended || this.timedOut || this.pausedDepth > 0) return;
    if (this.remainingMs <= 0) {
      this.triggerTimeout();
      return;
    }
    this.activeStartedAt = this.clock.now();
    this.timer = this.clock.setTimeout(() => {
      this.timer = null;
      if (this.ended || this.timedOut || this.pausedDepth > 0) return;
      const elapsed =
        this.activeStartedAt !== null
          ? Math.max(0, this.clock.now() - this.activeStartedAt)
          : this.remainingMs;
      this.remainingMs = Math.max(0, this.remainingMs - elapsed);
      this.activeStartedAt = null;
      if (this.remainingMs <= 0) {
        this.triggerTimeout();
      } else {
        this.arm();
      }
    }, this.remainingMs);
  }

  start(budgetMs = this.budgetMs): void {
    this.clearPendingTimer();
    this.activeBudgetMs = budgetMs;
    this.remainingMs = budgetMs;
    this.pausedDepth = 0;
    this.ended = false;
    this.hasStarted = true;
    this.timedOut = false;
    this.activeStartedAt = null;
    this.arm();
  }

  pause(): void {
    if (this.ended || this.timedOut) {
      this.pausedDepth += 1;
      return;
    }
    if (this.pausedDepth === 0) {
      this.clearPendingTimer();
      if (this.activeStartedAt !== null) {
        const elapsed = Math.max(0, this.clock.now() - this.activeStartedAt);
        this.remainingMs = Math.max(0, this.remainingMs - elapsed);
        this.activeStartedAt = null;
      }
    }
    this.pausedDepth += 1;
  }

  resume(): void {
    if (this.pausedDepth <= 0) return;
    this.pausedDepth -= 1;
    if (this.pausedDepth === 0 && !this.ended && !this.timedOut) {
      this.arm();
    }
  }

  async withPaused<T>(fn: () => Promise<T>): Promise<T> {
    this.pause();
    try {
      return await fn();
    } finally {
      this.resume();
    }
  }

  end(): void {
    this.clearPendingTimer();
    if (!this.ended && !this.timedOut && this.pausedDepth === 0 && this.activeStartedAt !== null) {
      const elapsed = Math.max(0, this.clock.now() - this.activeStartedAt);
      this.remainingMs = Math.max(0, this.remainingMs - elapsed);
    }
    this.activeStartedAt = null;
    this.pausedDepth = 0;
    this.ended = true;
  }

  getRemainingMs(): number {
    if (this.ended || this.timedOut || this.pausedDepth > 0 || this.activeStartedAt === null) {
      return Math.max(0, this.remainingMs);
    }
    const elapsed = Math.max(0, this.clock.now() - this.activeStartedAt);
    return Math.max(0, this.remainingMs - elapsed);
  }

  getElapsedActiveMs(): number {
    if (!this.hasStarted) return 0;
    return Math.max(0, this.activeBudgetMs - this.getRemainingMs());
  }

  isPaused(): boolean {
    return this.pausedDepth > 0 && !this.ended && !this.timedOut;
  }

  isTimedOut(): boolean {
    return this.timedOut;
  }
}

export class ConfirmationManager {
  private activeRunId = 0;
  private controller = new AbortController();
  private tail: Promise<void> = Promise.resolve();
  private activeCloser: ((reason: string) => void) | null = null;
  private activeWaiterAborter: (() => void) | null = null;

  startRun(): { runId: number; signal: AbortSignal } {
    if (this.activeCloser || this.activeWaiterAborter) {
      this.abortActive("superseded");
    }
    this.activeRunId += 1;
    this.controller = new AbortController();
    return { runId: this.activeRunId, signal: this.controller.signal };
  }

  getCurrentRun(): { runId: number; signal: AbortSignal } {
    return { runId: this.activeRunId, signal: this.controller.signal };
  }

  registerActiveModal(closeFn: (reason: string) => void): () => void {
    this.activeCloser = closeFn;
    return () => {
      if (this.activeCloser === closeFn) {
        this.activeCloser = null;
      }
    };
  }

  abortActive(reason = "aborted"): void {
    const prevController = this.controller;
    this.activeRunId += 1;
    this.controller = new AbortController();
    const closer = this.activeCloser;
    this.activeCloser = null;
    closer?.(reason);
    if (!prevController.signal.aborted) {
      prevController.abort(reason);
    }
    const waiter = this.activeWaiterAborter;
    this.activeWaiterAborter = null;
    waiter?.();
  }

  enqueue(
    run: (signal: AbortSignal) => Promise<boolean>,
    opts?: { runId?: number; signal?: AbortSignal },
  ): Promise<boolean> {
    const runId = opts?.runId ?? this.activeRunId;
    const signal = opts?.signal ?? this.controller.signal;

    const execute = async (): Promise<boolean> => {
      if (signal.aborted || runId !== this.activeRunId) {
        return false;
      }
      return await new Promise<boolean>((resolve, reject) => {
        let settled = false;
        const finish = (val: boolean) => {
          if (settled) return;
          settled = true;
          signal.removeEventListener("abort", onAbort);
          if (this.activeWaiterAborter === onCancel) {
            this.activeWaiterAborter = null;
          }
          resolve(val);
        };
        const onCancel = () => finish(false);
        const onAbort = () => onCancel();
        this.activeWaiterAborter = onCancel;
        signal.addEventListener("abort", onAbort, { once: true });

        Promise.resolve()
          .then(() => run(signal))
          .then(
            (ok) => finish(Boolean(ok) && !signal.aborted && runId === this.activeRunId),
            (err) => {
              if (settled) return;
              settled = true;
              signal.removeEventListener("abort", onAbort);
              if (this.activeWaiterAborter === onCancel) {
                this.activeWaiterAborter = null;
              }
              if (signal.aborted || runId !== this.activeRunId) {
                resolve(false);
              } else {
                reject(err);
              }
            },
          );
      });
    };

    const next = this.tail.then(execute, execute);
    this.tail = next.then(
      () => undefined,
      () => undefined,
    );
    return next;
  }
}
