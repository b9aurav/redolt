"""Stage 1 timeline compilation: seconds-to-frames, easing shift, boundary merge, conflicts, and cuts."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from engine_ir.models import round_ir_float

from .data import get_constants, round_half_up
from .errors import SourceLocation, Stage1Diagnostic, Stage1Error
from .expand import ExpandedCut, ExpandedSpan
from .layout import LayoutResult

_AXIS_INDEX = {"x": 0, "y": 1, "z": 2}


@dataclass(frozen=True)
class CompiledKey:
    frame: int
    value: float
    easing: str


@dataclass(frozen=True)
class CompiledTrack:
    id: str
    src: SourceLocation
    target_object: str
    channel: str
    keys: list[CompiledKey]


@dataclass(frozen=True)
class CompiledCut:
    frame: int
    camera: str


def _rest_offset_for_span(span: ExpandedSpan, layout: LayoutResult) -> float:
    if not span.is_rest_location_relative:
        return 0.0
    axis_name = span.channel.split(".", 1)[1]
    loc = layout.node_locations[span.target_object]
    return float(loc[_AXIS_INDEX[axis_name]])


def _compile_span_keys(span: ExpandedSpan, fps: int, rest_offset: float) -> list[dict[str, Any]]:
    """Builds frame-mapped keys for one `ExpandedSpan`, shifting easing & merging repeat boundaries."""
    start_f = round_half_up(span.start_s * fps)
    end_f = round_half_up(span.end_s * fps)
    duration_f = Fraction(end_f - start_f)
    repeat = span.repeat

    raw_keys: list[dict[str, Any]] = []
    for k, rep_pts in enumerate(span.repeats):
        rep_len_frames = round_half_up((k + 1) * duration_f / repeat) - round_half_up(k * duration_f / repeat)
        rep_keys: list[dict[str, Any]] = []
        for pt in rep_pts:
            frame = start_f + round_half_up((k + pt.fraction) * duration_f / repeat)
            if rep_keys and frame <= rep_keys[-1]["frame"]:
                raise Stage1Error(
                    [
                        Stage1Diagnostic(
                            "E_TIME_RANGE",
                            f"Sub-frame steps on '{span.target_object}.{span.channel}' collide at frame {frame}",
                            span.src,
                            hint=(
                                f"Target '{span.target_object}.{span.channel}' has repeat length "
                                f"{rep_len_frames} frame(s) for {len(rep_pts)} steps"
                            ),
                        )
                    ]
                )
            rep_keys.append(
                {
                    "frame": frame,
                    "value": round_ir_float(rest_offset + pt.value),
                    "arriving_ease": pt.arriving_ease,
                    "outgoing_ease": "linear",
                }
            )
        for i in range(1, len(rep_keys)):
            rep_keys[i - 1]["outgoing_ease"] = rep_keys[i]["arriving_ease"]

        if raw_keys and rep_keys and raw_keys[-1]["frame"] == rep_keys[0]["frame"]:
            if raw_keys[-1]["value"] == rep_keys[0]["value"]:
                raw_keys[-1]["outgoing_ease"] = rep_keys[0]["outgoing_ease"]
                raw_keys.extend(rep_keys[1:])
            else:
                raise Stage1Error(
                    [
                        Stage1Diagnostic(
                            "E_CONFLICT",
                            f"Repeat boundary at frame {rep_keys[0]['frame']} on '{span.target_object}.{span.channel}' has unequal values",
                            span.src,
                        )
                    ]
                )
        else:
            raw_keys.extend(rep_keys)

    return raw_keys


def build_cuts(
    expanded_cuts: list[ExpandedCut],
    default_camera: str,
    fps: int,
    uses_camera_nodes: bool,
) -> list[CompiledCut] | None:
    """Converts camera cut events to strictly increasing IR frames starting at frame 0."""
    if not uses_camera_nodes and not expanded_cuts:
        return None

    diags: list[Stage1Diagnostic] = []
    mapped: list[tuple[int, ExpandedCut]] = []
    for ec in expanded_cuts:
        frame = round_half_up(ec.at_s * fps)
        mapped.append((frame, ec))

    mapped.sort(key=lambda pair: (pair[0], pair[1].story_index))

    cuts_out: list[CompiledCut] = []
    if not mapped or mapped[0][0] > 0:
        cuts_out.append(CompiledCut(frame=0, camera=default_camera))

    for frame, ec in mapped:
        if cuts_out and cuts_out[-1].frame == frame:
            if frame == 0 and len(cuts_out) == 1 and not (mapped and mapped[0][0] == 0 and cuts_out[0].camera != default_camera):
                # Explicit cut at 0s sets the initial camera at frame 0
                if len(mapped) > 1 and mapped[0][0] == 0 and mapped[1][0] == 0:
                    diags.append(
                        Stage1Diagnostic(
                            "E_CONFLICT",
                            f"Conflicting camera cuts at frame {frame}",
                            ec.src,
                        )
                    )
                    continue
                cuts_out[0] = CompiledCut(frame=0, camera=ec.camera)
            else:
                diags.append(
                    Stage1Diagnostic(
                        "E_CONFLICT",
                        f"Conflicting camera cuts at frame {frame}",
                        ec.src,
                    )
                )
            continue
        cuts_out.append(CompiledCut(frame=frame, camera=ec.camera))

    if diags:
        raise Stage1Error(diags)

    return cuts_out


def build_timeline(
    spans: list[ExpandedSpan],
    layout: LayoutResult,
    fps: int,
) -> list[CompiledTrack]:
    """Converts expanded spans into validated, conflict-free IR tracks."""
    max_keys = int(get_constants()["limits"]["max_keys_per_track"])
    diags: list[Stage1Diagnostic] = []

    grouped: dict[tuple[str, str], list[tuple[ExpandedSpan, list[dict[str, Any]]]]] = {}
    for span in spans:
        rest_offset = _rest_offset_for_span(span, layout)
        keys = _compile_span_keys(span, fps, rest_offset)
        grouped.setdefault((span.target_object, span.channel), []).append((span, keys))

    merged_tracks: list[tuple[int, CompiledTrack]] = []
    for (obj_id, channel), items in grouped.items():
        items.sort(key=lambda pair: (pair[1][0]["frame"], pair[1][-1]["frame"], pair[0].story_index))
        cur_span, first_keys = items[0]
        cur_keys = list(first_keys)
        cur_first_story = cur_span.story_index

        for next_span, next_keys in items[1:]:
            prev_end = cur_keys[-1]["frame"]
            next_start = next_keys[0]["frame"]
            if next_start < prev_end:
                diags.append(
                    Stage1Diagnostic(
                        "E_CONFLICT",
                        f"Overlapping tracks on '{obj_id}.{channel}' at frames [{next_start}, {prev_end}]",
                        next_span.src,
                    )
                )
                continue
            if next_start == prev_end:
                if cur_keys[-1]["value"] != next_keys[0]["value"]:
                    diags.append(
                        Stage1Diagnostic(
                            "E_CONFLICT",
                            f"Touching tracks on '{obj_id}.{channel}' at frame {next_start} have unequal values ({cur_keys[-1]['value']} vs {next_keys[0]['value']})",
                            next_span.src,
                        )
                    )
                    continue
                cur_keys[-1]["outgoing_ease"] = next_keys[0]["outgoing_ease"]
                cur_keys.extend(next_keys[1:])
            else:
                cur_keys[-1]["outgoing_ease"] = "step"
                cur_keys.extend(next_keys)

        if len(cur_keys) > max_keys:
            diags.append(
                Stage1Diagnostic(
                    "E_LIMIT",
                    f"Track on '{obj_id}.{channel}' has {len(cur_keys)} keys (limit {max_keys})",
                    cur_span.src,
                )
            )
        cur_keys[-1]["outgoing_ease"] = "linear"
        merged_tracks.append(
            (
                cur_first_story,
                CompiledTrack(
                    id="",
                    src=cur_span.src,
                    target_object=obj_id,
                    channel=channel,
                    keys=[
                        CompiledKey(frame=k["frame"], value=k["value"], easing=k["outgoing_ease"])
                        for k in cur_keys
                    ],
                ),
            )
        )

    if diags:
        raise Stage1Error(diags)

    merged_tracks.sort(key=lambda item: (item[0], item[1].target_object, item[1].channel))
    return [
        CompiledTrack(
            id=f"t{idx}",
            src=trk.src,
            target_object=trk.target_object,
            channel=trk.channel,
            keys=trk.keys,
        )
        for idx, (_, trk) in enumerate(merged_tracks, start=1)
    ]
