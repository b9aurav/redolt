import type { SceneIR } from "@engine-three/types";
import type {
  NodeGeometryTelemetry,
} from "../worker/geometry-client";
import type {
  SpatialCameraSummary,
  SpatialObjectSummary,
  SpatialSummary,
} from "../worker/protocol";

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
  objects: Array<
    | SpatialObjectSummary
    | {
        id: string;
        kind: string;
        parent: string | null;
        location: [number, number, number];
      }
  >;
  cameras: Array<string | SpatialCameraSummary>;
  lights: Array<{ type: string; preset?: string; energy: number }>;
  bounds_m: {
    min: [number, number, number];
    max: [number, number, number];
    size: [number, number, number];
  } | null;
  geometry_telemetry?: Record<string, NodeGeometryTelemetry>;
}

/** Merge cached Pyodide spatial telemetry into compact scene metadata. */
export function mergeSpatialMetadata(
  meta: SceneMetadataSnapshot,
  spatialSummary: SpatialSummary | null | undefined,
): SceneMetadataSnapshot {
  if (!spatialSummary) {
    return meta;
  }
  return {
    ...meta,
    object_count: spatialSummary.objects.length,
    objects: spatialSummary.objects,
    cameras: spatialSummary.cameras.length > 0 ? spatialSummary.cameras : meta.cameras,
  };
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
    spatialSummary?: SpatialSummary | null;
    geometryTelemetry?: Record<string, NodeGeometryTelemetry>;
  } = {},
): SceneMetadataSnapshot {
  const irCameras = ir.objects
    .filter((o) => o.geometry.kind === "camera")
    .map((o) => o.id);
  const cameras: Array<string | SpatialCameraSummary> =
    options.cameras ??
    (irCameras.length > 0
      ? irCameras.map((id) => ({
          id,
          target: "scene",
          in_frame: "full" as const,
          viewport_height_pct: 0,
          clipped_edges: [],
        }))
      : [
          {
            id: "camera",
            target: "scene",
            in_frame: "full" as const,
            viewport_height_pct: 0,
            clipped_edges: [],
          },
        ]);
  const firstCutCam = ir.cuts && ir.cuts.length > 0 ? ir.cuts[0].camera : undefined;
  const activeCamera =
    options.activeCamera ?? firstCutCam ?? irCameras[0] ?? "camera";

  const base: SceneMetadataSnapshot = {
    scene_name: sceneName,
    video: ir.video,
    active_camera: activeCamera,
    camera_mode: options.cameraMode ?? "shot",
    active_view_preset: options.activeViewPreset ?? "reset",
    object_count: ir.objects.length,
    objects: ir.objects
      .filter((o) => !o.id.includes(".") && o.geometry.kind !== "camera" && !o.id.endsWith(".target"))
      .map((o) => ({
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
    ...(options.geometryTelemetry && Object.keys(options.geometryTelemetry).length > 0
      ? { geometry_telemetry: options.geometryTelemetry }
      : {}),
  };

  return mergeSpatialMetadata(base, options.spatialSummary);
}
