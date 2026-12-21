export type ActivityKind =
  | "pyodide-boot"
  | "load-scene"
  | "load-model"
  | "check"
  | "compile"
  | "export"
  | "replay";

export interface ActivityTask {
  id: number;
  kind: ActivityKind;
  label: string;
  file?: string;
  startedAt: number;
}

export interface ActivitySnapshot {
  activeTasks: ActivityTask[];
  isBusy: boolean;
  primaryTask: ActivityTask | null;
  primaryLabel: string | null;
  byKind: Record<ActivityKind, number>;
  activeFiles: Set<string>;
  showBarSpinner: boolean;
  showViewportDim: boolean;
  visualLabel: string | null;
}

export interface ActivityTrackerOptions {
  barDelayMs?: number;
  minVisibleMs?: number;
  dimDelayMs?: number;
}

const PRIORITY_ORDER: ActivityKind[] = [
  "export",
  "load-scene",
  "compile",
  "check",
  "load-model",
  "replay",
  "pyodide-boot",
];

const PRIORITY_RANK: Record<ActivityKind, number> = PRIORITY_ORDER.reduce(
  (acc, kind, idx) => {
    acc[kind] = idx;
    return acc;
  },
  {} as Record<ActivityKind, number>,
);

function emptyKindCounts(): Record<ActivityKind, number> {
  return {
    "pyodide-boot": 0,
    "load-scene": 0,
    "load-model": 0,
    check: 0,
    compile: 0,
    export: 0,
    replay: 0,
  };
}

/**
 * Centralized reference-counted activity tracker with anti-flicker delays
 * and minimum-visible holds for Studio async operations.
 */
export class ActivityTracker {
  private readonly barDelayMs: number;
  private readonly minVisibleMs: number;
  private readonly dimDelayMs: number;

  private nextId = 1;
  private tasks = new Map<number, ActivityTask>();
  private listeners = new Set<(snapshot: ActivitySnapshot) => void>();

  private showBarSpinner = false;
  private showViewportDim = false;
  private barShownAt = 0;
  private lastVisualLabel: string | null = null;

  private barDelayTimer: ReturnType<typeof setTimeout> | null = null;
  private minVisibleTimer: ReturnType<typeof setTimeout> | null = null;
  private dimDelayTimer: ReturnType<typeof setTimeout> | null = null;

  constructor(options: ActivityTrackerOptions = {}) {
    this.barDelayMs = options.barDelayMs ?? 120;
    this.minVisibleMs = options.minVisibleMs ?? 200;
    this.dimDelayMs = options.dimDelayMs ?? 250;
  }

  private clearTimer(timer: ReturnType<typeof setTimeout> | null): null {
    if (timer !== null) {
      clearTimeout(timer);
    }
    return null;
  }

  private computePrimaryTask(taskList: ActivityTask[]): ActivityTask | null {
    if (taskList.length === 0) return null;
    let best = taskList[0];
    for (let i = 1; i < taskList.length; i += 1) {
      const candidate = taskList[i];
      const rankDiff = PRIORITY_RANK[candidate.kind] - PRIORITY_RANK[best.kind];
      if (rankDiff < 0 || (rankDiff === 0 && candidate.id > best.id)) {
        best = candidate;
      }
    }
    return best;
  }

  private syncTimers(): void {
    const taskList = Array.from(this.tasks.values());
    const primary = this.computePrimaryTask(taskList);
    if (primary) {
      this.lastVisualLabel = primary.label;
    }

    const hasAny = taskList.length > 0;
    const hasHeavyViewportOp = taskList.some(
      (t) => t.kind === "load-scene" || t.kind === "compile",
    );

    if (hasAny) {
      this.minVisibleTimer = this.clearTimer(this.minVisibleTimer);
      if (!this.showBarSpinner && this.barDelayTimer === null) {
        if (this.barDelayMs <= 0) {
          this.showBarSpinner = true;
          this.barShownAt = Date.now();
        } else {
          this.barDelayTimer = setTimeout(() => {
            this.barDelayTimer = null;
            if (this.tasks.size > 0 && !this.showBarSpinner) {
              this.showBarSpinner = true;
              this.barShownAt = Date.now();
              this.emit();
            }
          }, this.barDelayMs);
        }
      }
    } else {
      this.barDelayTimer = this.clearTimer(this.barDelayTimer);
      if (this.showBarSpinner && this.minVisibleTimer === null) {
        const elapsed = Date.now() - this.barShownAt;
        const remaining = Math.max(0, this.minVisibleMs - elapsed);
        if (remaining <= 0) {
          this.showBarSpinner = false;
          this.lastVisualLabel = null;
        } else {
          this.minVisibleTimer = setTimeout(() => {
            this.minVisibleTimer = null;
            if (this.tasks.size === 0) {
              this.showBarSpinner = false;
              this.lastVisualLabel = null;
              this.emit();
            }
          }, remaining);
        }
      } else if (!this.showBarSpinner) {
        this.lastVisualLabel = null;
      }
    }

    if (hasHeavyViewportOp) {
      if (!this.showViewportDim && this.dimDelayTimer === null) {
        if (this.dimDelayMs <= 0) {
          this.showViewportDim = true;
        } else {
          this.dimDelayTimer = setTimeout(() => {
            this.dimDelayTimer = null;
            const stillHeavy = Array.from(this.tasks.values()).some(
              (t) => t.kind === "load-scene" || t.kind === "compile",
            );
            if (stillHeavy && !this.showViewportDim) {
              this.showViewportDim = true;
              this.emit();
            }
          }, this.dimDelayMs);
        }
      }
    } else {
      this.dimDelayTimer = this.clearTimer(this.dimDelayTimer);
      this.showViewportDim = false;
    }
  }

  getSnapshot(): ActivitySnapshot {
    const activeTasks = Array.from(this.tasks.values());
    const byKind = emptyKindCounts();
    const activeFiles = new Set<string>();
    for (const task of activeTasks) {
      byKind[task.kind] += 1;
      if (task.file) {
        activeFiles.add(task.file);
      }
    }
    const primaryTask = this.computePrimaryTask(activeTasks);
    const primaryLabel = primaryTask ? primaryTask.label : null;
    const visualLabel = this.showBarSpinner ? (primaryLabel ?? this.lastVisualLabel) : null;

    return {
      activeTasks,
      isBusy: activeTasks.length > 0,
      primaryTask,
      primaryLabel,
      byKind,
      activeFiles,
      showBarSpinner: this.showBarSpinner,
      showViewportDim: this.showViewportDim,
      visualLabel,
    };
  }

  private emit(): void {
    const snap = this.getSnapshot();
    for (const listener of this.listeners) {
      listener(snap);
    }
  }

  subscribe(listener: (snapshot: ActivitySnapshot) => void): () => void {
    this.listeners.add(listener);
    listener(this.getSnapshot());
    return () => {
      this.listeners.delete(listener);
    };
  }

  begin(kind: ActivityKind, label: string, meta?: { file?: string }): () => void {
    const id = this.nextId++;
    this.tasks.set(id, {
      id,
      kind,
      label,
      file: meta?.file,
      startedAt: Date.now(),
    });
    this.syncTimers();
    this.emit();

    let ended = false;
    return () => {
      if (ended) return;
      ended = true;
      this.tasks.delete(id);
      this.syncTimers();
      this.emit();
    };
  }

  updateTaskLabel(kind: ActivityKind, label: string): void {
    let updated = false;
    for (const task of this.tasks.values()) {
      if (task.kind === kind) {
        task.label = label;
        updated = true;
      }
    }
    if (updated) {
      this.syncTimers();
      this.emit();
    }
  }

  async run<T>(
    kind: ActivityKind,
    label: string,
    fn: () => Promise<T>,
    meta?: { file?: string },
  ): Promise<T> {
    const end = this.begin(kind, label, meta);
    try {
      return await fn();
    } finally {
      end();
    }
  }

  dispose(): void {
    this.barDelayTimer = this.clearTimer(this.barDelayTimer);
    this.minVisibleTimer = this.clearTimer(this.minVisibleTimer);
    this.dimDelayTimer = this.clearTimer(this.dimDelayTimer);
    this.tasks.clear();
    this.showBarSpinner = false;
    this.showViewportDim = false;
    this.lastVisualLabel = null;
    this.listeners.clear();
  }
}
