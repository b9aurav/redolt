"""Keyframe track insertion and easing assignment across Blender 4.x and 5.x."""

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


def apply_track(obj: Any, trk: dict[str, Any]) -> None:
    """Inserts keyframes for one IR track, configures easing, and verifies key count."""
    src = trk.get("src")
    target = trk.get("target") or {}
    channel = target.get("channel")
    keys = trk.get("keys") or []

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
