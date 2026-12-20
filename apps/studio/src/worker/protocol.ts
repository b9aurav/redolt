import type { SceneIR } from "@engine-three/types";

export interface Diagnostic {
  code: string;
  severity: "error" | "warning";
  line: number;
  column: number;
  path: string;
  message: string;
  hint?: string | null;
}

export interface ModelInfo {
  name: string;
  path: string;
  source: "bundled" | "builtin";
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
    }
  | {
      id: string;
      type: "COMPILE";
      yaml: string;
      fileLabel?: string;
    }
  | {
      id: string;
      type: "LIST_MODELS";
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
