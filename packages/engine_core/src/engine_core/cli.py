"""CLI entry point for config checking, compilation, preview, rendering, assets, and IR migration."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from engine_ir.branding import BRAND, env
from engine_ir.migrate import IRMigrationError, migrate_ir_file

from .compile import compile_file
from .errors import SourceLocation, Stage1Diagnostic, Stage1Error
from .executor import find_blender_executable, format_executor_error, run_blender_executor, validate_frames_slice
from .lock import verify_layout_lock, write_layout_lock
from .ui import ProgressDisplay as _ProgressDisplay, Theme, print_kv_block, print_warnings
from .views import build_contact_sheet, parse_views_arg, render_diagnostic_views
from .web_export import export_web_bundle
from .web_watch import WebPreviewWatchSession

def _default_repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "packages" / "engine_blender" / "src" / "engine_blender" / "tools" / "inspect_asset.py").is_file():
            return parent
    return here.parents[4] if len(here.parents) > 4 else here.parents[-1]


REPO_ROOT = _default_repo_root()
INSPECT_ASSET_SCRIPT = REPO_ROOT / "packages" / "engine_blender" / "src" / "engine_blender" / "tools" / "inspect_asset.py"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=BRAND.cli_command,
        description=f"{BRAND.name} - {BRAND.tagline}",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for cmd_name in ("check", "compile", "preview", "render"):
        p = sub.add_parser(cmd_name)
        p.add_argument("config", help="Path to YAML/JSON configuration file")
        p.add_argument("--json", action="store_true", help="Emit diagnostics and results as JSON")
        if cmd_name == "check":
            p.add_argument("--write-lock", default=None, help="Write static layout lock file (e.g. layout.lock.json)")
            p.add_argument("--lock", default=None, help="Verify compiled layout against an existing lock file")
            p.add_argument(
                "--lock-tracks",
                action="store_true",
                help="Include tracks (ids, channels, keys) in layout lock write/check",
            )
            p.add_argument(
                "--verify-geometry",
                action="store_true",
                help="Build and verify manifold topology for all mesh_recipe parts",
            )
        elif cmd_name == "compile":
            p.add_argument("-o", "--out", default=None, help="Output IR JSON path")
        elif cmd_name in ("preview", "render"):
            p.add_argument("--out", default=None, help="Base output directory (default: project root)")
            p.add_argument("--frames", default=None, help="Inclusive IR frame slice A-B")
            p.add_argument("--frame", type=int, default=None, help="Single 0-based IR frame N (shortcut for --frames N-N)")
            p.add_argument("--greybox", action="store_true", help="Render with neutral gray lighting and materials (preview only)")
            p.add_argument(
                "--views",
                nargs="?",
                const="front,back,left,right,top,three_quarter",
                default=None,
                help="Render diagnostic views (default: front,back,left,right,top,three_quarter)",
            )
            p.add_argument(
                "--contact-sheet",
                action="store_true",
                help="Join diagnostic view renders into a labeled contact sheet PNG (preview only)",
            )
            p.add_argument("--resume", action="store_true", help="Skip existing frame PNGs when rendering")
            p.add_argument("--ir", default=None, help="Optional path to save compiled IR JSON")

    p_assets = sub.add_parser("assets", help="Asset inspection and sidecar commands")
    assets_sub = p_assets.add_subparsers(dest="assets_command", required=True)
    p_add = assets_sub.add_parser("add", help="Inspect an asset in Blender and write `<asset>.assetinfo.json`")
    p_add.add_argument("asset_file", help="Path to .glb or .blend asset file")
    p_add.add_argument("--blender-bin", default=None, help="Override Blender executable path")
    p_add.add_argument("--json", action="store_true", help="Emit result as JSON")

    p_init = sub.add_parser("init", help="Scaffold a starter project directory")
    p_init.add_argument("directory", nargs="?", default=".", help="Target directory (default: current directory)")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing starter files")
    p_init.add_argument("--json", action="store_true", help="Emit result as JSON")

    p_strip = sub.add_parser("frame-strip", help="Render evenly spaced preview frames into a labeled strip PNG")
    p_strip.add_argument("config", help="Path to YAML/JSON configuration file")
    p_strip.add_argument("--count", type=int, default=5, help="Number of frames to sample across the video (default: 5)")
    p_strip.add_argument("--out", default=None, help="Output PNG path or directory")
    p_strip.add_argument("--greybox", action="store_true", help="Render strip in neutral greybox mode")
    p_strip.add_argument("--json", action="store_true", help="Emit result as JSON")

    p_mig = sub.add_parser("migrate-ir", help="Upgrade an older scene_ir.json file")
    p_mig.add_argument("ir_file", help="Path to existing scene_ir.json file")
    p_mig.add_argument("-o", "--out", default=None, help="Output path (defaults to overwriting input file)")
    p_mig.add_argument("--to", default="0.2.0", help="Target IR version (default: 0.2.0)")
    p_mig.add_argument("--json", action="store_true", help="Emit diagnostics and results as JSON")

    p_web = sub.add_parser("export-web", help="Export a scene to an interactive Three.js web preview bundle")
    p_web.add_argument("config", help="Path to YAML/JSON configuration file")
    p_web.add_argument("-o", "--out", default=None, help="Output directory (default: <project_root>/web_preview)")
    p_web.add_argument("--watch", action="store_true", help="Serve preview over HTTP and live-reload on file edits")
    p_web.add_argument("--port", type=int, default=8765, help="HTTP port for --watch (default: 8765; 0 = ephemeral)")
    p_web.add_argument(
        "--approx",
        action="store_true",
        help="Allow WebGL preview approximations for unsupported look/post features (emits warnings)",
    )
    p_web.add_argument("--json", action="store_true", help="Emit diagnostics and results as JSON")
    return parser


def _handle_assets_add(args: argparse.Namespace) -> int:
    asset_path = Path(args.asset_file).resolve()
    loc = SourceLocation(file=str(asset_path), line=1, column=1, yaml_path="assets.add")
    if not asset_path.is_file():
        err = Stage1Error([Stage1Diagnostic("E_ASSET_MISSING", f"Asset file not found: '{args.asset_file}'", loc)])
        print(err.to_json() if args.json else str(err), file=sys.stderr)
        return 1

    blender_bin = args.blender_bin or find_blender_executable()
    if not blender_bin:
        err = Stage1Error(
            [
                Stage1Diagnostic(
                    "E_SCHEMA",
                    f"Blender binary not found on PATH; set {BRAND.env_prefix}_BLENDER_BIN or pass --blender-bin",
                    loc,
                )
            ]
        )
        print(err.to_json() if args.json else str(err), file=sys.stderr)
        return 1

    sidecar_path = asset_path.with_suffix(".assetinfo.json")
    progress = _ProgressDisplay("assets add", enabled=not args.json)
    progress.status(f"inspecting {asset_path.name} in Blender...")
    cmd = [blender_bin, "--factory-startup", "-b", "-P", str(INSPECT_ASSET_SCRIPT), "--", str(asset_path)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    elapsed_s = progress.finish()
    if proc.returncode != 0 or not sidecar_path.is_file():
        err_payload = {
            "code": "X_ASSET_IMPORT_FAILED",
            "message": f"inspect_asset.py failed for '{asset_path}': {(proc.stderr or proc.stdout).strip()}",
            "src": loc.to_dict(),
            "hint": None,
        }
        print(json.dumps(err_payload, sort_keys=True) if args.json else err_payload["message"], file=sys.stderr)
        return 3

    if args.json:
        print(json.dumps({"status": "ok", "asset": str(asset_path), "sidecar": str(sidecar_path)}, sort_keys=True))
    else:
        rows = [("sidecar", str(sidecar_path)), ("elapsed", f"{elapsed_s:.2f}s")]
        try:
            info = json.loads(sidecar_path.read_text(encoding="utf-8"))
            bmin, bmax = info["bbox"]["min"], info["bbox"]["max"]
            dims = f"{bmax[0] - bmin[0]:.2f}m x {bmax[1] - bmin[1]:.2f}m x {bmax[2] - bmin[2]:.2f}m"
            rows.insert(1, ("bounds", dims))
            if "triangles" in info:
                rows.insert(2, ("triangles", f"{int(info['triangles']):,}"))
            clips = info.get("clips") or []
            if clips:
                rows.insert(3, ("clips", ", ".join(c["name"] for c in clips)))
        except Exception:
            pass
        print_kv_block(f"Inspected asset {asset_path.name}", rows)
    return 0


STARTER_VIDEO_YAML = """video: {length: 3s, fps: 24, size: 1280x720, quality: low, seed: 1}

actions:
  turntable:
    params: [deg]
    steps:
      - {at: 0%, turn: 0}
      - {at: 100%, turn: $deg, ease: ease_in_out}

objects:
  stage:
    position: center
    parts:
      plinth: {shape: cylinder, size: [1.6, 1.6, 0.2], material: matte_stone, color: "#232730"}
  hero:
    on_top_of: stage
    side: center
    parts:
      body: {shape: box, size: [0.5, 0.5, 0.5], material: brushed_metal, color: "#D97724"}

story:
  - {object: hero, do: "turntable(180)", time: 0.25-2.75s}

scene:
  floor: {color: "#161920"}
  background: "#0E1117"
  light: studio
  color_management: {view_transform: AgX, look: "None", exposure: 0.0}

camera: {view: three_quarter, shot: medium, look_at: stage}
output: video.mp4
"""


def _handle_init(args: argparse.Namespace) -> int:
    target_dir = Path(args.directory).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    video_yaml = target_dir / "video.yaml"
    assets_dir = target_dir / "assets"
    gitignore = target_dir / ".gitignore"

    if video_yaml.exists() and not args.force:
        err = Stage1Error(
            [
                Stage1Diagnostic(
                    "E_SCHEMA",
                    f"'{video_yaml}' already exists (pass --force to overwrite)",
                    SourceLocation(file=str(video_yaml), line=1, column=1, yaml_path="init"),
                )
            ]
        )
        print(err.to_json() if args.json else str(err), file=sys.stderr)
        return 1

    assets_dir.mkdir(parents=True, exist_ok=True)
    video_yaml.write_text(STARTER_VIDEO_YAML, encoding="utf-8", newline="\n")
    if not gitignore.exists() or args.force:
        gitignore.write_text("*.mp4\n*.ir.json\nviews/\n", encoding="utf-8", newline="\n")

    if args.json:
        print(json.dumps({"status": "ok", "directory": str(target_dir), "config": str(video_yaml)}, sort_keys=True))
    else:
        print_kv_block(
            f"Initialized starter project in {target_dir}",
            [
                ("config", str(video_yaml)),
                ("assets", str(assets_dir)),
                ("next", f"{BRAND.cli_command} check video.yaml && {BRAND.cli_command} preview video.yaml"),
            ],
        )
    return 0


def _handle_frame_strip(args: argparse.Namespace) -> int:
    cfg_path = Path(args.config)
    root_override = env("PROJECT_ROOT")
    project_root = Path(root_override).resolve() if root_override else cfg_path.resolve().parent
    count = int(args.count)
    if count < 1:
        err = Stage1Error(
            [
                Stage1Diagnostic(
                    "E_SCHEMA",
                    "--count must be >= 1",
                    SourceLocation(file="<cli>", line=1, column=1, yaml_path="--count"),
                )
            ]
        )
        print(err.to_json() if args.json else str(err), file=sys.stderr)
        return 1

    try:
        compiled = compile_file(cfg_path, project_root=project_root)
    except Stage1Error as exc:
        print(exc.to_json() if args.json else str(exc), file=sys.stderr)
        return 1

    f_start = compiled.ir.output.frame_start
    f_end = compiled.ir.output.frame_end
    if count == 1 or f_end <= f_start:
        sample_frames = [f_start]
    else:
        sample_frames = sorted({f_start + round((f_end - f_start) * i / (count - 1)) for i in range(count)})

    if args.out:
        out_p = Path(args.out).resolve()
        sheet_out = out_p if out_p.suffix.lower() == ".png" else (out_p / f"{cfg_path.stem}_strip.png")
    else:
        sheet_out = project_root / f"{cfg_path.stem}_strip.png"

    progress = _ProgressDisplay("frame-strip", enabled=not args.json)
    with tempfile.TemporaryDirectory(prefix="engine_strip_") as tmp_dir:
        tmp_base = Path(tmp_dir)
        pairs: list[tuple[str, Path]] = []
        total_n = len(sample_frames)
        for idx, fr in enumerate(sample_frames, start=1):
            progress.step(idx - 1, total_n, detail=f"rendering frame {fr}")
            stage_dir = tmp_base / f"f_{fr:06d}"
            rc, err_payload, _, _ = run_blender_executor(
                compiled.ir_json,
                mode="preview",
                out_dir=stage_dir,
                project_root=project_root,
                frames=f"{fr}-{fr}",
                greybox=bool(args.greybox),
            )
            if rc != 0:
                progress.finish()
                assert err_payload is not None
                print(format_executor_error(err_payload, as_json=args.json), file=sys.stderr)
                return 3
            matches = sorted(stage_dir.rglob(f"frame_{fr:06d}.png"))
            if len(matches) != 1:
                progress.finish()
                err_p = {"code": "X_BUILD_FAILED", "message": f"Missing rendered frame {fr}", "src": None, "hint": None}
                print(format_executor_error(err_p, as_json=args.json), file=sys.stderr)
                return 3
            pairs.append((f"frame {fr}", matches[0]))
            progress.step(idx, total_n, detail=f"frame {fr} done")

        build_contact_sheet(pairs, sheet_out)

    elapsed_s = progress.finish()
    if args.json:
        print(json.dumps({"status": "ok", "frames": sample_frames, "strip": str(sheet_out)}, sort_keys=True))
    else:
        print_kv_block(
            f"Rendered frame strip ({len(sample_frames)} frames)",
            [
                ("output", str(sheet_out)),
                ("frames", ", ".join(str(f) for f in sample_frames)),
                ("elapsed", f"{elapsed_s:.1f}s"),
            ],
        )
    return 0


def _handle_export_web(args: argparse.Namespace) -> int:
    t0 = time.monotonic()
    cfg_path = Path(args.config)
    root_override = env("PROJECT_ROOT")
    if cfg_path.is_dir():
        project_root = Path(root_override).resolve() if root_override else cfg_path.resolve()
        if not getattr(args, "watch", False):
            err = Stage1Error(
                [
                    Stage1Diagnostic(
                        "E_SCHEMA",
                        f"'{cfg_path}' is a directory; pass --watch to serve and switch scenes interactively",
                        SourceLocation(file=str(cfg_path), line=1, column=1, yaml_path="<cli>"),
                    )
                ]
            )
            print(err.to_json() if args.json else str(err), file=sys.stderr)
            return 1
        candidates = sorted(
            p
            for p in cfg_path.resolve().glob("*.y*ml")
            if p.is_file() and not p.name.lower().endswith((".model.yaml", ".model.yml"))
        )
        if not candidates:
            candidates = sorted(p for p in cfg_path.resolve().rglob("*.y*ml") if p.is_file())
        if not candidates:
            err = Stage1Error(
                [
                    Stage1Diagnostic(
                        "E_SCHEMA",
                        f"No YAML scene or model files found in '{cfg_path}'",
                        SourceLocation(file=str(cfg_path), line=1, column=1, yaml_path="<cli>"),
                    )
                ]
            )
            print(err.to_json() if args.json else str(err), file=sys.stderr)
            return 1
        cfg_path = candidates[0]
    else:
        project_root = Path(root_override).resolve() if root_override else cfg_path.resolve().parent
    out_dir = Path(args.out).resolve() if args.out else (project_root / "web_preview")

    approx = bool(getattr(args, "approx", False))
    if getattr(args, "watch", False):
        try:
            session = WebPreviewWatchSession(
                cfg_path,
                out_dir,
                project_root=project_root,
                port=int(getattr(args, "port", 8765)),
                approx=approx,
            )
        except Stage1Error as exc:
            if args.json:
                print(exc.to_json(), file=sys.stderr)
            else:
                t_err = Theme(sys.stderr)
                print(f"{t_err.badge_err('EXPORT WEB FAILED')}\n{exc}", file=sys.stderr)
            return 1
        except Exception as exc:  # pragma: no cover
            if args.json:
                print(
                    json.dumps({"code": "E_INTERNAL", "message": str(exc), "src": None, "hint": None}, sort_keys=True),
                    file=sys.stderr,
                )
            else:
                print(f"Internal error: {exc}", file=sys.stderr)
            return 2

        url = session.start_http()
        if not args.json:
            print_warnings(session.initial_warnings)
        if args.json:
            print(
                json.dumps(
                    {
                        "status": "watching",
                        "url": url,
                        "out_dir": str(session.out_dir),
                        "warnings": [w.to_dict() for w in session.initial_warnings],
                    },
                    sort_keys=True,
                ),
                flush=True,
            )
        else:
            print_kv_block(
                "Watching web preview",
                [("url", url), ("out", str(session.out_dir)), ("stop", "Ctrl+C")],
            )
        try:
            session.watch_loop()
        except KeyboardInterrupt:
            pass
        finally:
            session.stop()
        return 0

    try:
        exported = export_web_bundle(
            cfg_path,
            out_dir,
            project_root=project_root,
            target="threejs",
            approx=approx,
        )
    except Stage1Error as exc:
        if args.json:
            print(exc.to_json(), file=sys.stderr)
        else:
            t_err = Theme(sys.stderr)
            print(f"{t_err.badge_err('EXPORT WEB FAILED')}\n{exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # pragma: no cover
        if args.json:
            print(
                json.dumps({"code": "E_INTERNAL", "message": str(exc), "src": None, "hint": None}, sort_keys=True),
                file=sys.stderr,
            )
        else:
            print(f"Internal error: {exc}", file=sys.stderr)
        return 2

    elapsed_s = time.monotonic() - t0
    if not args.json:
        print_warnings(exported.compiled.warnings)
    if args.json:
        print(
            json.dumps(
                {
                    "status": "ok",
                    "out_dir": str(exported.out_dir),
                    "ir": str(exported.ir_path),
                    "meshes": sorted(exported.mesh_files.keys()),
                    "warnings": [w.to_dict() for w in exported.compiled.warnings],
                },
                sort_keys=True,
            )
        )
    else:
        print_kv_block(
            f"Exported web preview -> {exported.out_dir}",
            [
                ("ir", str(exported.ir_path)),
                ("meshes", str(len(exported.mesh_files))),
                ("elapsed", f"{elapsed_s:.2f}s"),
            ],
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    t0 = time.monotonic()

    if args.command == "init":
        return _handle_init(args)

    if args.command == "frame-strip":
        return _handle_frame_strip(args)

    if args.command == "export-web":
        return _handle_export_web(args)

    if args.command == "assets" and args.assets_command == "add":
        return _handle_assets_add(args)

    if args.command == "migrate-ir":
        src_ir = Path(args.ir_file)
        dst_ir = Path(args.out) if args.out else src_ir
        try:
            written, migrated = migrate_ir_file(src_ir, dst_path=dst_ir, target_version=args.to)
        except (OSError, json.JSONDecodeError, IRMigrationError) as exc:
            err = Stage1Error(
                [
                    Stage1Diagnostic(
                        "E_SCHEMA",
                        str(exc),
                        SourceLocation(file=str(src_ir), line=1, column=1, yaml_path="<root>"),
                    )
                ]
            )
            if args.json:
                print(err.to_json(), file=sys.stderr)
            else:
                print(str(err), file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps({"status": "ok", "ir": str(written), "ir_version": migrated["ir_version"]}, sort_keys=True))
        else:
            print_kv_block(
                f"Migrated IR -> {written}",
                [
                    ("ir_version", str(migrated["ir_version"])),
                    ("elapsed", f"{time.monotonic() - t0:.2f}s"),
                ],
            )
        return 0

    cfg_path = Path(args.config)
    root_override = env("PROJECT_ROOT")
    project_root = Path(root_override).resolve() if root_override else cfg_path.resolve().parent

    try:
        if args.command == "check":
            if args.write_lock is not None and args.lock is not None:
                raise Stage1Error(
                    [
                        Stage1Diagnostic(
                            "E_SCHEMA",
                            "Cannot specify both --write-lock and --lock",
                            SourceLocation(file="<cli>", line=1, column=1, yaml_path="--lock"),
                        )
                    ]
                )
            if args.lock_tracks and args.write_lock is None and args.lock is None:
                raise Stage1Error(
                    [
                        Stage1Diagnostic(
                            "E_SCHEMA",
                            "--lock-tracks requires --write-lock or --lock",
                            SourceLocation(file="<cli>", line=1, column=1, yaml_path="--lock-tracks"),
                        )
                    ]
                )

        if args.command == "render":
            if args.greybox:
                raise Stage1Error(
                    [
                        Stage1Diagnostic(
                            "E_SCHEMA",
                            "--greybox is only supported with 'preview', not 'render'",
                            SourceLocation(file="<cli>", line=1, column=1, yaml_path="--greybox"),
                        )
                    ]
                )
            if args.views is not None or args.contact_sheet:
                raise Stage1Error(
                    [
                        Stage1Diagnostic(
                            "E_SCHEMA",
                            "--views and --contact-sheet are only supported with 'preview', not 'render'",
                            SourceLocation(file="<cli>", line=1, column=1, yaml_path="--views"),
                        )
                    ]
                )

        if args.command == "preview" and (args.views is not None or args.contact_sheet):
            views_list = parse_views_arg(args.views)
            out_dir = Path(args.out).resolve() if args.out else project_root
            progress = _ProgressDisplay("views", enabled=not args.json)
            progress.status(f"rendering {len(views_list)} diagnostic view(s)...")
            rc, err_human, payload = render_diagnostic_views(
                cfg_path,
                project_root=project_root,
                out_dir=out_dir,
                views=views_list,
                frame=args.frame,
                frames=args.frames,
                greybox=bool(args.greybox),
                contact_sheet=bool(args.contact_sheet),
            )
            elapsed_s = progress.finish()
            if rc != 0:
                if args.json:
                    print(json.dumps(payload, sort_keys=True), file=sys.stderr)
                else:
                    print(err_human, file=sys.stderr)
                return rc
            if args.json:
                print(json.dumps(payload, sort_keys=True))
            else:
                target_out = payload["contact_sheet"] if "contact_sheet" in payload else str(out_dir / "views")
                print_kv_block(
                    f"Rendered views ({', '.join(views_list)})",
                    [("output", str(target_out)), ("elapsed", f"{elapsed_s:.1f}s")],
                )
            return 0

        result = compile_file(cfg_path, project_root=project_root)

        if args.command == "check":
            if args.verify_geometry:
                from engine_geometry import GeometryError, build_mesh, verify_mesh

                ir_dict = json.loads(result.ir_json)
                diags: list[Stage1Diagnostic] = []
                for node in ir_dict.get("objects", []):
                    geom = node.get("geometry") or {}
                    if geom.get("kind") != "mesh_recipe":
                        continue
                    try:
                        mesh = build_mesh(geom["op"], geom["args"], geom.get("modifiers"))
                        verify_mesh(mesh)
                    except GeometryError as exc:
                        src = node.get("src") or {}
                        loc = SourceLocation(
                            file=str(src.get("file", cfg_path)),
                            line=int(src.get("line", 1)),
                            column=int(src.get("column", 1)),
                            yaml_path=str(src.get("yaml_path", node.get("id", "<node>"))),
                        )
                        msg = f"{exc.message} ({exc.hint})" if exc.hint else exc.message
                        diags.append(Stage1Diagnostic(exc.code, msg, loc))
                if diags:
                    raise Stage1Error(diags)

            if args.write_lock is not None:
                lock_out = Path(args.write_lock)
                lock_payload = write_layout_lock(result.ir, lock_out, lock_tracks=bool(args.lock_tracks))
                if not args.json:
                    print_warnings(result.warnings)
                    print_kv_block(
                        "Check passed & wrote layout lock",
                        [
                            ("config", str(cfg_path)),
                            ("lock", str(lock_out)),
                            ("digest", str(lock_payload["digest"])[:16] + "..."),
                            ("elapsed", f"{time.monotonic() - t0:.2f}s"),
                        ],
                    )
                else:
                    print(
                        json.dumps(
                            {
                                "status": "ok",
                                "lock": str(lock_out),
                                "digest": lock_payload["digest"],
                                "triangles": result.triangle_totals,
                                "cameras": result.camera_info,
                                "warnings": [w.to_dict() for w in result.warnings],
                            },
                            sort_keys=True,
                        )
                    )
                return 0

            if args.lock is not None:
                verify_layout_lock(result.ir, Path(args.lock), lock_tracks=bool(args.lock_tracks))

        frames_arg: str | None = None
        if args.command in ("preview", "render"):
            if args.frame is not None and args.frames is not None:
                raise Stage1Error(
                    [
                        Stage1Diagnostic(
                            "E_SCHEMA",
                            "Cannot specify both --frame and --frames",
                            SourceLocation(file="<cli>", line=1, column=1, yaml_path="--frame"),
                        )
                    ]
                )
            raw_slice = f"{args.frame}-{args.frame}" if args.frame is not None else args.frames
            if raw_slice is not None:
                frames_arg = validate_frames_slice(
                    raw_slice,
                    result.ir.output.frame_start,
                    result.ir.output.frame_end,
                )
    except Stage1Error as exc:
        if args.json:
            print(exc.to_json(), file=sys.stderr)
        else:
            t_err = Theme(sys.stderr)
            print(f"{t_err.badge_err('CHECK FAILED')}\n{exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # pragma: no cover
        if args.json:
            print(
                json.dumps({"code": "E_INTERNAL", "message": str(exc), "src": None, "hint": None}, sort_keys=True),
                file=sys.stderr,
            )
        else:
            print(f"Internal error: {exc}", file=sys.stderr)
        return 2

    if not args.json:
        print_warnings(result.warnings)

    if args.command == "check":
        if args.json:
            print(
                json.dumps(
                    {
                        "status": "ok",
                        "triangles": result.triangle_totals,
                        "cameras": result.camera_info,
                        "warnings": [w.to_dict() for w in result.warnings],
                    },
                    sort_keys=True,
                )
            )
        else:
            ir = result.ir
            total_frames = (ir.output.frame_end - ir.output.frame_start) + 1
            rows = [
                ("config", str(cfg_path)),
                ("ir_version", ir.ir_version),
                ("scene", f"{len(ir.objects)} nodes, {len(ir.tracks)} tracks, {total_frames} frames @ {ir.video.fps}fps"),
                ("features", ", ".join(ir.features) if ir.features else "core"),
            ]
            if result.triangle_totals.get("scene_triangles", 0) > 0:
                rows.append(("triangles", f"{int(result.triangle_totals['scene_triangles']):,}"))
            rows.append(("elapsed", f"{time.monotonic() - t0:.2f}s"))
            print_kv_block("Check passed", rows)
        return 0

    if args.command == "compile":
        out_path = Path(args.out) if args.out else cfg_path.with_suffix(".ir.json")
        out_path.write_text(result.ir_json, encoding="utf-8", newline="\n")
        if args.json:
            print(
                json.dumps(
                    {
                        "status": "ok",
                        "ir": str(out_path),
                        "warnings": [w.to_dict() for w in result.warnings],
                    },
                    sort_keys=True,
                )
            )
        else:
            ir = result.ir
            print_kv_block(
                f"Compiled -> {out_path}",
                [
                    ("ir_version", ir.ir_version),
                    ("scene", f"{len(ir.objects)} nodes, {len(ir.tracks)} tracks"),
                    ("features", ", ".join(ir.features) if ir.features else "core"),
                    ("elapsed", f"{time.monotonic() - t0:.2f}s"),
                ],
            )
        return 0

    mode = "preview" if args.command == "preview" else "final"
    out_dir = Path(args.out).resolve() if args.out else project_root
    ir_save = Path(args.ir).resolve() if args.ir else None

    progress = _ProgressDisplay(f"{mode}", enabled=not args.json)
    rc, err_payload, _stdout, _stderr = run_blender_executor(
        result.ir_json,
        mode=mode,
        out_dir=out_dir,
        project_root=project_root,
        frames=frames_arg,
        greybox=bool(args.greybox),
        resume=bool(args.resume),
        ir_save_path=ir_save,
        on_progress=progress.on_event if not args.json else None,
    )
    elapsed_s = progress.finish()
    if rc != 0:
        assert err_payload is not None
        print(format_executor_error(err_payload, as_json=args.json), file=sys.stderr)
        return 3

    target_rel = result.ir.output.path
    if frames_arg is not None and result.ir.output.format == "mp4":
        rendered_target = out_dir / Path(target_rel).with_suffix("")
    else:
        rendered_target = out_dir / target_rel

    if args.json:
        print(
            json.dumps(
                {
                    "status": "ok",
                    "mode": mode,
                    "output": str(rendered_target),
                    "elapsed_s": round(elapsed_s, 3),
                    "warnings": [w.to_dict() for w in result.warnings],
                },
                sort_keys=True,
            )
        )
    else:
        prof = result.ir.output.preview if mode == "preview" else result.ir.output.final
        print_kv_block(
            f"Rendered ({mode}) -> {rendered_target}",
            [
                ("resolution", f"{prof.width}x{prof.height} ({prof.samples} samples)"),
                ("elapsed", f"{elapsed_s:.1f}s"),
            ],
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
