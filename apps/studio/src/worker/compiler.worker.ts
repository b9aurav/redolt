/// <reference lib="webworker" />

import { validateModelOverridePath, validateScenePayloadLimits } from "./limits";
import type { Diagnostic, ModelInfo, SpatialSummary, WorkerRequest, WorkerResponse } from "./protocol";

interface PyProxyLike {
  toJs: (opts?: Record<string, unknown>) => unknown;
  destroy?: () => void;
}

interface PyodideInstance {
  FS: {
    mkdir: (path: string) => void;
    writeFile: (path: string, data: string | Uint8Array, opts?: { encoding?: string }) => void;
    unlink?: (path: string) => void;
  };
  globals: {
    set: (name: string, value: unknown) => void;
  };
  loadPackage: (pkgs: string | string[]) => Promise<void>;
  runPython: (code: string) => unknown;
}

interface WheelManifest {
  pyodideVersion: string;
  localWheels: string[];
  mountedModels: string[];
  mountedExamples: string[];
  mountedAssets: string[];
}

const ctx = self as unknown as DedicatedWorkerGlobalScope;

let pyodide: PyodideInstance | null = null;
let initialized = false;
const bundledModelContents = new Map<string, string>();
const dirtyModelPaths = new Set<string>();

function ensureDir(fs: PyodideInstance["FS"], dirPath: string): void {
  const parts = dirPath.split("/").filter(Boolean);
  let cur = "";
  for (const part of parts) {
    cur += `/${part}`;
    try {
      fs.mkdir(cur);
    } catch {
      // Directory already exists
    }
  }
}

function writeEmscriptenFile(
  fs: PyodideInstance["FS"],
  fullPath: string,
  content: string | Uint8Array,
): void {
  const parent = fullPath.slice(0, fullPath.lastIndexOf("/"));
  if (parent) {
    ensureDir(fs, parent);
  }
  if (typeof content === "string") {
    fs.writeFile(fullPath, content, { encoding: "utf8" });
  } else {
    fs.writeFile(fullPath, content);
  }
}

const STUDIO_PYTHON_RUNTIME = `
import importlib.resources as _res
import json as _json
import os as _os
from pathlib import Path as _Path

_os.chdir("/tmp/project")

from engine_core.compile import compile_parsed as _compile_parsed
from engine_core.errors import Stage1Diagnostic as _Stage1Diagnostic, Stage1Error as _Stage1Error
from engine_core.models import ModelError as _ModelError, load_model_file as _load_model_file
from engine_core.parse import parse_config_text as _parse_config_text
from engine_core.spatial_checks import analyze_compiled_scene as _analyze_compiled_scene
from engine_core.web_export import split_and_pack_emsh as _split_and_pack_emsh
from engine_geometry import GeometryError as _GeometryError, MeshCache as _MeshCache, build_mesh as _build_mesh, verify_mesh as _verify_mesh

_STUDIO_MESH_CACHE = _MeshCache("/tmp/project/.engine_cache/meshes")
_LOCAL_MESH_AABB_CACHE = {}
_VERIFIED_VERTS_BY_HASH = {}


def _diag_to_dict(diag, severity: str):
    return {
        "code": str(diag.code),
        "severity": severity,
        "file": str(diag.src.file) if getattr(diag.src, "file", None) else None,
        "line": int(diag.src.line),
        "column": int(diag.src.column),
        "path": str(diag.src.yaml_path),
        "message": str(diag.message),
        "hint": str(diag.hint) if diag.hint is not None else None,
    }


def _model_error_to_dict(exc):
    src = getattr(exc, "src", None)
    if isinstance(src, dict):
        f = src.get("file")
        line = int(src.get("line") or 1)
        col = int(src.get("column") or 1)
        ypath = str(src.get("yaml_path") or "<model>")
    elif src is not None:
        f = getattr(src, "file", None)
        line = int(getattr(src, "line", 1) or 1)
        col = int(getattr(src, "column", 1) or 1)
        ypath = str(getattr(src, "yaml_path", "<model>") or "<model>")
    else:
        f, line, col, ypath = None, 1, 1, "<model>"
    return {
        "code": str(exc.code),
        "severity": "error",
        "file": str(f) if f else None,
        "line": line,
        "column": col,
        "path": ypath,
        "message": str(exc.message),
        "hint": getattr(exc, "hint", None),
    }


def _studio_verify_meshes(ir_dict, pack_emsh: bool):
    mesh_buffers = {}
    diags = []
    for node in ir_dict.get("objects", []):
        geom = node.get("geometry") or {}
        if geom.get("kind") != "mesh_recipe":
            continue
        recipe_hash = str(geom.get("recipe_hash") or "")
        if not recipe_hash:
            continue
        if pack_emsh and recipe_hash in mesh_buffers:
            continue
        try:
            def _builder(g=geom):
                m = _build_mesh(g["op"], g["args"], g.get("modifiers"))
                _verify_mesh(m)
                return m
            mesh_data, _ = _STUDIO_MESH_CACHE.get_or_build(
                recipe_hash,
                str(geom.get("kernel_version", "0.1.0")),
                _builder,
            )
            if getattr(mesh_data, "vertices", None):
                _VERIFIED_VERTS_BY_HASH[recipe_hash] = mesh_data.vertices
            if pack_emsh:
                mesh_buffers[recipe_hash] = _split_and_pack_emsh(mesh_data)
        except _GeometryError as exc:
            src = node.get("src") or {}
            msg = f"{exc.message} ({exc.hint})" if getattr(exc, "hint", None) else str(exc.message)
            diags.append({
                "code": str(exc.code),
                "severity": "error",
                "file": str(src["file"]) if src.get("file") else None,
                "line": int(src.get("line", 1)),
                "column": int(src.get("column", 1)),
                "path": str(src.get("yaml_path", node.get("id", "<node>"))),
                "message": msg,
                "hint": getattr(exc, "hint", None),
            })
    return diags, mesh_buffers


def studio_check(yaml_text: str, verify_geometry: bool = False, file_label: str = "scene.yaml", override_paths_json: str = "[]") -> str:
    try:
        parsed = _parse_config_text(yaml_text, file_label=file_label)
        override_paths = _json.loads(override_paths_json) if override_paths_json else []
        imported_set = {
            str(x).lstrip("./")
            for x in ((parsed.data.get("import") or []) if isinstance(parsed.data, dict) else [])
            if isinstance(x, str)
        }
        for rel_p in override_paths:
            if rel_p not in imported_set:
                _load_model_file(rel_p, project_root=_Path("/tmp/project"))
        out = _compile_parsed(
            parsed,
            target="threejs",
            project_root=_Path("/tmp/project"),
            allow_preview_approximations=True,
        )
        warnings = [_diag_to_dict(w, "warning") for w in out.warnings]
        ir_dict = _json.loads(out.ir_json)
        if verify_geometry:
            geom_errs, _ = _studio_verify_meshes(ir_dict, pack_emsh=False)
            if geom_errs:
                return _json.dumps({"ok": True, "valid": False, "diagnostics": [*geom_errs, *warnings]})
        spatial = _analyze_compiled_scene(
            ir_dict,
            raw_data=parsed.data,
            source_map=parsed.source_map,
            mesh_cache=_STUDIO_MESH_CACHE,
            local_mesh_aabb_cache=_LOCAL_MESH_AABB_CACHE,
            vertices_by_hash=_VERIFIED_VERTS_BY_HASH,
        )
        all_diags = [*warnings, *spatial["warnings"]]
        return _json.dumps({
            "ok": True,
            "valid": True,
            "diagnostics": all_diags,
            "spatial_summary": spatial["spatial_summary"],
        })
    except _Stage1Error as exc:
        errs = [_diag_to_dict(item, "error") for item in exc.items]
        return _json.dumps({"ok": True, "valid": False, "diagnostics": errs})
    except _ModelError as exc:
        return _json.dumps({
            "ok": True,
            "valid": False,
            "diagnostics": [_model_error_to_dict(exc)],
        })
    except Exception as exc:
        return _json.dumps({
            "ok": True,
            "valid": False,
            "diagnostics": [{
                "code": "E_INTERNAL",
                "severity": "error",
                "file": file_label,
                "line": 1,
                "column": 1,
                "path": "<root>",
                "message": str(exc),
                "hint": None,
            }],
        })


def studio_compile(yaml_text: str, file_label: str = "scene.yaml", override_paths_json: str = "[]"):
    try:
        parsed = _parse_config_text(yaml_text, file_label=file_label)
        override_paths = _json.loads(override_paths_json) if override_paths_json else []
        imported_set = {
            str(x).lstrip("./")
            for x in ((parsed.data.get("import") or []) if isinstance(parsed.data, dict) else [])
            if isinstance(x, str)
        }
        for rel_p in override_paths:
            if rel_p not in imported_set:
                _load_model_file(rel_p, project_root=_Path("/tmp/project"))
        out = _compile_parsed(
            parsed,
            target="threejs",
            project_root=_Path("/tmp/project"),
            allow_preview_approximations=True,
        )
        ir_dict = _json.loads(out.ir_json)
        warnings = [_diag_to_dict(w, "warning") for w in out.warnings]
        geom_errs, mesh_buffers = _studio_verify_meshes(ir_dict, pack_emsh=True)
        if geom_errs:
            return _json.dumps({"ok": False, "diagnostics": [*geom_errs, *warnings]}), {}
        spatial = _analyze_compiled_scene(
            ir_dict,
            raw_data=parsed.data,
            source_map=parsed.source_map,
            mesh_cache=_STUDIO_MESH_CACHE,
            local_mesh_aabb_cache=_LOCAL_MESH_AABB_CACHE,
            vertices_by_hash=_VERIFIED_VERTS_BY_HASH,
        )
        all_diags = [*warnings, *spatial["warnings"]]
        return _json.dumps({
            "ok": True,
            "irJson": out.ir_json,
            "diagnostics": all_diags,
            "spatial_summary": spatial["spatial_summary"],
        }), mesh_buffers
    except _Stage1Error as exc:
        errs = [_diag_to_dict(item, "error") for item in exc.items]
        return _json.dumps({"ok": False, "diagnostics": errs}), {}
    except _ModelError as exc:
        return _json.dumps({
            "ok": False,
            "diagnostics": [_model_error_to_dict(exc)],
        }), {}
    except Exception as exc:
        return _json.dumps({
            "ok": False,
            "diagnostics": [{
                "code": "E_INTERNAL",
                "severity": "error",
                "file": file_label,
                "line": 1,
                "column": 1,
                "path": "<root>",
                "message": str(exc),
                "hint": None,
            }],
        }), {}


def studio_list_models() -> str:
    items = []
    models_dir = _Path("/tmp/project/models")
    if models_dir.is_dir():
        for p in sorted(models_dir.glob("*.model.yaml")):
            try:
                spec = _load_model_file(f"models/{p.name}", project_root=_Path("/tmp/project"))
                params = list((spec.get("params") or {}).keys())
                name = str(spec.get("model") or p.stem.replace(".model", ""))
                items.append({
                    "name": name,
                    "path": f"models/{p.name}",
                    "source": "bundled",
                    "params": params,
                })
            except Exception:
                items.append({
                    "name": p.name.replace(".model.yaml", ""),
                    "path": f"models/{p.name}",
                    "source": "bundled",
                    "params": [],
                })
    builtin_dir = _res.files("engine_core").joinpath("builtin_models")
    for entry in sorted(builtin_dir.iterdir(), key=lambda x: x.name):
        if not entry.name.endswith(".model.yaml"):
            continue
        bname = entry.name[:-len(".model.yaml")]
        params = []
        try:
            with _res.as_file(entry) as real_p:
                spec = _load_model_file(real_p, project_root=None)
                params = list((spec.get("params") or {}).keys())
        except Exception:
            pass
        items.append({
            "name": f"builtin:{bname}",
            "path": f"builtin:{bname}",
            "source": "builtin",
            "params": params,
        })
    return _json.dumps(items)
`;

async function handleInit(id: string, baseUrl: string): Promise<void> {
  const normalizedBase = baseUrl.endsWith("/") ? baseUrl : `${baseUrl}/`;
  const pyodideBase = new URL("pyodide/", normalizedBase).href;

  const pyodideModule = (await import(/* @vite-ignore */ `${pyodideBase}pyodide.mjs`)) as {
    loadPyodide: (opts: { indexURL: string }) => Promise<PyodideInstance>;
  };

  pyodide = await pyodideModule.loadPyodide({ indexURL: pyodideBase });

  const manifestUrl = new URL("py/manifest.json", normalizedBase).href;
  const manifestRes = await fetch(manifestUrl, { cache: "no-store" });
  if (!manifestRes.ok) {
    throw new Error(`Failed to fetch ${manifestUrl} (${manifestRes.status})`);
  }
  const manifest = (await manifestRes.json()) as WheelManifest;

  // Load Pydantic + transitive dependencies from local pyodide/ directory
  await pyodide.loadPackage(["pydantic"]);

  // Load pure-Python + Redolt core wheels from local py/ directory
  for (const wheelRel of manifest.localWheels) {
    const wheelUrl = new URL(wheelRel, normalizedBase).href;
    await pyodide.loadPackage(wheelUrl);
  }

  // Mount bundled models, example scenes, and assets into /tmp/project/
  const fs = pyodide.FS;
  ensureDir(fs, "/tmp/project");

  bundledModelContents.clear();
  dirtyModelPaths.clear();

  const mountTextFiles = async (
    paths: string[],
    stripPrefix: string,
    targetPrefix: string,
    recordModels = false,
  ) => {
    await Promise.all(
      paths.map(async (relPath) => {
        const res = await fetch(new URL(relPath, normalizedBase).href, { cache: "no-store" });
        if (!res.ok) return;
        const suffix = relPath.startsWith(stripPrefix) ? relPath.slice(stripPrefix.length) : relPath;
        const text = await res.text();
        const projectRel = `${targetPrefix}${suffix}`;
        writeEmscriptenFile(fs, `/tmp/project/${projectRel}`, text);
        if (recordModels) {
          bundledModelContents.set(projectRel, text);
        }
      }),
    );
  };

  await mountTextFiles(manifest.mountedModels || [], "preload/models/", "models/", true);
  await mountTextFiles(manifest.mountedExamples || [], "preload/examples/", "");

  await Promise.all(
    (manifest.mountedAssets || []).map(async (relPath) => {
      const res = await fetch(new URL(relPath, normalizedBase).href, { cache: "no-store" });
      if (!res.ok) return;
      const suffix = relPath.startsWith("preload/assets/")
        ? relPath.slice("preload/assets/".length)
        : relPath;
      const buf = new Uint8Array(await res.arrayBuffer());
      writeEmscriptenFile(fs, `/tmp/project/assets/${suffix}`, buf);
    }),
  );

  pyodide.runPython(STUDIO_PYTHON_RUNTIME);
  const modelsJson = String(pyodide.runPython("studio_list_models()"));
  const models = JSON.parse(modelsJson) as ModelInfo[];
  initialized = true;

  const response: WorkerResponse = {
    id,
    type: "READY",
    ok: true,
    pyodideVersion: manifest.pyodideVersion,
    models,
  };
  ctx.postMessage(response);
}

function restoreAndApplyModelOverrides(modelOverrides?: Record<string, string>): void {
  if (!pyodide) return;
  const fs = pyodide.FS;
  for (const prevPath of dirtyModelPaths) {
    const baseline = bundledModelContents.get(prevPath);
    if (baseline !== undefined) {
      writeEmscriptenFile(fs, `/tmp/project/${prevPath}`, baseline);
    } else {
      try {
        fs.unlink?.(`/tmp/project/${prevPath}`);
      } catch {
        // Ignore missing temporary files
      }
    }
  }
  dirtyModelPaths.clear();

  if (!modelOverrides) return;
  for (const [rawPath, content] of Object.entries(modelOverrides)) {
    const pathCheck = validateModelOverridePath(rawPath);
    if (!pathCheck.ok) {
      throw new Error(pathCheck.detail);
    }
    writeEmscriptenFile(fs, `/tmp/project/${pathCheck.normalized}`, content);
    dirtyModelPaths.add(pathCheck.normalized);
  }
}

function handleCheck(
  id: string,
  yaml: string,
  verifyGeometry: boolean,
  fileLabel: string,
  modelOverrides?: Record<string, string>,
): void {
  const limitCheck = validateScenePayloadLimits(yaml, modelOverrides);
  if (!limitCheck.ok) {
    const diag: Diagnostic = {
      code: limitCheck.reason ?? "E_LIMIT_EXCEEDED",
      severity: "error",
      line: 1,
      column: 1,
      path: "<root>",
      message: limitCheck.detail ?? "YAML input limit exceeded.",
    };
    ctx.postMessage({
      id,
      type: "CHECK_RESULT",
      ok: false,
      valid: false,
      reason: "E_LIMIT_EXCEEDED",
      diagnostics: [diag],
    } satisfies WorkerResponse);
    return;
  }

  if (!pyodide || !initialized) {
    ctx.postMessage({
      id,
      type: "CHECK_RESULT",
      ok: false,
      valid: false,
      reason: "E_NOT_READY",
      diagnostics: [],
    } satisfies WorkerResponse);
    return;
  }

  restoreAndApplyModelOverrides(modelOverrides);
  const overridePathsJson = JSON.stringify(
    modelOverrides ? Array.from(dirtyModelPaths.values()) : [],
  );

  const t0 = performance.now();
  pyodide.globals.set("_studio_yaml_in", yaml);
  pyodide.globals.set("_studio_verify_geom", verifyGeometry);
  pyodide.globals.set("_studio_file_label", fileLabel);
  pyodide.globals.set("_studio_override_paths", overridePathsJson);
  const raw = String(
    pyodide.runPython("studio_check(_studio_yaml_in, bool(_studio_verify_geom), str(_studio_file_label), str(_studio_override_paths))"),
  );
  const parsed = JSON.parse(raw) as {
    ok: boolean;
    valid: boolean;
    diagnostics: Diagnostic[];
    spatial_summary?: SpatialSummary;
  };
  ctx.postMessage({
    id,
    type: "CHECK_RESULT",
    ok: parsed.ok,
    valid: parsed.valid,
    diagnostics: parsed.diagnostics,
    spatialSummary: parsed.spatial_summary,
    elapsedMs: Math.round(performance.now() - t0),
  } satisfies WorkerResponse);
}

function handleCompile(
  id: string,
  yaml: string,
  fileLabel: string,
  modelOverrides?: Record<string, string>,
): void {
  const limitCheck = validateScenePayloadLimits(yaml, modelOverrides);
  if (!limitCheck.ok) {
    const diag: Diagnostic = {
      code: limitCheck.reason ?? "E_LIMIT_EXCEEDED",
      severity: "error",
      line: 1,
      column: 1,
      path: "<root>",
      message: limitCheck.detail ?? "YAML input limit exceeded.",
    };
    ctx.postMessage({
      id,
      type: "COMPILE_RESULT",
      ok: false,
      reason: "E_LIMIT_EXCEEDED",
      diagnostics: [diag],
    } satisfies WorkerResponse);
    return;
  }

  if (!pyodide || !initialized) {
    ctx.postMessage({
      id,
      type: "COMPILE_RESULT",
      ok: false,
      reason: "E_NOT_READY",
      diagnostics: [],
    } satisfies WorkerResponse);
    return;
  }

  restoreAndApplyModelOverrides(modelOverrides);
  const overridePathsJson = JSON.stringify(
    modelOverrides ? Array.from(dirtyModelPaths.values()) : [],
  );

  const t0 = performance.now();
  pyodide.globals.set("_studio_yaml_in", yaml);
  pyodide.globals.set("_studio_file_label", fileLabel);
  pyodide.globals.set("_studio_override_paths", overridePathsJson);
  const tupleProxy = pyodide.runPython("studio_compile(_studio_yaml_in, str(_studio_file_label), str(_studio_override_paths))") as PyProxyLike;
  const pair = tupleProxy.toJs({ dict_converter: Object.fromEntries }) as [
    string,
    Record<string, Uint8Array>,
  ];
  tupleProxy.destroy?.();

  const meta = JSON.parse(pair[0]) as {
    ok: boolean;
    irJson?: string;
    diagnostics: Diagnostic[];
    spatial_summary?: SpatialSummary;
  };

  if (!meta.ok || !meta.irJson) {
    ctx.postMessage({
      id,
      type: "COMPILE_RESULT",
      ok: false,
      diagnostics: meta.diagnostics,
      elapsedMs: Math.round(performance.now() - t0),
    } satisfies WorkerResponse);
    return;
  }

  const meshes: Record<string, ArrayBuffer> = {};
  const transferables: Transferable[] = [];
  for (const [recipeHash, bytesView] of Object.entries(pair[1] || {})) {
    const copy = new Uint8Array(bytesView).buffer;
    meshes[recipeHash] = copy;
    transferables.push(copy);
  }

  const ir = JSON.parse(meta.irJson);
  ctx.postMessage(
    {
      id,
      type: "COMPILE_RESULT",
      ok: true,
      ir,
      irJson: meta.irJson,
      meshes,
      diagnostics: meta.diagnostics,
      spatialSummary: meta.spatial_summary,
      elapsedMs: Math.round(performance.now() - t0),
    } satisfies WorkerResponse,
    transferables,
  );
}

function handleListModels(id: string, modelOverrides?: Record<string, string>): void {
  if (!pyodide || !initialized) {
    ctx.postMessage({
      id,
      type: "LIST_MODELS_RESULT",
      ok: false,
      models: [],
      error: "E_NOT_READY",
    } satisfies WorkerResponse);
    return;
  }
  restoreAndApplyModelOverrides(modelOverrides);
  const raw = String(pyodide.runPython("studio_list_models()"));
  const models = (JSON.parse(raw) as ModelInfo[]).map((entry) => {
    if (entry.source === "builtin") return entry;
    return {
      ...entry,
      source: bundledModelContents.has(entry.path) ? ("bundled" as const) : ("custom" as const),
    };
  });
  ctx.postMessage({
    id,
    type: "LIST_MODELS_RESULT",
    ok: true,
    models,
  } satisfies WorkerResponse);
}

ctx.onmessage = async (event: MessageEvent<WorkerRequest>) => {
  const req = event.data;
  try {
    if (req.type === "INIT") {
      await handleInit(req.id, req.baseUrl);
      return;
    }
    if (req.type === "CHECK") {
      handleCheck(
        req.id,
        req.yaml,
        Boolean(req.verifyGeometry),
        req.fileLabel || "scene.yaml",
        req.modelOverrides,
      );
      return;
    }
    if (req.type === "COMPILE") {
      handleCompile(
        req.id,
        req.yaml,
        req.fileLabel || "scene.yaml",
        req.modelOverrides,
      );
      return;
    }
    if (req.type === "LIST_MODELS") {
      handleListModels(req.id, req.modelOverrides);
    }
  } catch (error) {
    if (req.type === "INIT") {
      ctx.postMessage({
        id: req.id,
        type: "READY",
        ok: false,
        error: String(error),
      } satisfies WorkerResponse);
    } else if (req.type === "CHECK") {
      ctx.postMessage({
        id: req.id,
        type: "CHECK_RESULT",
        ok: false,
        valid: false,
        diagnostics: [
          {
            code: "E_INTERNAL",
            severity: "error",
            line: 1,
            column: 1,
            path: "<worker>",
            message: String(error),
          },
        ],
      } satisfies WorkerResponse);
    } else if (req.type === "COMPILE") {
      ctx.postMessage({
        id: req.id,
        type: "COMPILE_RESULT",
        ok: false,
        diagnostics: [
          {
            code: "E_INTERNAL",
            severity: "error",
            line: 1,
            column: 1,
            path: "<worker>",
            message: String(error),
          },
        ],
      } satisfies WorkerResponse);
    } else {
      ctx.postMessage({
        id: req.id,
        type: "LIST_MODELS_RESULT",
        ok: false,
        models: [],
        error: String(error),
      } satisfies WorkerResponse);
    }
  }
};
