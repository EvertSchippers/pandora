// The port through which the core talks to the server. Implemented by adapters/HttpApi and adapters/FakeApi.
import type {
  Annotation, AnnotationCreate, AnnotationFilter, CameraObservation, CameraObservationIn, Capabilities, FrameInfo, Health, ObjectInfo, PoseExportFormat, Progress, ScaleObservation, ScaleObservationIn, Solve, ThumbnailEvent, Trail, Video, VideoCreate, VideoSolution,
} from './api-types';

export type Unsubscribe = () => void;

export interface StreamHandlers<T> {
  onEvent(data: T): void;
  /** The stream finished normally (no more events will come). */
  onEnd?(): void;
  /** The stream broke and will not recover by itself. */
  onError?(error: Error): void;
}

export interface UploadOptions {
  filename?: string;
  /** Fraction 0..1 of the bytes sent. */
  onProgress?(fraction: number): void;
}

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = 'ApiError';
  }
}
/** HTTP 401: the bearer token is missing or wrong. */
export class UnauthorizedError extends ApiError {
  constructor(message = 'Authentication required') {
    super(message, 401);
    this.name = 'UnauthorizedError';
  }
}

export interface ApiPort {
  /** Set (or clear) the bearer token used for all further calls. */
  setAuthToken(token: string | null): void;

  getCapabilities(): Promise<Capabilities>;
  /** Liveness and version stamps (needs no authentication). */
  getHealth(): Promise<Health>;

  listVideos(): Promise<Video[]>;
  getVideo(fileId: string): Promise<Video>;
  createVideo(input: VideoCreate): Promise<Video>;
  uploadVideoContent(fileId: string, content: Blob, options?: UploadOptions): Promise<Video>;
  deleteVideo(fileId: string): Promise<void>;
  subscribeProgress(fileId: string, handlers: StreamHandlers<Progress>): Unsubscribe;
  subscribeThumbnails(fileId: string, handlers: StreamHandlers<ThumbnailEvent>): Unsubscribe;
  listFrames(fileId: string): Promise<FrameInfo[]>;
  listTrails(fileId: string): Promise<Trail[]>;
  getSolution(fileId: string): Promise<VideoSolution>;

  /** URLs usable directly in <img src> / <a href> (authentication included). */
  thumbnailUrl(frameId: string): string;
  frameUrl(frameId: string): string;
  posesUrl(fileId: string, format: PoseExportFormat): string;

  listObjects(): Promise<ObjectInfo[]>;
  deleteObject(objectId: string): Promise<void>;
  addAnnotation(objectId: string, body: AnnotationCreate): Promise<Annotation>;
  listAnnotations(filter?: AnnotationFilter): Promise<Annotation[]>;
  deleteAnnotation(annotationId: string): Promise<void>;

  addCameraObservation(frameId: string, body: CameraObservationIn): Promise<CameraObservation>;
  listCameraObservations(fileId?: string): Promise<CameraObservation[]>;
  deleteCameraObservation(observationId: string): Promise<void>;
  addScaleObservation(body: ScaleObservationIn): Promise<ScaleObservation>;
  listScaleObservations(): Promise<ScaleObservation[]>;
  deleteScaleObservation(observationId: string): Promise<void>;

  startSolve(fileIds?: string[]): Promise<Solve>;
  getSolve(solveId: string): Promise<Solve>;
  subscribeSolve(solveId: string, handlers: StreamHandlers<Solve>): Unsubscribe;
}
