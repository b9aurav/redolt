export type RotationOrder = "XYZ" | "XZY" | "YXZ" | "YZX" | "ZXY" | "ZYX";
export type EasingName = "linear" | "ease_in" | "ease_out" | "ease_in_out" | "step";
export type PrimitiveShape = "box" | "sphere" | "cylinder" | "cone";
export type DecalFacing = "+z" | "-z" | "+x" | "-x" | "+y" | "-y";

export interface TransformIR {
  location: [number, number, number];
  rotation_euler: [number, number, number];
  rotation_order?: RotationOrder;
  scale: [number, number, number];
}

export interface MaterialIR {
  color: [number, number, number, number];
  roughness: number;
  metallic: number;
  transmission?: number | null;
  ior?: number | null;
  emission?: { color: [number, number, number, number]; strength: number } | null;
}

export interface GroupGeometryIR {
  kind: "group";
}

export interface PrimitiveGeometryIR {
  kind: "primitive";
  shape: PrimitiveShape;
  size: [number, number, number];
  segments: number;
}

export interface MeshRecipeGeometryIR {
  kind: "mesh_recipe";
  op: string;
  recipe_hash: string;
  kernel_version?: string;
}

export interface AssetGeometryIR {
  kind: "asset";
  asset_id: string;
  material_overrides?: Record<string, MaterialIR> | null;
}

export interface DecalGeometryIR {
  kind: "decal";
  asset_id: string;
  size: [number, number];
  facing: DecalFacing;
  emission_strength: number;
  roughness: number;
}

export interface CameraGeometryIR {
  kind: "camera";
  lens_mm: number;
  sensor_width_mm: number;
  clip_start_m?: number | null;
  clip_end_m?: number | null;
}

export type GeometryIR =
  | GroupGeometryIR
  | PrimitiveGeometryIR
  | MeshRecipeGeometryIR
  | AssetGeometryIR
  | DecalGeometryIR
  | CameraGeometryIR;

export interface BendDeformIR {
  axis: "X" | "Y" | "Z";
  angle: number;
  pivot: [number, number, number];
  limit?: [number, number] | null;
}

export interface ObjectNodeIR {
  id: string;
  parent: string | null;
  pivot: [number, number, number] | null;
  track_to?: string | null;
  geometry: GeometryIR;
  material: MaterialIR | null;
  transform: TransformIR;
  deform?: { bend?: BendDeformIR } | null;
}

export interface AssetIR {
  id: string;
  path: string;
  sha256: string;
}

export interface KeyframeIR {
  frame: number;
  value: number;
  easing: EasingName;
}

export interface TrackIR {
  id: string;
  target: { object: string; channel: string };
  keys: KeyframeIR[];
}

export interface CameraIR {
  location: [number, number, number];
  look_at: [number, number, number];
  lens_mm: number;
  sensor_width_mm: number;
  clip_start_m?: number | null;
  clip_end_m?: number | null;
}

export interface LightIR {
  preset?: string;
  type: "SUN" | "AREA" | "POINT" | "SPOT";
  color: [number, number, number];
  energy: number;
  location?: [number, number, number] | null;
  rotation_euler: [number, number, number];
  size_m?: number | null;
  size_y_m?: number | null;
  shape?: string | null;
}

export interface EnvironmentIR {
  floor?: { color: [number, number, number, number]; size: number } | null;
  background: [number, number, number, number];
  sky?: { type: string; color?: [number, number, number, number] } | null;
}

export interface ColorManagementIR {
  view_transform?: string;
  look?: string;
  exposure?: number;
}

export interface SceneIR {
  ir_version: string;
  video: {
    fps: number;
    width: number;
    height: number;
    frame_start: number;
    frame_end: number;
  };
  assets?: AssetIR[];
  objects: ObjectNodeIR[];
  tracks: TrackIR[];
  camera?: CameraIR | null;
  cuts?: Array<{ frame: number; camera: string }> | null;
  lights: LightIR[];
  environment: EnvironmentIR;
  output: {
    color_management?: ColorManagementIR | null;
  };
}
