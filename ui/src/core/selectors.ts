// Derived values of AppState. Pure; memoise in the caller where identity matters.
import type { Annotation, CameraObservation, Residual, Trail, Video } from './api-types';
import { resolveAnnotationTools, type AnnotationToolDef } from './annotation-tools';
import { createCameraModel, type CameraModel } from './camera-models';
import { trailColor } from './colors';
import type { AppState } from './state';

export const currentVideo = (s: AppState): Video | null => s.videos.find((v) => v.file_id === s.currentFileId) ?? null;

export const currentFrameId = (s: AppState): string | null => s.frameIds[s.selectedFrameIndex] ?? null;

/** Poses exist but were computed from an older revision of the annotations/observations. */
export function isSolutionStale(video: Video | null): boolean {
  return !!video && video.solution_revision != null && video.solution_revision !== video.revision;
}
export const hasSolution = (video: Video | null): boolean => !!video && video.solution_revision != null;

export const isSolveRunning = (s: AppState): boolean => !!s.solve && (s.solve.status === 'queued' || s.solve.status === 'running');

export const isProcessing = (video: Video | null): boolean => !!video && (video.status === 'processing' || video.status === 'created');

export function toolMap(tools: readonly AnnotationToolDef[]): Map<string, AnnotationToolDef> {
  return new Map(tools.map((t) => [t.type, t]));
}
export const annotationTools = (s: AppState): AnnotationToolDef[] => resolveAnnotationTools(s.capabilities);

export function annotationsForFrame(annotations: readonly Annotation[], frameId: string | null): Annotation[] {
  return frameId == null ? [] : annotations.filter((a) => a.frame_id === frameId);
}
export function cameraObservationsForFrame(observations: readonly CameraObservation[], frameId: string | null): CameraObservation[] {
  return frameId == null ? [] : observations.filter((o) => o.frame_id === frameId);
}

/** chi2 per referenced annotation / observation id. */
export function residualsByRef(residuals: readonly Residual[] | undefined): Map<string, number> {
  const map = new Map<string, number>();
  for (const r of residuals ?? []) map.set(r.ref_id, (map.get(r.ref_id) ?? 0) + r.chi2);
  return map;
}

export function cameraModelOf(video: Video | null): CameraModel | null {
  if (!video || video.width == null || video.height == null) return null;
  return createCameraModel(video.camera_model_type, video.camera_model_params, video.width, video.height);
}

export interface TrailSegment {
  trailId: string;
  color: string;
  startIndex: number;
  endIndex: number;
}
/** Trails ordered along the video with their display colour (shared with the 3D view). */
export function trailSegments(trails: readonly Trail[]): TrailSegment[] {
  return [...trails]
    .sort((a, b) => a.start_index - b.start_index)
    .map((t, i) => ({ trailId: t.trail_id, color: trailColor(i), startIndex: t.start_index, endIndex: t.end_index }));
}
export const trailOrder = (trails: readonly Trail[]): string[] => trailSegments(trails).map((t) => t.trailId);

/** Frame indices at which a new trail starts (excluding the first trail). */
export function trailBoundaries(trails: readonly Trail[]): number[] {
  return trailSegments(trails).slice(1).map((t) => t.startIndex);
}

export function trailAt(trails: readonly Trail[], frameIndex: number): TrailSegment | null {
  return trailSegments(trails).find((t) => frameIndex >= t.startIndex && frameIndex <= t.endIndex) ?? null;
}

/** Frame indices that carry at least one annotation or camera observation (slider markers). */
export function annotatedFrameIndices(s: Pick<AppState, 'annotations' | 'cameraObservations' | 'frameIds'>): number[] {
  const ids = new Set<string>();
  for (const a of s.annotations) ids.add(a.frame_id);
  for (const o of s.cameraObservations) ids.add(o.frame_id);
  const result: number[] = [];
  s.frameIds.forEach((id, index) => {
    if (id !== undefined && ids.has(id)) result.push(index);
  });
  return result;
}
