import { useEffect, useMemo, useRef, useState } from 'react';
import type { AnnotationDetails } from '../core/annotation-request';
import { defaultGeometryForm, resolveAnnotationTools } from '../core/annotation-tools';
import { useActions, useAppState } from './context';
import { VectorInput } from './Dialog';

const NEW_FEATURE = '__new__';

/** Details of a freshly drawn annotation: which object / feature it is a sighting of, and the feature geometry. */
export function AnnotationForm() {
  const actions = useActions();
  const draft = useAppState((s) => s.draft);
  const capabilities = useAppState((s) => s.capabilities);
  const objects = useAppState((s) => s.objects);
  const lastObjectId = useAppState((s) => s.lastObjectId);
  const committing = useAppState((s) => s.committing);
  const tool = useMemo(() => resolveAnnotationTools(capabilities).find((t) => t.type === draft?.type), [capabilities, draft?.type]);

  const [objectId, setObjectId] = useState(lastObjectId ?? objects[0]?.object_id ?? '');
  const [featureChoice, setFeatureChoice] = useState(NEW_FEATURE);
  const [featureName, setFeatureName] = useState('');
  const [free, setFree] = useState(true);
  const [geometry, setGeometry] = useState(() => (tool ? defaultGeometryForm(tool) : {}));
  const [sigmaPx, setSigmaPx] = useState('2');
  const [errors, setErrors] = useState<Record<string, string>>({});
  const firstInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    firstInput.current?.focus();
    firstInput.current?.select();
  }, []);

  const candidates = useMemo(
    () => (objects.find((o) => o.object_id === objectId.trim())?.features ?? []).filter((f) => f.annotation_type === draft?.type),
    [objects, objectId, draft?.type],
  );
  useEffect(() => {
    if (featureChoice !== NEW_FEATURE && !candidates.some((f) => f.feature_id === featureChoice)) setFeatureChoice(NEW_FEATURE);
  }, [candidates, featureChoice]);

  if (!draft || !tool || draft.stage !== 'details') return null;
  const isNew = featureChoice === NEW_FEATURE;
  const objectExists = objects.some((o) => o.object_id === objectId.trim());

  const save = async () => {
    const details: AnnotationDetails = { objectId, newFeature: isNew, featureId: isNew ? featureName : featureChoice, free, geometry, sigmaPx };
    const result = await actions.commitAnnotation(details);
    setErrors(result.ok ? {} : result.errors);
  };

  return (
    <form
      className="panel annotation-form"
      aria-label="Annotation details"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
      onKeyDown={(e) => {
        e.stopPropagation();
        if (e.key === 'Escape') actions.cancelDraft();
      }}
    >
      <header className="panel-title">
        New {tool.label.toLowerCase()} <span className="muted">· frame {draft.frameIndex}</span>
      </header>
      <div className="pixel-list mono">
        {draft.pixels.map((p, i) => (
          <span key={i}>
            ({p[0].toFixed(2)}, {p[1].toFixed(2)})
          </span>
        ))}
      </div>

      <label className={`field${errors.objectId ? ' field-invalid' : ''}`}>
        <span className="field-label">Object</span>
        <span className="field-control">
          <input
            ref={firstInput}
            className="input"
            list="object-ids"
            aria-label="Object"
            placeholder="pick or type a new id"
            value={objectId}
            onChange={(e) => setObjectId(e.target.value)}
          />
          <datalist id="object-ids">
            {objects.map((o) => (
              <option key={o.object_id} value={o.object_id} />
            ))}
          </datalist>
        </span>
        {errors.objectId ? <span className="field-error">{errors.objectId}</span> : <span className="field-hint">{objectId.trim() === '' ? '' : objectExists ? 'existing object' : 'new object'}</span>}
      </label>

      <label className={`field${errors.featureId && !isNew ? ' field-invalid' : ''}`}>
        <span className="field-label">Feature</span>
        <span className="field-control">
          <select className="input" aria-label="Feature" value={featureChoice} onChange={(e) => setFeatureChoice(e.target.value)}>
            <option value={NEW_FEATURE}>New feature</option>
            {candidates.map((f) => (
              <option key={f.feature_id} value={f.feature_id}>
                {f.feature_id}
                {f.free ? ' (estimated)' : ''}
              </option>
            ))}
          </select>
        </span>
        {errors.featureId && !isNew ? <span className="field-error">{errors.featureId}</span> : null}
      </label>

      {isNew ? (
        <>
          <label className={`field${errors.featureId ? ' field-invalid' : ''}`}>
            <span className="field-label">Feature id</span>
            <span className="field-control">
              <input className="input" aria-label="Feature id" placeholder="optional" value={featureName} onChange={(e) => setFeatureName(e.target.value)} />
            </span>
            {errors.featureId ? <span className="field-error">{errors.featureId}</span> : null}
          </label>
          <label className="check">
            <input type="checkbox" checked={free} onChange={(e) => setFree(e.target.checked)} />
            Estimate the geometry (free)
          </label>
          {!free
            ? tool.geometryFields.map((field) => (
                <VectorInput
                  key={field.name}
                  label={field.label}
                  unit={field.unit}
                  values={geometry[field.name] ?? []}
                  error={errors[`geometry.${field.name}`]}
                  onChange={(values) => setGeometry((g) => ({ ...g, [field.name]: values }))}
                />
              ))
            : null}
        </>
      ) : null}

      <label className={`field${errors.sigmaPx ? ' field-invalid' : ''}`}>
        <span className="field-label">
          Accuracy σ<span className="unit"> [px]</span>
        </span>
        <span className="field-control">
          <input className="input num" inputMode="decimal" aria-label="Accuracy in pixels" value={sigmaPx} onChange={(e) => setSigmaPx(e.target.value)} />
        </span>
        {errors.sigmaPx ? <span className="field-error">{errors.sigmaPx}</span> : null}
      </label>

      {errors.form || errors.pixels ? (
        <div className="form-error" role="alert">
          {errors.form ?? errors.pixels}
        </div>
      ) : null}
      <footer className="panel-footer">
        <button type="button" className="btn" onClick={() => actions.cancelDraft()}>
          Cancel
        </button>
        <button type="submit" className="btn btn-primary" disabled={committing}>
          {committing ? 'Saving…' : 'Save annotation'}
        </button>
      </footer>
    </form>
  );
}
