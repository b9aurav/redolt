import type { SceneIR } from "@engine-three/types";

export type CameraViewPreset =
  | "front"
  | "back"
  | "left"
  | "right"
  | "top"
  | "three_quarter"
  | "close"
  | "medium"
  | "wide"
  | "reset";

export interface SceneMetadataSnapshot {
  scene_name: string;
  video: SceneIR["video"];
  active_camera: string;
  camera_mode: "shot" | "orbit";
  active_view_preset: CameraViewPreset;
  object_count: number;
  objects: Array<{
    id: string;
    kind: string;
    parent: string | null;
    location: [number, number, number];
  }>;
  cameras: string[];
  lights: Array<{ type: string; preset?: string; energy: number }>;
  bounds_m: {
    min: [number, number, number];
    max: [number, number, number];
    size: [number, number, number];
  } | null;
}

/** Build a DOM-free scene metadata snapshot from a SceneIR object. */
export function buildSceneMetadataSnapshot(
  sceneName: string,
  ir: SceneIR,
  options: {
    activeCamera?: string;
    cameraMode?: "shot" | "orbit";
    activeViewPreset?: CameraViewPreset;
    cameras?: string[];
    boundsM?: SceneMetadataSnapshot["bounds_m"];
  } = {},
): SceneMetadataSnapshot {
  const irCameras = ir.objects
    .filter((o) => o.geometry.kind === "camera")
    .map((o) => o.id);
  const cameras = options.cameras ?? irCameras;
  const firstCutCam = ir.cuts && ir.cuts.length > 0 ? ir.cuts[0].camera : undefined;
  const activeCamera =
    options.activeCamera ?? firstCutCam ?? cameras[0] ?? "camera";

  return {
    scene_name: sceneName,
    video: ir.video,
    active_camera: activeCamera,
    camera_mode: options.cameraMode ?? "shot",
    active_view_preset: options.activeViewPreset ?? "reset",
    object_count: ir.objects.length,
    objects: ir.objects.map((o) => ({
      id: o.id,
      kind: o.geometry.kind,
      parent: o.parent,
      location: o.transform.location,
    })),
    cameras,
    lights: ir.lights.map((l) => ({
      type: l.type,
      preset: l.preset,
      energy: l.energy,
    })),
    bounds_m: options.boundsM ?? null,
  };
}
