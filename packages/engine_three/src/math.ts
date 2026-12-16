import type { EasingName, KeyframeIR, RotationOrder } from "./types.js";

const REVERSE_ROTATION_ORDER: Record<RotationOrder, RotationOrder> = {
  XYZ: "ZYX",
  XZY: "YZX",
  YXZ: "ZXY",
  YZX: "XZY",
  ZXY: "YXZ",
  ZYX: "XYZ",
};

/**
 * Converts a canonical extrinsic `RotationOrder` (`ABC` = Rc * Rb * Ra)
 * to Three.js intrinsic `Euler.order` (`CBA` = Rc * Rb * Ra).
 */
export function reverseRotationOrder(order: RotationOrder | undefined): RotationOrder {
  return REVERSE_ROTATION_ORDER[order ?? "XYZ"];
}

/**
 * Evaluates canonical IR easing matching `engine_blender`'s
 * `LINEAR` / `CONSTANT` / `QUAD` (`EASE_IN`, `EASE_OUT`, `EASE_IN_OUT`) modes.
 */
export function evaluateEasing(easing: EasingName, rawT: number): number {
  const t = rawT <= 0 ? 0 : rawT >= 1 ? 1 : rawT;
  switch (easing) {
    case "linear":
      return t;
    case "step":
      return t >= 1 ? 1 : 0;
    case "ease_in":
      return t * t;
    case "ease_out":
      return t * (2 - t);
    case "ease_in_out":
      return t < 0.5 ? 2 * t * t : 1 - 2 * (1 - t) * (1 - t);
  }
}

/**
 * Evaluates a compiled IR keyframe track at integer or fractional frame `frame`.
 * Holds constant outside `[keys[0].frame, keys[last].frame]`.
 */
export function evaluateTrack(keys: KeyframeIR[], frame: number): number | null {
  if (keys.length === 0) {
    return null;
  }
  if (frame <= keys[0].frame) {
    return keys[0].value;
  }
  const last = keys[keys.length - 1];
  if (frame >= last.frame) {
    return last.value;
  }
  for (let i = 0; i < keys.length - 1; i++) {
    const k0 = keys[i];
    const k1 = keys[i + 1];
    if (frame >= k0.frame && frame <= k1.frame) {
      const span = k1.frame - k0.frame;
      if (span <= 0) {
        return k1.value;
      }
      const t = (frame - k0.frame) / span;
      const p = evaluateEasing(k0.easing, t);
      return k0.value + (k1.value - k0.value) * p;
    }
  }
  return last.value;
}

/**
 * Converts Blender horizontal sensor fit (`lens_mm`, `sensor_width_mm`)
 * to Three.js `PerspectiveCamera` vertical FoV in degrees.
 */
export function horizontalToVerticalFovDeg(
  lensMm: number,
  sensorWidthMm: number,
  aspect: number,
): number {
  const halfTanH = sensorWidthMm / (2 * lensMm);
  const vFovRad = 2 * Math.atan(halfTanH / aspect);
  return (vFovRad * 180) / Math.PI;
}

/**
 * Returns Three.js world-space `camera.up` for canonical cameras under `worldRoot` (`Rx(-pi/2)`):
 * - `track_to` / non-top cameras: canonical `+Z` -> world `(0, 1, 0)`
 * - static `top` camera: canonical `+Y` -> world `(0, 0, -1)`
 */
export function computeCameraUpWorld(isTopView: boolean): [number, number, number] {
  return isTopView ? [0, 0, -1] : [0, 1, 0];
}
