// Predicted image positions of solved features in a frame (drawn over the frame after a solve).
import type { Annotation, Pixel, SolutionFeature, VideoSolution } from './api-types';
import type { AnnotationToolDef } from './annotation-tools';
import type { CameraModel } from './camera-models';
import { poseApply, poseCompose, poseInverse, type Pose } from './math';
import { distanceToPolylines } from './viewport';

export interface ReprojectedFeature {
  featureId: string;
  objectId: string;
  type: string;
  /** Pixel polylines; a point feature is one polyline with a single vertex. */
  polylines: Pixel[][];
}

export function reprojectFeature(
  feature: SolutionFeature,
  T_world_frame: Pose,
  T_world_object: Pose,
  model: CameraModel,
  tool: AnnotationToolDef | undefined,
): Pixel[][] {
  if (!tool?.reproject || !feature.geometry) return [];
  const T_frame_object = poseCompose(poseInverse(T_world_frame), T_world_object);
  const T_object_frame = poseInverse(T_frame_object);
  return tool.reproject(feature.geometry, {
    model,
    toCamera: (p) => poseApply(T_frame_object, p),
    cameraInObject: T_object_frame.t,
  });
}

/** All solved features as seen from the given frame. Empty before the first solve (no object poses). */
export function reprojectFeatures(
  solution: VideoSolution | null,
  frameIndex: number,
  model: CameraModel | null,
  tools: ReadonlyMap<string, AnnotationToolDef>,
): ReprojectedFeature[] {
  if (!solution || !model || solution.solve_id == null) return [];
  const frame = solution.frames.find((f) => f.index === frameIndex);
  if (!frame) return [];
  const objects = new Map(solution.objects.map((o) => [o.object_id, o.T_world_object]));
  const result: ReprojectedFeature[] = [];
  for (const feature of solution.features) {
    const T_world_object = objects.get(feature.object_id);
    if (!T_world_object) continue;
    const polylines = reprojectFeature(feature, frame.T_world_frame, T_world_object, model, tools.get(feature.annotation_type));
    if (polylines.length > 0) {
      result.push({ featureId: feature.feature_id, objectId: feature.object_id, type: feature.annotation_type, polylines });
    }
  }
  return result;
}

/** Largest pixel distance between an annotation's clicks and the reprojection of its feature. */
export function annotationErrorPx(annotation: Pick<Annotation, 'pixels'>, polylines: Pixel[][]): number {
  let worst = 0;
  for (const p of annotation.pixels) worst = Math.max(worst, distanceToPolylines(p, polylines));
  return worst;
}
