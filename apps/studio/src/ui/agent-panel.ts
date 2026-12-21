import type { ActivityTracker } from "../activity-tracker";
import {
  runErrorRepairReplay,
  runLookdevFramingReplay,
  type ScriptedReplayDeps,
} from "../demo/scripted-runs";

export class AgentReplayPanel {
  private readonly statusEl: HTMLElement;
  private readonly logEl: HTMLElement;
  private readonly replay1Btn: HTMLButtonElement;
  private readonly replay2Btn: HTMLButtonElement;
  private running = false;

  constructor(options: {
    container: HTMLElement;
    activity?: ActivityTracker;
    depsFactory: (hooks: {
      onLog: (line: string) => void;
      onStatus: (status: string) => void;
    }) => ScriptedReplayDeps;
  }) {
    const box = document.createElement("div");
    box.className = "replay-panel";

    const header = document.createElement("div");
    header.className = "replay-header";

    const badge = document.createElement("span");
    badge.className = "replay-badge";
    badge.textContent = "Scripted replay (real validator)";

    const subtitle = document.createElement("span");
    subtitle.className = "replay-sub";
    subtitle.textContent = "No API key needed · calls real Pyodide Stage 1 compiler";

    header.append(badge, subtitle);

    const buttons = document.createElement("div");
    buttons.className = "replay-actions";

    this.replay1Btn = document.createElement("button");
    this.replay1Btn.type = "button";
    this.replay1Btn.className = "btn-secondary";
    this.replay1Btn.textContent = "Replay 1: Error → line:col Repair";

    this.replay2Btn = document.createElement("button");
    this.replay2Btn.type = "button";
    this.replay2Btn.className = "btn-secondary";
    this.replay2Btn.textContent = "Replay 2: Lookdev & Framing";

    buttons.append(this.replay1Btn, this.replay2Btn);

    this.statusEl = document.createElement("div");
    this.statusEl.className = "replay-status";
    this.statusEl.textContent = "Scripted replay (real validator): Idle";

    this.logEl = document.createElement("pre");
    this.logEl.className = "replay-log";
    this.logEl.hidden = true;

    box.append(header, buttons, this.statusEl, this.logEl);
    options.container.appendChild(box);

    const appendLog = (line: string) => {
      this.logEl.hidden = false;
      this.logEl.textContent = this.logEl.textContent
        ? `${this.logEl.textContent}\n${line}`
        : line;
    };

    let currentReplayLabel = "";

    const setStatus = (status: string) => {
      this.statusEl.textContent = status;
      if (this.running && options.activity && currentReplayLabel) {
        const stepMatch = status.match(/Step\s+\d+\/\d+/i);
        const label = stepMatch
          ? `${currentReplayLabel} · ${stepMatch[0]}…`
          : `${currentReplayLabel}…`;
        options.activity.updateTaskLabel("replay", label);
      }
    };

    const runWithLock = async (
      replayLabel: string,
      runner: (deps: ScriptedReplayDeps) => Promise<void>,
    ) => {
      if (this.running) return;
      this.running = true;
      currentReplayLabel = replayLabel;
      this.replay1Btn.disabled = true;
      this.replay2Btn.disabled = true;
      this.logEl.textContent = "";
      this.logEl.hidden = true;
      try {
        const exec = () => runner(options.depsFactory({ onLog: appendLog, onStatus: setStatus }));
        if (options.activity) {
          await options.activity.run("replay", `${replayLabel}…`, exec);
        } else {
          await exec();
        }
      } catch (error) {
        setStatus("Scripted replay (real validator): Failed");
        appendLog(`Error: ${String(error)}`);
      } finally {
        this.running = false;
        currentReplayLabel = "";
        this.replay1Btn.disabled = false;
        this.replay2Btn.disabled = false;
      }
    };

    this.replay1Btn.addEventListener("click", () => {
      void runWithLock("Replay 1", runErrorRepairReplay);
    });
    this.replay2Btn.addEventListener("click", () => {
      void runWithLock("Replay 2", runLookdevFramingReplay);
    });
  }
}
