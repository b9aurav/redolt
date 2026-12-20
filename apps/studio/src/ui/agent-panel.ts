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

    const setStatus = (status: string) => {
      this.statusEl.textContent = status;
    };

    const runWithLock = async (runner: (deps: ScriptedReplayDeps) => Promise<void>) => {
      if (this.running) return;
      this.running = true;
      this.replay1Btn.disabled = true;
      this.replay2Btn.disabled = true;
      this.logEl.textContent = "";
      this.logEl.hidden = true;
      try {
        await runner(options.depsFactory({ onLog: appendLog, onStatus: setStatus }));
      } catch (error) {
        setStatus("Scripted replay (real validator): Failed");
        appendLog(`Error: ${String(error)}`);
      } finally {
        this.running = false;
        this.replay1Btn.disabled = false;
        this.replay2Btn.disabled = false;
      }
    };

    this.replay1Btn.addEventListener("click", () => {
      void runWithLock(runErrorRepairReplay);
    });
    this.replay2Btn.addEventListener("click", () => {
      void runWithLock(runLookdevFramingReplay);
    });
  }
}
