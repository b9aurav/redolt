import type { StudioTransport } from "../transport/studio-transport";
import { validateYamlLimits } from "../worker/limits";

export const CONFIRMED_YAML_STORAGE_KEY = "redolt_studio:confirmed_yaml";
export const STUDIO_SYNC_CHANNEL = "redolt_studio:sync";

export const WRITE_CALLER_ORIGINS = [
  "https://redolt-caller.github.io",
  "http://localhost:8082",
  "http://[::1]:8082",
  "http://127.0.0.1:8082",
];

function hostLabel(origin?: string): string {
  if (!origin) return "an external site";
  try {
    return new URL(origin).host || origin;
  } catch {
    return origin;
  }
}

function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  text?: string,
  className?: string,
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function persistConfirmedScene(yaml: string, summary: string | null): void {
  const payload = { yaml, summary, updatedAt: Date.now() };
  try {
    window.localStorage?.setItem(CONFIRMED_YAML_STORAGE_KEY, JSON.stringify(payload));
  } catch {
    // Ignore storage partitioning or privacy mode restrictions cleanly.
  }
  try {
    if (typeof BroadcastChannel !== "undefined") {
      const ch = new BroadcastChannel(STUDIO_SYNC_CHANNEL);
      ch.postMessage({ type: "CONFIRMED_YAML", ...payload });
      ch.close();
    }
  } catch {
    // Ignore BroadcastChannel errors when unavailable.
  }
}

/**
 * Top-level confirmation window on Redolt Studio's own origin for external
 * update_scene_yaml calls. Never mutates state without visitor confirmation.
 */
export async function runBridgeUpdateWindow(
  args: Record<string, unknown>,
  callerOrigin: string,
  deps: {
    getTransport: () => StudioTransport;
  },
): Promise<Record<string, unknown>> {
  const nextYaml = typeof args.yaml === "string" ? args.yaml : "";
  const summary =
    typeof args.summary === "string" && args.summary.trim()
      ? args.summary.trim()
      : null;

  const limitCheck = validateYamlLimits(nextYaml);
  if (!limitCheck.ok) {
    return {
      ok: false,
      reason: limitCheck.reason ?? "E_LIMIT_EXCEEDED",
      message: limitCheck.detail ?? limitCheck.message ?? "YAML limit exceeded.",
    };
  }

  const transport = deps.getTransport();
  const access = transport.peekCallerAccess(callerOrigin);
  if (!access.ok) {
    return {
      ok: false,
      reason: access.reason,
      retry_after_ms: access.retry_after_ms,
      message: access.detail,
    };
  }

  void transport.start();

  return new Promise((resolve) => {
    let settled = false;
    const finish = (result: Record<string, unknown>) => {
      if (settled) return;
      settled = true;
      resolve(result);
    };

    document.title = "Redolt Studio — Confirm Scene YAML Update";
    document.body.textContent = "";
    document.body.style.cssText =
      "margin:0;padding:24px;font:14px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#f8fafc;color:#0f172a;";

    const card = el("main");
    card.style.cssText =
      "max-width:680px;margin:0 auto;background:#ffffff;border:1px solid #d0d7de;border-radius:10px;padding:20px;";

    const heading = el("h1", "Apply scene YAML update?");
    heading.style.cssText = "margin:0 0 8px;font-size:20px;";

    const intro = el(
      "p",
      `The assistant on ${hostLabel(callerOrigin)} wants to validate, compile, and apply this Redolt scene YAML. Review the YAML below before confirming.`,
    );
    intro.style.cssText = "margin:0 0 14px;color:#334155;";

    const meta = el("dl");
    meta.style.cssText =
      "display:grid;grid-template-columns:130px 1fr;gap:6px 12px;margin:0 0 14px;font-size:13px;";
    const addMeta = (label: string, val: string) => {
      const dt = el("dt", label);
      dt.style.fontWeight = "600";
      const dd = el("dd", val);
      dd.style.margin = "0";
      meta.append(dt, dd);
    };
    addMeta("Caller origin", callerOrigin);
    addMeta("Payload size", `${limitCheck.bytes} bytes (${limitCheck.lines} lines)`);
    if (summary) addMeta("Summary", summary);

    const previewLabel = el("div", "Candidate YAML");
    previewLabel.style.cssText = "font-weight:600;font-size:13px;margin-bottom:6px;";

    const pre = el("pre", nextYaml);
    pre.style.cssText =
      "margin:0 0 16px;padding:12px;max-height:240px;overflow:auto;background:#0f172a;color:#e2e8f0;border-radius:6px;font:12px/1.45 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;white-space:pre-wrap;overflow-wrap:anywhere;";

    const status = el("p", "Compiler status: Waiting for Pyodide Stage 1 worker...");
    status.style.cssText = "margin:0 0 14px;font-size:13px;color:#475569;";
    status.setAttribute("role", "status");

    const errorBox = el("pre");
    errorBox.hidden = true;
    errorBox.style.cssText =
      "margin:0 0 14px;padding:10px;background:#fef2f2;border:1px solid #fecaca;color:#991b1b;border-radius:6px;font:12px/1.4 ui-monospace,monospace;white-space:pre-wrap;";

    const actionsRow = el("div");
    actionsRow.style.cssText = "display:flex;flex-wrap:wrap;gap:10px;";

    const confirmBtn = el("button", "Apply YAML update");
    confirmBtn.type = "button";
    confirmBtn.style.cssText =
      "padding:8px 16px;border-radius:6px;border:1px solid #1d4ed8;background:#1d4ed8;color:#fff;font:600 14px inherit;cursor:pointer;";

    const cancelBtn = el("button", "Keep current YAML");
    cancelBtn.type = "button";
    cancelBtn.style.cssText =
      "padding:8px 16px;border-radius:6px;border:1px solid #cbd5e1;background:#fff;color:#0f172a;font:600 14px inherit;cursor:pointer;";

    const unsubscribe = transport.onStateChange((state) => {
      if (state === "READY") {
        status.textContent = "Compiler status: Pyodide Stage 1 ready.";
      } else if (state === "BOOTING") {
        status.textContent = "Compiler status: Booting self-hosted Pyodide worker...";
      } else {
        status.textContent = "Compiler status: Restarting worker...";
      }
    });

    const cancel = () => {
      unsubscribe();
      finish({
        ok: false,
        reason: "Visitor declined scene YAML update on Redolt Studio.",
      });
    };

    cancelBtn.addEventListener("click", cancel);
    window.addEventListener("beforeunload", cancel, { once: true });

    confirmBtn.addEventListener("click", async () => {
      confirmBtn.disabled = true;
      cancelBtn.disabled = true;
      errorBox.hidden = true;
      status.textContent = "Validating and compiling scene YAML...";

      if (transport.getState() !== "READY") {
        const ready = await transport.whenReady(25_000);
        if (!ready) {
          unsubscribe();
          finish({
            ok: false,
            reason: "E_NOT_READY",
            retry_after_ms: 2000,
            message: "Pyodide Stage 1 compiler is still booting; retry shortly.",
          });
          return;
        }
      }

      const compiled = await transport.compile(nextYaml, {
        fileLabel: "scene.yaml",
        caller: callerOrigin,
      });

      if (!compiled.ok || !compiled.ir || !compiled.meshes) {
        const diagText =
          compiled.diagnostics.length > 0
            ? compiled.diagnostics
                .map((d) => `${d.code} [${d.line}:${d.column}] (${d.path}): ${d.message}`)
                .join("\n")
            : compiled.detail ?? "Scene YAML failed Stage 1 compilation.";
        errorBox.textContent = diagText;
        errorBox.hidden = false;
        status.textContent = "Compilation failed; nothing was applied.";
        unsubscribe();
        finish({
          ok: false,
          reason: compiled.reason ?? "E_SCHEMA",
          retry_after_ms: compiled.retry_after_ms,
          message: compiled.detail ?? compiled.diagnostics[0]?.message ?? "Compilation failed.",
          diagnostics: compiled.diagnostics,
        });
        return;
      }

      persistConfirmedScene(nextYaml, summary);
      status.textContent = `Applied cleanly (${compiled.ir.objects.length} nodes).`;
      unsubscribe();
      finish({
        ok: true,
        applied: true,
        filename: "scene.yaml",
        line_count: limitCheck.lines,
        byte_length: limitCheck.bytes,
        object_count: compiled.ir.objects.length,
        diagnostics: compiled.diagnostics,
        elapsed_ms: compiled.elapsedMs,
        summary,
      });
    });

    actionsRow.append(confirmBtn, cancelBtn);
    card.append(heading, intro, meta, previewLabel, pre, status, errorBox, actionsRow);
    document.body.append(card);
    cancelBtn.focus();
  });
}
