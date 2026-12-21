interface BenchPromptEntry {
  id: string;
  description: string;
  expected_ops: string[];
}

interface BenchTaskResult {
  prompt_id: string;
  passed: boolean;
  error_code: string | null;
  error_message: string | null;
  total_triangles: number;
}

interface BenchSnapshot {
  source: string;
  prompt_count: number;
  prompts: BenchPromptEntry[];
  reference_run: {
    model_name: string;
    total: number;
    passed: number;
    pass_rate: number;
    median_repair_turns: number;
    results: BenchTaskResult[];
  };
  comparative_runs_available: boolean;
  note: string;
}

export class BenchPanel {
  private readonly container: HTMLElement;
  private readonly baseUrl: string;

  constructor(options: { container: HTMLElement; baseUrl: string }) {
    this.container = options.container;
    this.baseUrl = options.baseUrl;
    void this.loadAndRender();
  }

  private async loadAndRender(): Promise<void> {
    const details = document.createElement("details");
    details.className = "bench-drawer";
    details.open = true;

    const summary = document.createElement("summary");
    summary.textContent = "Benchmark Evidence (model_agent_bench)";
    details.appendChild(summary);

    const body = document.createElement("div");
    body.className = "bench-body";
    details.appendChild(body);
    this.container.appendChild(details);

    try {
      const res = await fetch(`${this.baseUrl}preload/bench.json`, { cache: "no-store" });
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}`);
      }
      const data = (await res.json()) as BenchSnapshot;
      this.renderSnapshot(body, data);
    } catch (error) {
      const fallback = document.createElement("p");
      fallback.className = "bench-note";
      fallback.textContent = `Benchmark snapshot unavailable (${String(error)}). Source: benchmarks/model_agent_bench/.`;
      body.appendChild(fallback);
    }
  }

  private renderSnapshot(body: HTMLElement, data: BenchSnapshot): void {
    const metrics = document.createElement("div");
    metrics.className = "bench-metrics";

    const cards: Array<[string, string]> = [
      ["Tasks (N)", String(data.prompt_count)],
      ["Reference Model", data.reference_run.model_name],
      [
        "Stage 1 + Manifold Pass",
        `${data.reference_run.passed}/${data.reference_run.total} (${Math.round(data.reference_run.pass_rate * 100)}%)`,
      ],
      ["Comparative LLM Runs", data.comparative_runs_available ? "Archived" : "None archived"],
    ];

    for (const [label, value] of cards) {
      const card = document.createElement("div");
      card.className = "bench-metric-card";
      const k = document.createElement("span");
      k.className = "bench-metric-label";
      k.textContent = label;
      const v = document.createElement("strong");
      v.className = "bench-metric-value";
      v.textContent = value;
      card.append(k, v);
      metrics.appendChild(card);
    }
    body.appendChild(metrics);

    const table = document.createElement("table");
    table.className = "bench-table";
    const thead = document.createElement("thead");
    thead.innerHTML =
      "<tr><th>Task ID</th><th>Ops</th><th>Reference Check</th><th>Triangles</th></tr>";
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    const byId = new Map(data.reference_run.results.map((r) => [r.prompt_id, r]));
    for (const prompt of data.prompts) {
      const res = byId.get(prompt.id);
      const tr = document.createElement("tr");

      const tdId = document.createElement("td");
      tdId.textContent = prompt.id;

      const tdOps = document.createElement("td");
      tdOps.textContent = prompt.expected_ops.join(", ");

      const tdPass = document.createElement("td");
      tdPass.textContent = res ? (res.passed ? "PASS" : `FAIL (${res.error_code ?? "ERR"})`) : "—";

      const tdTris = document.createElement("td");
      tdTris.textContent = res ? res.total_triangles.toLocaleString() : "—";

      tr.append(tdId, tdOps, tdPass, tdTris);
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    body.appendChild(table);

    const note = document.createElement("p");
    note.className = "bench-note";
    note.textContent = `${data.note} Source: ${data.source}.`;
    body.appendChild(note);
  }
}
