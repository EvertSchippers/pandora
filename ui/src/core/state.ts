// The single application state (a vanilla Zustand store; React binds to it in ui/).
import type {
  Annotation, CameraObservation, Capabilities, FrameInfo, Health, ObjectInfo, Pixel, Progress, ScaleObservation, Solve, Trail, Video, VideoSolution,
} from './api-types';

export interface Notice {
  id: number;
  level: 'info' | 'error';
  message: string;
}

export interface AnnotationDraft {
  type: string;
  frameId: string;
  frameIndex: number;
  pixels: Pixel[];
  /** 'placing' until all clicks are in, then 'details' (object / feature / geometry form). */
  stage: 'placing' | 'details';
}

export interface ViewOptions {
  showAnnotations: boolean;
  showReprojections: boolean;
  showLoupe: boolean;
  showGrid: boolean;
  showObjects3d: boolean;
  showTrailPaths: boolean;
}

export interface AppState {
  phase: 'loading' | 'ready' | 'error';
  /** The server answered 401: ask the user for the API token. */
  authRequired: boolean;
  capabilities: Capabilities | null;
  /** Version stamps of the server; null until (or unless) the health endpoint answered. */
  health: Health | null;
  videos: Video[];

  currentFileId: string | null;
  /** frame_id by frame index, filled live from the thumbnail stream. */
  frameIds: string[];
  /** Number of leading frames that are available (the slider range). */
  framesAvailable: number;
  frames: FrameInfo[];
  trails: Trail[];
  progress: Progress | null;

  /** THE selection: both the frame browser and the 3D view derive from this one value. */
  selectedFrameIndex: number;
  selectedAnnotationId: string | null;

  /** Active annotation tool (annotation type) or null for navigate/select. */
  toolType: string | null;
  draft: AnnotationDraft | null;
  committing: boolean;
  lastObjectId: string | null;

  objects: ObjectInfo[];
  annotations: Annotation[];
  cameraObservations: CameraObservation[];
  scaleObservations: ScaleObservation[];

  solution: VideoSolution | null;
  solve: Solve | null;

  upload: { fileId: string; fraction: number } | null;
  /** Counters bumped by View commands; the panes react to a change. */
  fitFrameRequest: number;
  fit3dRequest: number;
  view: ViewOptions;
  notices: Notice[];
}

export const initialState: AppState = {
  phase: 'loading',
  authRequired: false,
  capabilities: null,
  health: null,
  videos: [],
  currentFileId: null,
  frameIds: [],
  framesAvailable: 0,
  frames: [],
  trails: [],
  progress: null,
  selectedFrameIndex: 0,
  selectedAnnotationId: null,
  toolType: null,
  draft: null,
  committing: false,
  lastObjectId: null,
  objects: [],
  annotations: [],
  cameraObservations: [],
  scaleObservations: [],
  solution: null,
  solve: null,
  upload: null,
  fitFrameRequest: 0,
  fit3dRequest: 0,
  view: {
    showAnnotations: true,
    showReprojections: true,
    showLoupe: true,
    showGrid: true,
    showObjects3d: true,
    showTrailPaths: true,
  },
  notices: [],
};
