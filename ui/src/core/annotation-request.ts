// Turning a finished draft + the details form into the POST /objects/{id}/annotations request.
import type { Annotation, AnnotationCreate, ObjectInfo, Pixel } from './api-types';
import { buildGeometry, type AnnotationToolDef, type GeometryFormValues } from './annotation-tools';
import type { AnnotationDraft } from './state';
import { isValidId, parseNumber } from './units';
import { distanceToSegment } from './viewport';

export interface AnnotationDetails {
  objectId: string;
  /** true: create a new feature (featureId is then an optional name); false: another sighting of featureId. */
  newFeature: boolean;
  featureId: string;
  /** Geometry is to be estimated by the solver. */
  free: boolean;
  geometry: GeometryFormValues;
  sigmaPx: string;
}

export type AnnotationRequestResult =
  | { ok: true; objectId: string; body: AnnotationCreate }
  | { ok: false; errors: Record<string, string> };

export function buildAnnotationRequest(
  draft: AnnotationDraft,
  tool: AnnotationToolDef,
  details: AnnotationDetails,
  objects: readonly ObjectInfo[],
): AnnotationRequestResult {
  const errors: Record<string, string> = {};
  const objectId = details.objectId.trim();
  const featureId = details.featureId.trim();
  if (draft.pixels.length !== tool.pixelCount) errors.pixels = `Needs ${tool.pixelCount} point(s)`;
  if (!isValidId(objectId)) errors.objectId = 'Use 1-64 letters, digits, _ or -';
  const sigma = parseNumber(details.sigmaPx);
  if (sigma == null || !(sigma > 0)) errors.sigmaPx = 'Must be greater than 0';

  const body: AnnotationCreate = {
    annotation_type: tool.type,
    annotation_params: { frame_id: draft.frameId, pixels: draft.pixels.map((p): Pixel => [p[0], p[1]]), sigma_px: sigma ?? 2 },
  };
  const existing = objects.find((o) => o.object_id === objectId)?.features ?? [];
  if (!details.newFeature) {
    const feature = existing.find((f) => f.feature_id === featureId);
    if (!feature) errors.featureId = 'Pick a feature';
    else if (feature.annotation_type !== tool.type) errors.featureId = `That feature is a ${feature.annotation_type}`;
    body.annotation_params.feature_id = featureId;
  } else {
    if (featureId !== '') {
      if (!isValidId(featureId)) errors.featureId = 'Use 1-64 letters, digits, _ or -';
      else if (existing.some((f) => f.feature_id === featureId)) errors.featureId = 'This feature already exists';
      body.annotation_params.feature_id = featureId;
    }
    if (details.free) {
      body.annotation_params.free = true;
    } else {
      const geometry = buildGeometry(tool, details.geometry);
      if (geometry.ok) body.annotation_params.geometry = geometry.geometry;
      else for (const [field, message] of Object.entries(geometry.errors)) errors[`geometry.${field}`] = message;
    }
  }
  return Object.keys(errors).length > 0 ? { ok: false, errors } : { ok: true, objectId, body };
}

/** The annotation under an image position (within `tolerancePx` image pixels), nearest first. */
export function hitTestAnnotations(annotations: readonly Annotation[], pixel: Pixel, tolerancePx: number): Annotation | null {
  let best: Annotation | null = null;
  let bestDistance = tolerancePx;
  for (const annotation of annotations) {
    const first = annotation.pixels[0];
    if (!first) continue;
    let d = Math.hypot(pixel[0] - first[0], pixel[1] - first[1]);
    for (let i = 1; i < annotation.pixels.length; i++) {
      const a = annotation.pixels[i - 1];
      const b = annotation.pixels[i];
      if (a && b) d = Math.min(d, distanceToSegment(pixel, a, b));
    }
    if (d <= bestDistance) {
      best = annotation;
      bestDistance = d;
    }
  }
  return best;
}
