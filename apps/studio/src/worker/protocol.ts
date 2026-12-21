import type { SceneIR } from "@engine-three/types";

export interface Diagnostic {
  code: string;
  severity: "error" | "warning";
  file?: string | null;
  line: number;
  column: number;
  path: string;
  message: string;
  hint?: string | null;
}

export interface SpatialObjectSummary {
  id: string;
  size_m: [number, number, number];
  min_m: [number, number, number];
  max_m: [number, number, number];
  anchor: string | null;
}

export interface SpatialCameraSummary {
  id: string;
  target: string;
  in_frame: "full" | "partial" | "outside";
  viewport_width_pct?: number;
  viewport_height_pct: number;
  clipped_edges: string[];
}

export interface SpatialSummary {
  objects: SpatialObjectSummary[];
  cameras: SpatialCameraSummary[];
}

export interface ModelInfo {
  name: string;
  path: string;
  source: "bundled" | "builtin" | "custom";
  params: string[];
}

export type WorkerRequest =
  | {
      id: string;
      type: "INIT";
      baseUrl: string;
    }
  | {
      id: string;
      type: "CHECK";
      yaml: string;
      verifyGeometry?: boolean;
      fileLabel?: string;
      modelOverrides?: Record<string, string>;
    }
  | {
      id: string;
      type: "COMPILE";
      yaml: string;
      fileLabel?: string;
      modelOverrides?: Record<string, string>;
    }
  | {
      id: string;
      type: "LIST_MODELS";
      modelOverrides?: Record<string, string>;
    };

export interface InitResponse {
  id: string;
  type: "READY";
  ok: boolean;
  pyodideVersion?: string;
  models?: ModelInfo[];
  error?: string;
}

export interface CheckResponse {
  id: string;
  type: "CHECK_RESULT";
  ok: boolean;
  valid: boolean;
  reason?: string;
  diagnostics: Diagnostic[];
  spatialSummary?: SpatialSummary;
  elapsedMs?: number;
}

export interface CompileResponse {
  id: string;
  type: "COMPILE_RESULT";
  ok: boolean;
  reason?: string;
  ir?: SceneIR;
  irJson?: string;
  meshes?: Record<string, ArrayBuffer>;
  diagnostics: Diagnostic[];
  spatialSummary?: SpatialSummary;
  elapsedMs?: number;
}

export interface ListModelsResponse {
  id: string;
  type: "LIST_MODELS_RESULT";
  ok: boolean;
  models: ModelInfo[];
  error?: string;
}

export type WorkerResponse =
  | InitResponse
  | CheckResponse
  | CompileResponse
  | ListModelsResponse;
