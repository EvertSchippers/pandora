// Hand-written API types for contracts/README.md §2 (HTTP API, /api/v1).
// Everything the UI knows about the wire format lives in this one file so it can be replaced by
// (or checked against) a client generated from contracts/openapi.yaml.
import type { Pose, Sim3, Vec3 } from './math';

export type Pixel = [number, number];

export type VideoStatus = 'created' | 'processing' | 'ready' | 'failed';
export type ProgressStage = 'queued' | 'probe' | 'decode' | 'track' | 'cut' | 'init' | 'done' | 'failed';
/** Known values today; the server may add more (see GET /capabilities), hence plain strings. */
export type CameraModelType = string; // 'equirect_360' | 'pinhole'
export type MotionType = string; // 'stable_level' | 'stable_yaw' | 'handheld'
export type Velocity = string; // 'slow' | 'fast' | 'timelapse'
export type AnnotationType = string; // 'point_feature' | 'edge_line' | 'cylinder_silhouette'
export type CameraModelParams = Record<string, number>;

export interface VideoCreate {
  file_id: string;
  camera_model_type: CameraModelType;
  camera_model_params: CameraModelParams;
  motion_type: MotionType;
  velocity: Velocity;
}

export interface Video extends VideoCreate {
  filename: string | null;
  status: VideoStatus;
  error: string | null;
  width: number | null;
  height: number | null;
  fps: number | null;
  frame_count: number | null;
  frames_available: number;
  revision: number;
  solution_revision: number | null;
}

export interface Progress {
  stage: ProgressStage;
  fraction: number;
  eta_seconds: number | null;
  message: string;
}

export interface ThumbnailEvent {
  frame_id: string;
  index: number;
  url: string;
}

export interface FrameInfo {
  frame_id: string;
  index: number;
  timestamp: number;
  trail_id: string | null;
}

export interface Trail {
  trail_id: string;
  start_index: number;
  end_index: number;
  frame_count: number;
}

/** Geometry in the object frame; the fields depend on the annotation type. */
export type Geometry = Record<string, number | number[]>;
export interface PointFeatureGeometry {
  offset: Vec3;
}
export interface EdgeLineGeometry {
  point: Vec3;
  direction: Vec3;
}
export interface CylinderSilhouetteGeometry {
  origin: Vec3;
  axis: Vec3;
  radius: number;
}

export interface Feature {
  feature_id: string;
  object_id: string;
  annotation_type: AnnotationType;
  geometry: Geometry | null;
  free: boolean;
}

export interface ObjectInfo {
  object_id: string;
  features: Feature[];
}

export interface AnnotationParams {
  frame_id: string;
  pixels: Pixel[];
  feature_id?: string;
  geometry?: Geometry;
  free?: boolean;
  sigma_px?: number;
}

export interface AnnotationCreate {
  annotation_type: AnnotationType;
  annotation_params: AnnotationParams;
}

export interface Annotation {
  annotation_id: string;
  object_id: string;
  feature_id: string;
  annotation_type: AnnotationType;
  frame_id: string;
  file_id: string;
  pixels: Pixel[];
  sigma_px: number;
}

export interface AnnotationFilter {
  file_id?: string;
  frame_id?: string;
  object_id?: string;
}

export interface CameraObservationIn {
  position?: { value: Vec3; accuracy: number };
  tilt?: { pitch: number; roll: number; accuracy: number };
  yaw?: { value: number; accuracy: number };
}
/** As stored: the server reports the parts that were not observed as `null`. */
export interface CameraObservation {
  observation_id: string;
  frame_id: string;
  file_id: string;
  position?: { value: Vec3; accuracy: number } | null;
  tilt?: { pitch: number; roll: number; accuracy: number } | null;
  yaw?: { value: number; accuracy: number } | null;
}

export interface ScaleObservationIn {
  object_a_id: string;
  object_a_offset: Vec3;
  object_b_id: string;
  object_b_offset: Vec3;
  distance_a_b: number;
  accuracy?: number;
}
export interface ScaleObservation extends ScaleObservationIn {
  observation_id: string;
}

export type SolveStatus = 'queued' | 'running' | 'done' | 'failed';
export interface Solve {
  solve_id: string;
  status: SolveStatus;
  stage: string;
  fraction: number;
  file_ids: string[];
  error: string | null;
  summary: Record<string, unknown> | null;
}

export type ResidualKind = 'annotation' | 'camera_observation' | 'scale_observation';
export interface Residual {
  ref_id: string;
  kind: ResidualKind;
  type: string;
  chi2: number;
}

export interface SolutionFrame {
  frame_id: string;
  index: number;
  trail_id: string | null;
  T_world_frame: Pose;
}
export interface SolutionFeature {
  feature_id: string;
  object_id: string;
  annotation_type: AnnotationType;
  geometry: Geometry;
}

export interface VideoSolution {
  file_id: string;
  /** null → only trail-local initial poses exist. */
  solve_id: string | null;
  revision: number | null;
  stale: boolean;
  frames: SolutionFrame[];
  trails: { trail_id: string; S_world_trail: Sim3 }[];
  objects: { object_id: string; T_world_object: Pose }[];
  features: SolutionFeature[];
  residuals: Residual[];
  gauge_notes: string[];
}

export interface CameraModelCapability {
  type: CameraModelType;
  params: string[];
}
export interface AnnotationTypeCapability {
  type: AnnotationType;
  pixel_count: number;
  geometry_fields: string[];
}
/** The README leaves the element shape of observation_types open; both forms are accepted. */
export type ObservationTypeCapability = string | { type: string; [key: string]: unknown };

export interface Capabilities {
  version: string;
  camera_models: CameraModelCapability[];
  motion_types: MotionType[];
  velocities: Velocity[];
  annotation_types: AnnotationTypeCapability[];
  observation_types: ObservationTypeCapability[];
  engine?: unknown;
}

export interface Health {
  status: string;
  version: string;
  engine_version: string | null;
  /** Git commit of the server build, the engine binary and the UI bundle the server serves. */
  git_sha?: string | null;
  engine_git_sha?: string | null;
  ui_git_sha?: string | null;
  data_total_bytes?: number | null;
  data_free_bytes?: number | null;
}

/** State of a chunked upload (`/videos/{file_id}/content/chunks`). */
export interface UploadStatus {
  /** Bytes stored so far = offset of the next chunk. */
  received: number;
  /** Set by the last chunk: processing has started. */
  video?: Video | null;
}

export type PoseExportFormat = 'json' | 'blender';
export const POSE_EXPORT_FORMATS: { format: PoseExportFormat; label: string; extension: string }[] = [
  { format: 'json', label: 'JSON', extension: 'json' },
  { format: 'blender', label: 'Blender script', extension: 'py' },
];
