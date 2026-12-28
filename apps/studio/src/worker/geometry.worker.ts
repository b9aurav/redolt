/// <reference lib="webworker" />

import Module, { type ManifoldToplevel } from "manifold-3d";
import manifoldWasmUrl from "manifold-3d/manifold.wasm?url";
import type {
  CsgGeometryIR,
  CsgNodeIR,
  ExtrudeGeometryIR,
  LatheGeometryIR,
  SdfGeometryIR,
  SdfNodeIR,
} from "@engine-three/types";
import { evalSdf } from "./sdf-eval";

export interface NodeGeometryTelemetry {
  nodeId: string;
  triCount: number;
  bboxZUp: [[number, number, number], [number, number, number]];
  volumeM3: number;
  surfaceAreaM2: number;
  isWatertight: boolean;
}

export interface CompiledSolidPayload {
  nodeId: string;
  positions: Float32Array;
  normals: Float32Array;
  indices: Uint32Array;
  telemetry: NodeGeometryTelemetry;
}

export interface GeometryCompileJob {
  nodeId: string;
  geometry: ExtrudeGeometryIR | LatheGeometryIR | CsgGeometryIR | SdfGeometryIR;
}

export interface GeometryWorkerRequest {
  requestId: number;
  jobs: GeometryCompileJob[];
}

export interface GeometryWorkerResponse {
  requestId: number;
  ok: boolean;
  results?: CompiledSolidPayload[];
  error?: string;
}

const MAX_SDF_VOXELS = 262_144;
const MAX_TREE_DEPTH = 16;
const MIN_SEGMENTS = 3;
const MAX_SEGMENTS = 128;

interface Deletable {
  delete: () => void;
}

class WasmArena {
  private readonly handles: Deletable[] = [];

  track<T extends Deletable>(handle: T): T {
    this.handles.push(handle);
    return handle;
  }

  dispose(): void {
    for (let i = this.handles.length - 1; i >= 0; i--) {
      try {
        this.handles[i].delete();
      } catch {
        // Ignore double-delete cleanly
      }
    }
    this.handles.length = 0;
  }
}

function clampSegments(val: number | undefined, fallback = 32): number {
  const n = typeof val === "number" && Number.isFinite(val) ? Math.round(val) : fallback;
  return Math.max(MIN_SEGMENTS, Math.min(MAX_SEGMENTS, n));
}

function normalizeBounds(
  bounds: [[number, number, number], [number, number, number]],
): { min: [number, number, number]; max: [number, number, number] } {
  const [rawMin, rawMax] = bounds;
  const lo: [number, number, number] = [Number(rawMin[0]), Number(rawMin[1]), Number(rawMin[2])];
  const hi: [number, number, number] = [Number(rawMax[0]), Number(rawMax[1]), Number(rawMax[2])];
  for (let i = 0; i < 3; i++) {
    if (!(hi[i] > lo[i])) {
      throw new Error(`Invalid SDF bounds: min[${i}]=${lo[i]} >= max[${i}]=${hi[i]}`);
    }
  }
  return { min: lo, max: hi };
}

function clampSdfEdgeLength(
  box: { min: [number, number, number]; max: [number, number, number] },
  edgeLength: number,
): number {
  const dx = Math.max(1e-6, box.max[0] - box.min[0]);
  const dy = Math.max(1e-6, box.max[1] - box.min[1]);
  const dz = Math.max(1e-6, box.max[2] - box.min[2]);
  const vol = dx * dy * dz;
  const minEdge = Math.cbrt(vol / MAX_SDF_VOXELS);
  let clamped = Math.max(Number(edgeLength) || minEdge, minEdge);
  if (vol / (clamped * clamped * clamped) > MAX_SDF_VOXELS) {
    clamped = Math.ceil(minEdge * 1_000_000) / 1_000_000;
  }
  return clamped;
}

let wasmModPromise: Promise<ManifoldToplevel> | null = null;

async function getManifold(): Promise<ManifoldToplevel> {
  if (!wasmModPromise) {
    wasmModPromise = (async () => {
      const m = await Module({
        locateFile: () => manifoldWasmUrl,
      });
      m.setup();
      return m;
    })();
  }
  return wasmModPromise;
}

type ManifoldHandle = ReturnType<ManifoldToplevel["Manifold"]["cube"]>;

function applyTransform(
  arena: WasmArena,
  solid: ManifoldHandle,
  spec: {
    scale?: [number, number, number];
    rotate_deg?: [number, number, number];
    translate?: [number, number, number];
  },
): ManifoldHandle {
  let cur = solid;
  if (spec.scale) {
    const [sx, sy, sz] = spec.scale;
    if (sx !== 1 || sy !== 1 || sz !== 1) {
      cur = arena.track(cur.scale([sx, sy, sz]));
    }
  }
  if (spec.rotate_deg) {
    const [rx, ry, rz] = spec.rotate_deg;
    if (rx !== 0 || ry !== 0 || rz !== 0) {
      cur = arena.track(cur.rotate([rx, ry, rz]));
    }
  }
  if (spec.translate) {
    const [tx, ty, tz] = spec.translate;
    if (tx !== 0 || ty !== 0 || tz !== 0) {
      cur = arena.track(cur.translate([tx, ty, tz]));
    }
  }
  return cur;
}

function buildSdfSolid(
  mod: ManifoldToplevel,
  arena: WasmArena,
  root: SdfNodeIR,
  bounds: [[number, number, number], [number, number, number]],
  edgeLength: number,
): ManifoldHandle {
  const normBox = normalizeBounds(bounds);
  const clampedEdge = clampSdfEdgeLength(normBox, edgeLength);
  // Manifold treats positive values as inside; negate standard negative-inside SDF
  return arena.track(
    mod.Manifold.levelSet(([x, y, z]) => -evalSdf(root, x, y, z), normBox, clampedEdge),
  );
}

function buildSolid(
  mod: ManifoldToplevel,
  arena: WasmArena,
  node: CsgNodeIR,
  depth = 1,
): ManifoldHandle {
  if (depth > MAX_TREE_DEPTH) {
    throw new Error(`CSG recursion depth ${depth} exceeds max ${MAX_TREE_DEPTH}`);
  }
  const { Manifold, CrossSection, Mesh } = mod;
  let solid: ManifoldHandle;

  switch (node.op) {
    case "box": {
      solid = arena.track(Manifold.cube(node.size, node.center ?? true));
      break;
    }
    case "cylinder": {
      const segs = clampSegments(node.segments, 32);
      const topR = node.top_radius ?? node.radius;
      solid = arena.track(
        Manifold.cylinder(node.height, node.radius, topR, segs, node.center ?? true),
      );
      break;
    }
    case "cone": {
      const segs = clampSegments(node.segments, 32);
      solid = arena.track(
        Manifold.cylinder(node.height, node.radius, node.top_radius ?? 0, segs, node.center ?? true),
      );
      break;
    }
    case "sphere": {
      const segs = clampSegments(node.segments, 32);
      solid = arena.track(Manifold.sphere(node.radius, segs));
      break;
    }
    case "extrude": {
      const cs = arena.track(CrossSection.evenOdd(node.contours));
      const divs = Math.max(0, Math.min(128, Math.round(node.divisions ?? 0)));
      solid = arena.track(
        Manifold.extrude(
          cs,
          node.height,
          divs,
          node.twist_deg ?? 0,
          node.scale_top ?? [1, 1],
          node.center ?? false,
        ),
      );
      break;
    }
    case "lathe": {
      const cs = arena.track(CrossSection.evenOdd(node.contours));
      const segs = clampSegments(node.segments, 32);
      solid = arena.track(Manifold.revolve(cs, segs, node.revolve_deg ?? 360));
      break;
    }
    case "mesh": {
      const vertProperties = new Float32Array(node.vertices.length * 3);
      for (let i = 0; i < node.vertices.length; i++) {
        const [x, y, z] = node.vertices[i];
        vertProperties[i * 3] = x;
        vertProperties[i * 3 + 1] = y;
        vertProperties[i * 3 + 2] = z;
      }
      const triVerts = new Uint32Array(node.faces.length * 3);
      for (let i = 0; i < node.faces.length; i++) {
        const [a, b, c] = node.faces[i];
        triVerts[i * 3] = a;
        triVerts[i * 3 + 1] = b;
        triVerts[i * 3 + 2] = c;
      }
      const meshObj = new Mesh({ numProp: 3, vertProperties, triVerts });
      solid = arena.track(new Manifold(meshObj));
      break;
    }
    case "sdf": {
      solid = buildSdfSolid(mod, arena, node.root, node.bounds, node.edge_length);
      break;
    }
    case "union": {
      const parts = node.children.map((ch) => buildSolid(mod, arena, ch, depth + 1));
      solid = arena.track(Manifold.union(parts));
      break;
    }
    case "subtract": {
      let acc = buildSolid(mod, arena, node.children[0], depth + 1);
      for (let i = 1; i < node.children.length; i++) {
        const rhs = buildSolid(mod, arena, node.children[i], depth + 1);
        acc = arena.track(acc.subtract(rhs));
      }
      solid = acc;
      break;
    }
    case "intersect": {
      let acc = buildSolid(mod, arena, node.children[0], depth + 1);
      for (let i = 1; i < node.children.length; i++) {
        const rhs = buildSolid(mod, arena, node.children[i], depth + 1);
        acc = arena.track(acc.intersect(rhs));
      }
      solid = acc;
      break;
    }
  }

  return applyTransform(arena, solid, node);
}

function buildJobSolid(
  mod: ManifoldToplevel,
  arena: WasmArena,
  job: GeometryCompileJob,
): { solid: ManifoldHandle; smoothAngle: number } {
  const g = job.geometry;
  if (g.kind === "extrude") {
    const cs = arena.track(mod.CrossSection.evenOdd(g.contours));
    const divs = Math.max(0, Math.min(128, Math.round(g.divisions ?? 0)));
    const solid = arena.track(
      mod.Manifold.extrude(
        cs,
        g.height,
        divs,
        g.twist_deg ?? 0,
        g.scale_top ?? [1, 1],
        g.center ?? false,
      ),
    );
    return { solid, smoothAngle: g.smooth_angle ?? 35 };
  }
  if (g.kind === "lathe") {
    const cs = arena.track(mod.CrossSection.evenOdd(g.contours));
    const segs = clampSegments(g.segments, 32);
    const solid = arena.track(mod.Manifold.revolve(cs, segs, g.revolve_deg ?? 360));
    return { solid, smoothAngle: g.smooth_angle ?? 35 };
  }
  if (g.kind === "sdf") {
    const solid = buildSdfSolid(mod, arena, g.root, g.bounds, g.edge_length);
    return { solid, smoothAngle: g.smooth_angle ?? 45 };
  }
  return {
    solid: buildSolid(mod, arena, g.tree, 1),
    smoothAngle: g.smooth_angle ?? 35,
  };
}

function compileJobs(mod: ManifoldToplevel, jobs: GeometryCompileJob[]): CompiledSolidPayload[] {
  const out: CompiledSolidPayload[] = [];

  for (const job of jobs) {
    const arena = new WasmArena();
    try {
      const { solid, smoothAngle } = buildJobSolid(mod, arena, job);
      const normSolid = arena.track(solid.calculateNormals(smoothAngle));
      const rawMesh = normSolid.getMesh();

      const numVert = rawMesh.numVert;
      const numProp = rawMesh.numProp;
      const vp = rawMesh.vertProperties;
      const positions = new Float32Array(numVert * 3);
      const normals = new Float32Array(numVert * 3);
      const hasNormals = numProp >= 6;

      for (let i = 0; i < numVert; i++) {
        const base = i * numProp;
        positions[i * 3] = vp[base];
        positions[i * 3 + 1] = vp[base + 1];
        positions[i * 3 + 2] = vp[base + 2];
        if (hasNormals) {
          normals[i * 3] = vp[base + 3];
          normals[i * 3 + 1] = vp[base + 4];
          normals[i * 3 + 2] = vp[base + 5];
        } else {
          normals[i * 3] = 0;
          normals[i * 3 + 1] = 0;
          normals[i * 3 + 2] = 1;
        }
      }

      const indices = new Uint32Array(rawMesh.triVerts);
      const bbox = solid.boundingBox();
      const status = solid.status() as unknown;
      const isWatertight = status === "NoError" || status === 0;
      const r6 = (v: number) => {
        const r = Math.round(v * 1e6) / 1e6;
        return r === 0 ? 0 : r;
      };

      out.push({
        nodeId: job.nodeId,
        positions,
        normals,
        indices,
        telemetry: {
          nodeId: job.nodeId,
          triCount: rawMesh.numTri,
          bboxZUp: [
            [r6(bbox.min[0]), r6(bbox.min[1]), r6(bbox.min[2])],
            [r6(bbox.max[0]), r6(bbox.max[1]), r6(bbox.max[2])],
          ],
          volumeM3: r6(solid.volume()),
          surfaceAreaM2: r6(solid.surfaceArea()),
          isWatertight,
        },
      });
    } finally {
      arena.dispose();
    }
  }

  return out;
}

const workerCtx = self as unknown as DedicatedWorkerGlobalScope;

workerCtx.onmessage = async (event: MessageEvent<GeometryWorkerRequest>) => {
  const { requestId, jobs } = event.data;
  try {
    const mod = await getManifold();
    const results = compileJobs(mod, jobs);
    const transfers: ArrayBuffer[] = [];
    for (const r of results) {
      transfers.push(r.positions.buffer as ArrayBuffer, r.normals.buffer as ArrayBuffer, r.indices.buffer as ArrayBuffer);
    }
    const reply: GeometryWorkerResponse = { requestId, ok: true, results };
    workerCtx.postMessage(reply, transfers);
  } catch (err) {
    const reply: GeometryWorkerResponse = {
      requestId,
      ok: false,
      error: err instanceof Error ? err.message : String(err),
    };
    workerCtx.postMessage(reply);
  }
};
