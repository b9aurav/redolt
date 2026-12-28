import type { CompiledMeshBuffers } from "@engine-three/scene";
import type {
  CsgGeometryIR,
  ExtrudeGeometryIR,
  LatheGeometryIR,
  SceneIR,
  SdfGeometryIR,
} from "@engine-three/types";
import type {
  CompiledSolidPayload,
  GeometryCompileJob,
  GeometryWorkerRequest,
  GeometryWorkerResponse,
  NodeGeometryTelemetry,
} from "./geometry.worker";

export type { CompiledSolidPayload, NodeGeometryTelemetry };

export class StaleGeometryRequestError extends Error {
  constructor() {
    super("Superseded by newer geometry compilation request");
    this.name = "StaleGeometryRequestError";
  }
}

const MANIFOLD_KINDS = new Set(["extrude", "lathe", "csg", "sdf"]);

export function sceneRequiresGeometryWorker(ir: SceneIR): boolean {
  return ir.objects.some((node) => MANIFOLD_KINDS.has(node.geometry.kind));
}

export class GeometryWorkerClient {
  private worker: Worker | null = null;
  private latestRequestId = 0;
  private pending = new Map<
    number,
    { resolve: (res: CompiledSolidPayload[]) => void; reject: (err: Error) => void }
  >();

  private ensureWorker(): Worker {
    if (!this.worker) {
      this.worker = new Worker(new URL("./geometry.worker.ts", import.meta.url), {
        type: "module",
      });
      this.worker.onmessage = (event: MessageEvent<GeometryWorkerResponse>) => {
        const msg = event.data;
        const entry = this.pending.get(msg.requestId);
        if (!entry) return;
        this.pending.delete(msg.requestId);
        if (msg.requestId !== this.latestRequestId) {
          entry.reject(new StaleGeometryRequestError());
          return;
        }
        if (msg.ok && msg.results) {
          entry.resolve(msg.results);
        } else {
          entry.reject(new Error(msg.error || "Geometry worker failed"));
        }
      };
      this.worker.onerror = (err: ErrorEvent) => {
        const failure = new Error(err.message || "Geometry worker crashed");
        for (const [, entry] of this.pending) {
          entry.reject(failure);
        }
        this.pending.clear();
        this.worker?.terminate();
        this.worker = null;
      };
    }
    return this.worker;
  }

  async compileSceneSolids(ir: SceneIR): Promise<{
    meshesByNodeId: Map<string, CompiledMeshBuffers>;
    telemetryByNodeId: Map<string, NodeGeometryTelemetry>;
  }> {
    const jobs: GeometryCompileJob[] = [];
    for (const node of ir.objects) {
      if (MANIFOLD_KINDS.has(node.geometry.kind)) {
        jobs.push({
          nodeId: node.id,
          geometry: node.geometry as
            | ExtrudeGeometryIR
            | LatheGeometryIR
            | CsgGeometryIR
            | SdfGeometryIR,
        });
      }
    }

    const meshesByNodeId = new Map<string, CompiledMeshBuffers>();
    const telemetryByNodeId = new Map<string, NodeGeometryTelemetry>();
    if (jobs.length === 0) {
      return { meshesByNodeId, telemetryByNodeId };
    }

    const requestId = ++this.latestRequestId;
    // Reject any older still-in-flight jobs as stale immediately
    for (const [oldId, oldEntry] of this.pending.entries()) {
      if (oldId < requestId) {
        this.pending.delete(oldId);
        oldEntry.reject(new StaleGeometryRequestError());
      }
    }

    const worker = this.ensureWorker();
    const compiled = await new Promise<CompiledSolidPayload[]>((resolve, reject) => {
      this.pending.set(requestId, { resolve, reject });
      const req: GeometryWorkerRequest = { requestId, jobs };
      worker.postMessage(req);
    });

    for (const item of compiled) {
      meshesByNodeId.set(item.nodeId, {
        positions: item.positions,
        normals: item.normals,
        indices: item.indices,
      });
      telemetryByNodeId.set(item.nodeId, item.telemetry);
    }
    return { meshesByNodeId, telemetryByNodeId };
  }

  dispose(): void {
    for (const [, entry] of this.pending) {
      entry.reject(new Error("Geometry worker disposed"));
    }
    this.pending.clear();
    this.worker?.terminate();
    this.worker = null;
  }
}
