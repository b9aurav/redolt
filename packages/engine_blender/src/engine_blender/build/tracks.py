"""Keyframe track insertion and easing assignment across Blender 5.x."""

from __future__ import annotations

from typing import Any
from .errors import EngineBlenderError
from .primitives import ir_frame_to_blender

CHANNEL_DATA_PATHS: dict[str, tuple[str, int]] = {
    "location.x": ("location", 0),
    "location.y": ("location", 1),
    "location.z": ("location", 2),
    "rotation_euler.x": ("rotation_euler", 0),
    "rotation_euler.y": ("rotation_euler", 1),
    "rotation_euler.z": ("rotation_euler", 2),
    "scale.x": ("scale", 0),
    "scale.y": ("scale", 1),
    "scale.z": ("scale", 2),
}

COLOR_CHANNEL_INDEX: dict[str, int] = {
    "material.color.r": 0,
    "material.color.g": 1,
    "material.color.b": 2,
}

EASING_TO_BLENDER: dict[str, tuple[str, str]] = {
    "linear": ("LINEAR", "AUTO"),
    "step": ("CONSTANT", "AUTO"),
    "ease_in": ("QUAD", "EASE_IN"),
    "ease_out": ("QUAD", "EASE_OUT"),
    "ease_in_out": ("QUAD", "EASE_IN_OUT"),
}


def get_action_fcurves(anim_data: Any):
    """Returns the F-curve collection using Blender 4.x `fcurves` or 5.x `channelbag`."""
    if anim_data is None or anim_data.action is None:
        return None
    action = anim_data.action
    if hasattr(action, "fcurves"):
        return action.fcurves
    slot = getattr(anim_data, "action_slot", None)
    for layer in getattr(action, "layers", ()):
        for strip in getattr(layer, "strips", ()):
            if hasattr(strip, "channelbag"):
                cb = strip.channelbag(slot)
                if cb is not None:
                    return cb.fcurves
    return None


def find_fcurve(anim_data: Any, data_path: str, index: int):
    """Finds the F-curve matching `(data_path, index)` on an object's animation data."""
    fcurves = get_action_fcurves(anim_data)
    if fcurves is None:
        return None
    for fc in fcurves:
        if fc.data_path == data_path and fc.array_index == index:
            return fc
    return None


def _find_color_fcurve(anim_data: Any, bsdf_name: str, index: int):
    fcurves = get_action_fcurves(anim_data)
    if fcurves is None:
        return None
    for fc in fcurves:
        if fc.array_index == index and "default_value" in fc.data_path and bsdf_name in fc.data_path:
            return fc
    return None


def _apply_keyframe_easings(fcurve: Any, keys: list[dict[str, Any]], trk: dict[str, Any]) -> None:
    src = trk.get("src")
    if fcurve is None or len(fcurve.keyframe_points) != len(keys):
        actual = 0 if fcurve is None else len(fcurve.keyframe_points)
        raise EngineBlenderError(
            "X_KEYFRAME_MISMATCH",
            f"Track '{trk.get('id')}' expected {len(keys)} keyframes, got {actual}",
            src=src,
        )

    for kp, key in zip(fcurve.keyframe_points, keys):
        ir_easing = key.get("easing", "linear")
        if ir_easing not in EASING_TO_BLENDER:
            raise EngineBlenderError(
                "X_BUILD_FAILED",
                f"Unsupported easing '{ir_easing}' on track '{trk.get('id')}'",
                src=src,
            )
        interp, ease_mode = EASING_TO_BLENDER[ir_easing]
        kp.interpolation = interp
        kp.easing = ease_mode


def apply_color_track(obj: Any, trk: dict[str, Any]) -> None:
    """Inserts keyframes for a `material.color.r|g|b` track on `Principled BSDF` Base Color."""
    src = trk.get("src")
    channel = (trk.get("target") or {}).get("channel")
    keys = trk.get("keys") or []
    rgb_idx = COLOR_CHANNEL_INDEX[channel]

    if obj.data is None or not hasattr(obj.data, "materials") or len(obj.data.materials) == 0:
        raise EngineBlenderError(
            "X_BUILD_FAILED",
            f"Object '{obj.name}' has no material for channel '{channel}'",
            src=src,
        )
    mat = obj.data.materials[0]
    nt = getattr(mat, "node_tree", None)
    if nt is None:
        raise EngineBlenderError("X_BUILD_FAILED", f"Material '{mat.name}' has no node_tree", src=src)

    bsdf = nt.nodes.get("Principled BSDF")
    if bsdf is None:
        for node in nt.nodes:
            if node.type == "BSDF_PRINCIPLED":
                bsdf = node
                break
    if bsdf is None:
        raise EngineBlenderError("X_BUILD_FAILED", f"Material '{mat.name}' missing Principled BSDF", src=src)

    inp = bsdf.inputs["Base Color"]
    for key in keys:
        b_frame = ir_frame_to_blender(int(key["frame"]))
        cur = list(inp.default_value)
        cur[rgb_idx] = float(key["value"])
        inp.default_value = tuple(cur)
        inp.keyframe_insert("default_value", index=rgb_idx, frame=b_frame)

    fcurve = _find_color_fcurve(nt.animation_data, bsdf.name, rgb_idx)
    _apply_keyframe_easings(fcurve, keys, trk)


def apply_camera_lens_track(obj: Any, trk: dict[str, Any]) -> None:
    """Inserts keyframes for `camera.lens_mm` on `obj.data.lens`."""
    src = trk.get("src")
    keys = trk.get("keys") or []
    if obj.type != "CAMERA" or obj.data is None or not hasattr(obj.data, "lens"):
        raise EngineBlenderError(
            "X_BUILD_FAILED",
            f"Object '{obj.name}' is not a camera for channel 'camera.lens_mm'",
            src=src,
        )

    cam_data = obj.data
    for key in keys:
        b_frame = ir_frame_to_blender(int(key["frame"]))
        cam_data.lens = float(key["value"])
        cam_data.keyframe_insert("lens", frame=b_frame)

    fcurve = find_fcurve(cam_data.animation_data, "lens", 0)
    _apply_keyframe_easings(fcurve, keys, trk)


def _find_bend_targets(obj: Any, ir_object_set: set[Any] | None = None) -> list[tuple[Any, Any]]:
    """Returns `(mesh_obj, engine_bend_mod)` pairs for `obj` or its asset mesh children."""
    if obj.type == "MESH":
        mod = obj.modifiers.get("engine_bend") if hasattr(obj, "modifiers") else None
        return [(obj, mod)] if mod is not None else []
    targets: list[tuple[Any, Any]] = []
    excluded = ir_object_set or set()
    stack = list(obj.children)
    while stack:
        cur = stack.pop(0)
        if cur in excluded:
            continue
        if cur.type == "MESH":
            mod = cur.modifiers.get("engine_bend") if hasattr(cur, "modifiers") else None
            if mod is not None:
                targets.append((cur, mod))
        stack.extend(cur.children)
    return targets


def apply_bend_track(obj: Any, trk: dict[str, Any], ir_object_set: set[Any] | None = None) -> None:
    """Inserts keyframes for `deform.bend.angle` on `engine_bend` modifiers."""
    src = trk.get("src")
    keys = trk.get("keys") or []
    targets = _find_bend_targets(obj, ir_object_set=ir_object_set)
    if not targets:
        raise EngineBlenderError(
            "X_BUILD_FAILED",
            f"Object '{obj.name}' missing 'engine_bend' modifier for deform.bend.angle",
            src=src,
        )

    for mesh_obj, mod in targets:
        for key in keys:
            b_frame = ir_frame_to_blender(int(key["frame"]))
            mod.angle = float(key["value"])
            mod.keyframe_insert("angle", frame=b_frame)

        data_path = f'modifiers["{mod.name}"].angle'
        fcurve = find_fcurve(mesh_obj.animation_data, data_path, 0)
        _apply_keyframe_easings(fcurve, keys, trk)


def _find_shape_key_targets(obj: Any, sk_name: str, ir_object_set: set[Any] | None = None) -> list[tuple[Any, Any]]:
    """Returns `(shape_keys_datablock, key_block)` pairs matching `sk_name` on `obj` or asset descendants."""
    targets: list[tuple[Any, Any]] = []
    if obj.type == "MESH" and obj.data is not None:
        sk_data = getattr(obj.data, "shape_keys", None)
        if sk_data is not None and sk_name in sk_data.key_blocks:
            targets.append((sk_data, sk_data.key_blocks[sk_name]))
        return targets

    excluded = ir_object_set or set()
    stack = list(obj.children)
    while stack:
        cur = stack.pop(0)
        if cur in excluded:
            continue
        if cur.type == "MESH" and cur.data is not None:
            sk_data = getattr(cur.data, "shape_keys", None)
            if sk_data is not None and sk_name in sk_data.key_blocks:
                targets.append((sk_data, sk_data.key_blocks[sk_name]))
        stack.extend(cur.children)
    return targets


def apply_shape_key_track(obj: Any, trk: dict[str, Any], ir_object_set: set[Any] | None = None) -> None:
    """Inserts keyframes for `shape_key.<name>` on matching asset mesh key blocks."""
    src = trk.get("src")
    channel = str((trk.get("target") or {}).get("channel") or "")
    sk_name = channel[len("shape_key.") :]
    keys = trk.get("keys") or []

    targets = _find_shape_key_targets(obj, sk_name, ir_object_set=ir_object_set)
    if not targets:
        raise EngineBlenderError(
            "X_SHAPE_KEY_NOT_FOUND",
            f"Shape key '{sk_name}' not found on asset '{obj.name}'",
            src=src,
        )

    for sk_data, kb in targets:
        for key in keys:
            b_frame = ir_frame_to_blender(int(key["frame"]))
            kb.value = float(key["value"])
            kb.keyframe_insert("value", frame=b_frame)

        data_path = f'key_blocks["{kb.name}"].value'
        fcurve = find_fcurve(sk_data.animation_data, data_path, 0)
        _apply_keyframe_easings(fcurve, keys, trk)


def apply_track(obj: Any, trk: dict[str, Any], ir_object_set: set[Any] | None = None) -> None:
    """Inserts keyframes for one IR track, configures easing, and verifies key count."""
    src = trk.get("src")
    target = trk.get("target") or {}
    channel = target.get("channel")
    keys = trk.get("keys") or []

    if channel in COLOR_CHANNEL_INDEX:
        apply_color_track(obj, trk)
        return

    if channel == "camera.lens_mm":
        apply_camera_lens_track(obj, trk)
        return

    if channel == "deform.bend.angle":
        apply_bend_track(obj, trk, ir_object_set=ir_object_set)
        return

    if isinstance(channel, str) and channel.startswith("shape_key."):
        apply_shape_key_track(obj, trk, ir_object_set=ir_object_set)
        return

    if channel not in CHANNEL_DATA_PATHS:
        raise EngineBlenderError(
            "X_UNKNOWN_CHANNEL",
            f"Channel '{channel}' is not supported by this executor stage",
            src=src,
        )

    data_path, array_index = CHANNEL_DATA_PATHS[channel]
    prop_vec = getattr(obj, data_path)

    for key in keys:
        b_frame = ir_frame_to_blender(int(key["frame"]))
        prop_vec[array_index] = float(key["value"])
        obj.keyframe_insert(data_path=data_path, index=array_index, frame=b_frame)

    fcurve = find_fcurve(obj.animation_data, data_path, array_index)
    _apply_keyframe_easings(fcurve, keys, trk)
