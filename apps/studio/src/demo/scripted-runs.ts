import type { ActionDefinition } from "../actions/site-actions";
import { StudioTransport } from "../transport/studio-transport";
import { StudioEditor } from "../ui/editor";
import type { Diagnostic } from "../worker/protocol";

export interface ScriptedReplayDeps {
  transport: StudioTransport;
  editor: StudioEditor;
  actionsByName: Map<string, ActionDefinition>;
  confirmIrreversible: (action: string, args: Record<string, unknown>) => Promise<boolean>;
  onLog: (line: string) => void;
  onStatus: (status: string) => void;
}

const BROKEN_REPLAY_1_YAML = `# Scripted replay (real validator): intentional E_COLOR defect on line 10
import: [models/audio_console.model.yaml, models/audio_dial.model.yaml]
video: {length: 4s, fps: 24, size: 1280x720, quality: low, seed: 1}

objects:
  rotary_dial:
    use: audio_dial
    attach_to: console_deck.halo_emitter.bottom
    params:
      dial_color: "not_a_real_color"
      accent_color: "#FF551A"

  console_deck:
    use: audio_console
    position: center

scene:
  background: "#0B0E14"
  floor: {color: "#0E1118"}
  light: studio_soft

camera: {view: three_quarter, shot: medium, fit: box, look_at: console_deck}
output: replay_dial.mp4
`;

const REPAIRED_REPLAY_1_YAML = `# Scripted replay (real validator): repaired dial_color -> valid hex/named color
import: [models/audio_console.model.yaml, models/audio_dial.model.yaml]
video: {length: 4s, fps: 24, size: 1280x720, quality: low, seed: 1}

objects:
  rotary_dial:
    use: audio_dial
    attach_to: console_deck.halo_emitter.bottom
    params:
      dial_color: "#1E3A8A"
      accent_color: "#38BDF8"

  console_deck:
    use: audio_console
    position: center

scene:
  background: "#0B0E14"
  floor: {color: "#0E1118"}
  light: studio_soft

camera: {view: three_quarter, shot: medium, fit: box, look_at: console_deck}
output: replay_dial.mp4
`;

const LOOKDEV_REPLAY_2_YAML = `# Scripted replay (real validator): lookdev studio_soft & warm anodized finish
import: [models/audio_console.model.yaml, models/audio_dial.model.yaml]
video: {length: 4s, fps: 24, size: 1280x720, quality: low, seed: 1}

objects:
  rotary_dial:
    use: audio_dial
    attach_to: console_deck.halo_emitter.bottom
    params:
      dial_color: "#3B2F2F"
      dial_metallic: 0.75
      dial_roughness: 0.28
      accent_color: "#F59E0B"

  console_deck:
    use: audio_console
    position: center
    params:
      deck_color: "#181B22"
      accent_color: "#F59E0B"

scene:
  background: "#10141D"
  floor: {color: "#141923"}
  light: studio_soft

camera: {view: front, shot: close, fit: box, look_at: rotary_dial}
output: lookdev_dial.mp4
`;

async function waitForCompiler(deps: ScriptedReplayDeps): Promise<boolean> {
  if (deps.transport.getState() === "READY") {
    return true;
  }
  deps.onStatus("Scripted replay (real validator): Waiting for compiler...");
  deps.onLog("Pyodide compiler is booting; waiting for READY before running real check_scene...");
  const ready = await deps.transport.whenReady(45_000);
  if (!ready) {
    deps.onStatus("Scripted replay (real validator): Compiler did not become ready in time.");
    deps.onLog("Aborted: Pyodide worker did not reach READY state.");
    return false;
  }
  return true;
}

export async function runErrorRepairReplay(deps: ScriptedReplayDeps): Promise<void> {
  if (!(await waitForCompiler(deps))) return;

  const checkAction = deps.actionsByName.get("check_scene");
  const updateAction = deps.actionsByName.get("update_scene_yaml");
  if (!checkAction || !updateAction) {
    deps.onLog("Missing check_scene or update_scene_yaml action.");
    return;
  }

  deps.onStatus("Scripted replay (real validator): Step 1/3 — Checking broken YAML...");
  deps.onLog("Step 1: Submitting YAML with intentional color error to real Pyodide check_scene...");

  const checkRes = (await checkAction.execute(
    { yaml: BROKEN_REPLAY_1_YAML },
    { callerOrigin: "local" },
  )) as { ok: boolean; valid?: boolean; diagnostics?: Diagnostic[] };

  const diags = checkRes.diagnostics ?? [];
  deps.editor.setDiagnostics(diags);
  if (diags.length > 0) {
    const first = diags[0];
    deps.onLog(
      `Step 2: Real validator returned ${first.code} at ${first.line}:${first.column} (${first.path}): ${first.message}`,
    );
  } else {
    deps.onLog("Step 2: Validator returned no diagnostics.");
  }

  deps.onStatus("Scripted replay (real validator): Step 2/3 — Requesting confirmation for repair...");
  const updateArgs = {
    yaml: REPAIRED_REPLAY_1_YAML,
    summary: "Repair invalid dial_color to #1E3A8A and accent_color to #38BDF8",
  };
  const confirmed = await deps.confirmIrreversible("update_scene_yaml", updateArgs);
  if (!confirmed) {
    deps.onStatus("Scripted replay (real validator): Cancelled by visitor.");
    deps.onLog("Step 3: Visitor declined update_scene_yaml confirmation; scene left unchanged.");
    return;
  }

  deps.onStatus("Scripted replay (real validator): Step 3/3 — Compiling repaired YAML...");
  const applyRes = (await updateAction.execute(updateArgs, {
    callerOrigin: "local",
  })) as { ok: boolean; object_count?: number; elapsed_ms?: number; message?: string };

  if (applyRes.ok) {
    deps.onStatus("Scripted replay (real validator): Completed (error -> line:col repair -> live render).");
    deps.onLog(
      `Step 3: Live Pyodide compile succeeded (${applyRes.object_count ?? "?"} objects in ${applyRes.elapsed_ms ?? "?"} ms); Three.js viewport updated.`,
    );
  } else {
    deps.onStatus("Scripted replay (real validator): Compile failed.");
    deps.onLog(`Step 3: Compile error: ${applyRes.message ?? "unknown error"}`);
  }
}

export async function runLookdevFramingReplay(deps: ScriptedReplayDeps): Promise<void> {
  if (!(await waitForCompiler(deps))) return;

  const checkAction = deps.actionsByName.get("check_scene");
  const updateAction = deps.actionsByName.get("update_scene_yaml");
  const camAction = deps.actionsByName.get("set_camera_view");
  if (!checkAction || !updateAction || !camAction) {
    deps.onLog("Missing required actions for lookdev replay.");
    return;
  }

  deps.onStatus("Scripted replay (real validator): Step 1/3 — Validating lookdev patch...");
  deps.onLog("Step 1: Validating studio_soft + warm anodized material YAML via real check_scene...");

  const checkRes = (await checkAction.execute(
    { yaml: LOOKDEV_REPLAY_2_YAML },
    { callerOrigin: "local" },
  )) as { ok: boolean; valid?: boolean; diagnostics?: Diagnostic[] };

  deps.editor.setDiagnostics(checkRes.diagnostics ?? []);
  deps.onLog(
    `Step 1: Real check_scene valid=${String(checkRes.valid)} (${(checkRes.diagnostics ?? []).length} diagnostic(s)).`,
  );

  const updateArgs = {
    yaml: LOOKDEV_REPLAY_2_YAML,
    summary: "Apply studio_soft lighting, warm metallic dial finish, and close front framing",
  };
  const confirmed = await deps.confirmIrreversible("update_scene_yaml", updateArgs);
  if (!confirmed) {
    deps.onStatus("Scripted replay (real validator): Cancelled by visitor.");
    deps.onLog("Step 2: Visitor declined confirmation; scene left unchanged.");
    return;
  }

  deps.onStatus("Scripted replay (real validator): Step 2/3 — Compiling lookdev scene...");
  const applyRes = (await updateAction.execute(updateArgs, {
    callerOrigin: "local",
  })) as { ok: boolean; elapsed_ms?: number; message?: string };

  if (!applyRes.ok) {
    deps.onStatus("Scripted replay (real validator): Compile failed.");
    deps.onLog(`Step 2: Compile failed: ${applyRes.message ?? "unknown error"}`);
    return;
  }

  deps.onStatus("Scripted replay (real validator): Step 3/3 — Framing camera (three_quarter)...");
  camAction.execute({ view: "three_quarter" }, { callerOrigin: "local" });
  deps.onLog(
    `Step 3: Compiled in ${applyRes.elapsed_ms ?? "?"} ms and invoked set_camera_view('three_quarter') (use Reset View to restore shot camera).`,
  );
  deps.onStatus("Scripted replay (real validator): Completed (lookdev & framing).");
}
