/**
 * Pure event-driven status tracker for Redolt Studio's assistant turn UI.
 * Maps Neuro-SAN execution-log events + pre-modal validation + modal wait state
 * into a concise step label and elapsed active timer without making any extra
 * LLM calls.
 */

import { RUN_OUT_OF_TIME_MESSAGE } from "./confirm-queue";

export interface TraceEventLike {
  id?: string;
  kind?: string;
  phase?: string;
  agent?: string;
  tool?: string;
  parent?: string;
  status?: string;
  error?: unknown;
}

const TOOL_STATUS_LABELS: Record<string, string> = {
  website_get_scene_yaml: "Reading scene YAML…",
  website_get_model_yaml: "Reading scene YAML…",
  website_list_available_models: "Inspecting workspace…",
  website_get_scene_metadata: "Inspecting workspace…",
  website_check_scene: "Validating with compiler…",
  website_apply_bundle: "Applying changes…",
  website_patch_yaml: "Applying changes…",
  website_update_scene_yaml: "Applying changes…",
  website_update_model_yaml: "Applying changes…",
  website_load_example_scene: "Applying changes…",
  website_set_camera_view: "Updating camera view…",
  scene_author: "Drafting 3D changes…",
  scene_validator: "Validating with compiler…",
  lookdev_agent: "Reviewing scene look…",
};

function agentModelLabel(agentName: string | undefined): string {
  switch (agentName) {
    case "scene_author":
      return "Drafting 3D changes…";
    case "scene_validator":
      return "Validating with compiler…";
    case "lookdev_agent":
      return "Reviewing scene look…";
    case "studio_director":
    case undefined:
      return "Routing request…";
    default:
      return "Routing request…";
  }
}

export class AgentStepStatusTracker {
  private readonly spanAgents = new Map<string, string>();
  private readonly agentStack: Array<{ id: string; agent: string }> = [];
  private currentBaseLabel = "Routing request…";
  private validating = false;
  private modalWaiting = false;

  reset(): void {
    this.spanAgents.clear();
    this.agentStack.length = 0;
    this.currentBaseLabel = "Routing request…";
    this.validating = false;
    this.modalWaiting = false;
  }

  setValidating(active: boolean): void {
    this.validating = active;
  }

  setModalWaiting(waiting: boolean): void {
    this.modalWaiting = waiting;
  }

  getLabel(): string {
    if (this.modalWaiting) return "Waiting for your approval…";
    if (this.validating) return "Validating with compiler…";
    return this.currentBaseLabel;
  }

  handleTraceEvent(ev: TraceEventLike | undefined | null): string {
    if (!ev) return this.getLabel();

    if (ev.kind === "run" && ev.phase === "start") {
      this.reset();
      return this.getLabel();
    }

    if (ev.kind === "agent") {
      if (ev.phase === "start") {
        const agent = ev.agent || "studio_director";
        const spanId = ev.id || `agent_${this.agentStack.length}`;
        this.spanAgents.set(spanId, agent);
        this.agentStack.push({ id: spanId, agent });
        this.currentBaseLabel = agentModelLabel(agent);
      } else if (ev.phase === "end") {
        if (ev.id) {
          this.spanAgents.delete(ev.id);
          const idx = this.agentStack.findIndex((item) => item.id === ev.id);
          if (idx !== -1) this.agentStack.splice(idx, 1);
        } else {
          this.agentStack.pop();
        }
        const top = this.agentStack[this.agentStack.length - 1];
        this.currentBaseLabel = agentModelLabel(top?.agent);
      }
      return this.getLabel();
    }

    if (ev.kind === "model_call" && ev.phase === "start") {
      const parentAgent =
        (ev.parent ? this.spanAgents.get(ev.parent) : undefined) ??
        this.agentStack[this.agentStack.length - 1]?.agent;
      this.currentBaseLabel = agentModelLabel(parentAgent);
      return this.getLabel();
    }

    if (ev.kind === "tool") {
      if (ev.phase === "start") {
        const toolName = String(ev.tool || "");
        this.currentBaseLabel =
          TOOL_STATUS_LABELS[toolName] ??
          agentModelLabel(this.agentStack[this.agentStack.length - 1]?.agent);
      } else if (ev.phase === "end") {
        const parentAgent =
          (ev.parent ? this.spanAgents.get(ev.parent) : undefined) ??
          this.agentStack[this.agentStack.length - 1]?.agent;
        this.currentBaseLabel = agentModelLabel(parentAgent);
      }
      return this.getLabel();
    }

    return this.getLabel();
  }
}

export function formatLiveStatusText(
  label: string,
  elapsedActiveMs: number,
  paused = false,
): string {
  const secs = Math.max(0, Math.floor(elapsedActiveMs / 1000));
  return paused ? `${label} (${secs}s · paused)` : `${label} (${secs}s)`;
}

export function normalizeRunTimeoutMessage(rawMessage: unknown): string {
  const text = String(rawMessage ?? "").trim();
  if (!text) return RUN_OUT_OF_TIME_MESSAGE;
  if (/did not finish within the (?:90|180) seconds/i.test(text)) {
    return RUN_OUT_OF_TIME_MESSAGE;
  }
  return text;
}
