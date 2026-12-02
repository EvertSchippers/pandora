import { useMemo } from 'react';
import type { CameraObservation } from '../core/api-types';
import { RESIDUAL_COLORS, residualSeverity } from '../core/colors';
import { annotationsForFrame, cameraObservationsForFrame, residualsByRef } from '../core/selectors';
import { radToDeg } from '../core/units';
import { AnnotationForm } from './AnnotationForm';
import { useActions, useAppState } from './context';

function Chi2({ value }: { value: number | undefined }) {
  if (value === undefined) return null;
  const severity = residualSeverity(value);
  return (
    <span className="chi2 mono" style={{ color: RESIDUAL_COLORS[severity] }} title={`chi² = ${value.toFixed(2)} (${severity})`} data-severity={severity}>
      χ² {value >= 100 ? value.toFixed(0) : value.toFixed(1)}
    </span>
  );
}

function describeCameraObservation(o: CameraObservation): string {
  const parts: string[] = [];
  if (o.position) parts.push(`pos (${o.position.value.map((v) => v.toFixed(2)).join(', ')}) ±${o.position.accuracy} m`);
  if (o.tilt) parts.push(`pitch ${radToDeg(o.tilt.pitch).toFixed(1)}° roll ${radToDeg(o.tilt.roll).toFixed(1)}° ±${radToDeg(o.tilt.accuracy).toFixed(1)}°`);
  if (o.yaw) parts.push(`yaw ${radToDeg(o.yaw.value).toFixed(1)}° ±${radToDeg(o.yaw.accuracy).toFixed(1)}°`);
  return parts.join(' · ');
}

/** Side panel of the frame browser: the annotation form, what is on this frame, objects and observations. */
export function Inspector() {
  const actions = useActions();
  const draft = useAppState((s) => s.draft);
  const frameIndex = useAppState((s) => s.selectedFrameIndex);
  const frameIds = useAppState((s) => s.frameIds);
  const allAnnotations = useAppState((s) => s.annotations);
  const allCameraObservations = useAppState((s) => s.cameraObservations);
  const scaleObservations = useAppState((s) => s.scaleObservations);
  const objects = useAppState((s) => s.objects);
  const solution = useAppState((s) => s.solution);
  const selectedAnnotationId = useAppState((s) => s.selectedAnnotationId);

  const frameId = frameIds[frameIndex] ?? null;
  const annotations = useMemo(() => annotationsForFrame(allAnnotations, frameId), [allAnnotations, frameId]);
  const cameraObservations = useMemo(() => cameraObservationsForFrame(allCameraObservations, frameId), [allCameraObservations, frameId]);
  const residuals = useMemo(() => residualsByRef(solution?.solve_id != null ? solution.residuals : []), [solution]);
  const annotationCount = useMemo(() => {
    const counts = new Map<string, number>();
    for (const a of allAnnotations) counts.set(a.object_id, (counts.get(a.object_id) ?? 0) + 1);
    return counts;
  }, [allAnnotations]);

  return (
    <aside className="inspector" aria-label="Inspector">
      {draft?.stage === 'details' ? <AnnotationForm key={`${draft.frameId}-${draft.type}-${draft.pixels.join()}`} /> : null}

      <section className="panel">
        <header className="panel-title">
          Frame {frameId == null ? '–' : frameIndex} <span className="count">{annotations.length + cameraObservations.length}</span>
        </header>
        {annotations.length === 0 && cameraObservations.length === 0 ? <p className="empty">No annotations or observations on this frame.</p> : null}
        <ul className="list" aria-label="Annotations on this frame">
          {annotations.map((a) => (
            <li key={a.annotation_id} className={`list-row${a.annotation_id === selectedAnnotationId ? ' selected' : ''}`} onClick={() => actions.selectAnnotation(a.annotation_id)}>
              <span className={`type-icon type-${a.annotation_type}`} title={a.annotation_type} />
              <span className="list-main">
                <span className="list-title">{a.object_id}</span>
                <span className="list-sub">
                  {a.feature_id} · {a.annotation_type.replace(/_/g, ' ')}
                </span>
              </span>
              <Chi2 value={residuals.get(a.annotation_id)} />
              <button
                type="button"
                className="btn btn-icon btn-danger"
                aria-label={`Delete annotation ${a.object_id} ${a.feature_id}`}
                title="Delete annotation (Del)"
                onClick={(e) => {
                  e.stopPropagation();
                  void actions.deleteAnnotation(a.annotation_id);
                }}
              >
                ×
              </button>
            </li>
          ))}
          {cameraObservations.map((o) => (
            <li key={o.observation_id} className="list-row">
              <span className="type-icon type-camera" title="camera observation" />
              <span className="list-main">
                <span className="list-title">Camera observation</span>
                <span className="list-sub">{describeCameraObservation(o)}</span>
              </span>
              <Chi2 value={residuals.get(o.observation_id)} />
              <button type="button" className="btn btn-icon btn-danger" aria-label="Delete camera observation" title="Delete observation" onClick={() => void actions.deleteCameraObservation(o.observation_id)}>
                ×
              </button>
            </li>
          ))}
        </ul>
      </section>

      <section className="panel">
        <header className="panel-title">
          Objects <span className="count">{objects.length}</span>
        </header>
        {objects.length === 0 ? <p className="empty">Objects appear here when you annotate.</p> : null}
        <ul className="list" aria-label="Objects">
          {objects.map((o) => (
            <li key={o.object_id} className="list-row">
              <span className="type-icon type-object" />
              <span className="list-main">
                <span className="list-title">{o.object_id}</span>
                <span className="list-sub" title={o.features.map((f) => `${f.feature_id} (${f.annotation_type}${f.free ? ', estimated' : ''})`).join('\n')}>
                  {o.features.length} feature{o.features.length === 1 ? '' : 's'} · {annotationCount.get(o.object_id) ?? 0} sighting{(annotationCount.get(o.object_id) ?? 0) === 1 ? '' : 's'} here
                </span>
              </span>
              <button
                type="button"
                className="btn btn-icon btn-danger"
                aria-label={`Delete object ${o.object_id}`}
                title="Delete the object with all its features and annotations"
                onClick={() => {
                  if (window.confirm(`Delete object "${o.object_id}" with all its features, annotations and scale observations (in every video)?`)) void actions.deleteObject(o.object_id);
                }}
              >
                ×
              </button>
            </li>
          ))}
        </ul>
      </section>

      <section className="panel">
        <header className="panel-title">
          Scale observations <span className="count">{scaleObservations.length}</span>
        </header>
        {scaleObservations.length === 0 ? <p className="empty">None. Without one (or two camera positions, or features of known size) the scale is arbitrary.</p> : null}
        <ul className="list" aria-label="Scale observations">
          {scaleObservations.map((o) => (
            <li key={o.observation_id} className="list-row">
              <span className="type-icon type-scale" />
              <span className="list-main">
                <span className="list-title">
                  {o.object_a_id} ↔ {o.object_b_id}
                </span>
                <span className="list-sub">
                  {o.distance_a_b} m ±{o.accuracy ?? 0.01} m
                </span>
              </span>
              <Chi2 value={residuals.get(o.observation_id)} />
              <button type="button" className="btn btn-icon btn-danger" aria-label="Delete scale observation" title="Delete observation" onClick={() => void actions.deleteScaleObservation(o.observation_id)}>
                ×
              </button>
            </li>
          ))}
        </ul>
      </section>
    </aside>
  );
}
