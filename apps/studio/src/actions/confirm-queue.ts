/**
 * Run-scoped FIFO confirmation queue with cancellation support for Agent timeouts
 * and "New chat" resets. Prevents stale dialogs from outliving aborted runs or
 * wedging subsequent confirmations.
 */

export function isTimeoutOrAbortError(err: unknown): boolean {
  const msg = String(err ?? "");
  return /90\s*seconds|TimeoutError|timed out|abort/i.test(msg);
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
