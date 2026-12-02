import { useMemo, useState } from 'react';
import type { VideoCreate } from '../core/api-types';
import { getCameraModelDef } from '../core/camera-models';
import { cameraAngles } from '../core/math';
import { emptyCameraObservationForm, emptyScaleObservationForm, type CameraObservationForm, type ScaleObservationForm } from '../core/observations';
import { isValidId, parseNumber, radToDeg, slugifyId } from '../core/units';
import { useActions, useAppState, useIsDemo } from './context';
import { Dialog, Field, VectorInput } from './Dialog';

const pretty = (name: string) => name.replace(/[_-]+/g, ' ');

// ------------------------------------------------------------------ upload

export function UploadDialog({ onClose }: { onClose: () => void }) {
  const actions = useActions();
  const demo = useIsDemo();
  const capabilities = useAppState((s) => s.capabilities);
  const videos = useAppState((s) => s.videos);
  const upload = useAppState((s) => s.upload);
  const models = capabilities?.camera_models ?? [];
  const [file, setFile] = useState<File | null>(null);
  const [fileId, setFileId] = useState('');
  const [modelType, setModelType] = useState(models[0]?.type ?? '');
  const [params, setParams] = useState<Record<string, string>>({});
  const [motionType, setMotionType] = useState(capabilities?.motion_types[0] ?? '');
  const [velocity, setVelocity] = useState(capabilities?.velocities[0] ?? '');
  const [errors, setErrors] = useState<Record<string, string>>({});
  const model = models.find((m) => m.type === modelType);

  const submit = async () => {
    const next: Record<string, string> = {};
    if (!file) next.file = 'Choose a video file';
    if (!isValidId(fileId)) next.fileId = 'Use 1-64 letters, digits, _ or -';
    else if (videos.some((v) => v.file_id === fileId)) next.fileId = 'A video with this id already exists';
    if (!model) next.model = 'Pick a camera model';
    const cameraParams: Record<string, number> = {};
    for (const name of model?.params ?? []) {
      const value = parseNumber(params[name]);
      if (value == null) next[`param.${name}`] = 'Enter a number (pixels)';
      else cameraParams[name] = value;
    }
    setErrors(next);
    if (Object.keys(next).length > 0 || !file) return;
    const input: VideoCreate = { file_id: fileId, camera_model_type: modelType, camera_model_params: cameraParams, motion_type: motionType, velocity };
    const result = await actions.uploadVideo(input, file, file.name);
    if (result.ok) onClose();
    else setErrors(result.errors);
  };

  return (
    <Dialog title="Upload video" onClose={upload ? undefined : onClose} onSubmit={() => void submit()} submitLabel="Upload" busy={!!upload} error={errors.form}>
      {demo ? <p className="dialog-note">Demo mode: the file is not sent anywhere; a synthetic video is processed instead.</p> : null}
      <Field label="Video file" error={errors.file}>
        <input
          type="file"
          accept="video/*,.mp4,.mov,.mkv,.insv,.360"
          aria-label="Video file"
          onChange={(e) => {
            const picked = e.target.files?.[0] ?? null;
            setFile(picked);
            if (picked && fileId === '') setFileId(slugifyId(picked.name));
          }}
        />
      </Field>
      <Field label="Video id" error={errors.fileId} hint="Identifies the video in exports and URLs">
        <input className="input" aria-label="Video id" value={fileId} onChange={(e) => setFileId(e.target.value)} />
      </Field>
      <Field label="Camera model" error={errors.model}>
        <select className="input" aria-label="Camera model" value={modelType} onChange={(e) => setModelType(e.target.value)}>
          {models.map((m) => (
            <option key={m.type} value={m.type}>
              {getCameraModelDef(m.type)?.label ?? pretty(m.type)}
            </option>
          ))}
        </select>
      </Field>
      {(model?.params ?? []).map((name) => (
        <Field key={name} label={`${name} [px]`} error={errors[`param.${name}`]}>
          <input className="input num" inputMode="decimal" aria-label={`Camera parameter ${name}`} value={params[name] ?? ''} onChange={(e) => setParams((p) => ({ ...p, [name]: e.target.value }))} />
        </Field>
      ))}
      <Field label="Motion type">
        <select className="input" aria-label="Motion type" value={motionType} onChange={(e) => setMotionType(e.target.value)}>
          {(capabilities?.motion_types ?? []).map((m) => (
            <option key={m} value={m}>
              {pretty(m)}
            </option>
          ))}
        </select>
      </Field>
      <Field label="Velocity">
        <select className="input" aria-label="Velocity" value={velocity} onChange={(e) => setVelocity(e.target.value)}>
          {(capabilities?.velocities ?? []).map((v) => (
            <option key={v} value={v}>
              {pretty(v)}
            </option>
          ))}
        </select>
      </Field>
      {upload ? (
        <div className="progress" role="progressbar" aria-label="Upload progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(upload.fraction * 100)}>
          <div className="progress-bar" style={{ width: `${upload.fraction * 100}%` }} />
        </div>
      ) : null}
    </Dialog>
  );
}

// ------------------------------------------------------------------ camera observation

export function CameraObservationDialog({ onClose }: { onClose: () => void }) {
  const actions = useActions();
  const frameIndex = useAppState((s) => s.selectedFrameIndex);
  const solution = useAppState((s) => s.solution);
  const pose = useMemo(() => (solution?.solve_id != null ? solution.frames.find((f) => f.index === frameIndex)?.T_world_frame : undefined), [solution, frameIndex]);
  const [form, setForm] = useState<CameraObservationForm>(() => {
    const initial = emptyCameraObservationForm();
    if (pose) {
      // Start from the current estimate so that a small correction is quick to enter.
      const angles = cameraAngles(pose.q);
      const [x, y, z] = pose.t.map((v) => v.toFixed(3)) as [string, string, string];
      initial.position = { ...initial.position, x, y, z };
      initial.tilt = { ...initial.tilt, pitchDeg: radToDeg(angles.pitch).toFixed(2), rollDeg: radToDeg(angles.roll).toFixed(2) };
      initial.yaw = { ...initial.yaw, valueDeg: radToDeg(angles.yaw).toFixed(2) };
    }
    return initial;
  });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    setBusy(true);
    const result = await actions.addCameraObservation(form);
    setBusy(false);
    if (result.ok) onClose();
    else setErrors(result.errors);
  };
  const firstError = (prefix: string) => Object.entries(errors).find(([key]) => key.startsWith(prefix))?.[1];

  return (
    <Dialog title={`Camera observation · frame ${frameIndex}`} onClose={onClose} onSubmit={() => void submit()} submitLabel="Add observation" busy={busy} error={errors.form} width={500}>
      <p className="dialog-note">What is known about the camera at this frame, in the world frame (Z up). Angles in degrees, lengths in metres.</p>
      <fieldset className="group">
        <label className="check group-title">
          <input type="checkbox" checked={form.position.enabled} onChange={(e) => setForm((f) => ({ ...f, position: { ...f.position, enabled: e.target.checked } }))} />
          Position
        </label>
        {form.position.enabled ? (
          <>
            <VectorInput
              label="Position"
              unit="m"
              values={[form.position.x, form.position.y, form.position.z]}
              error={firstError('position.x') ?? firstError('position.y') ?? firstError('position.z')}
              onChange={([x = '', y = '', z = '']) => setForm((f) => ({ ...f, position: { ...f.position, x, y, z } }))}
            />
            <VectorInput label="Position accuracy" unit="m" values={[form.position.accuracy]} error={errors['position.accuracy']} onChange={([accuracy = '']) => setForm((f) => ({ ...f, position: { ...f.position, accuracy } }))} />
          </>
        ) : null}
      </fieldset>
      <fieldset className="group">
        <label className="check group-title">
          <input type="checkbox" checked={form.tilt.enabled} onChange={(e) => setForm((f) => ({ ...f, tilt: { ...f.tilt, enabled: e.target.checked } }))} />
          Tilt (pitch and roll)
        </label>
        {form.tilt.enabled ? (
          <>
            <VectorInput label="Pitch" unit="°" values={[form.tilt.pitchDeg]} error={errors['tilt.pitch']} onChange={([pitchDeg = '']) => setForm((f) => ({ ...f, tilt: { ...f.tilt, pitchDeg } }))} />
            <VectorInput label="Roll" unit="°" values={[form.tilt.rollDeg]} error={errors['tilt.roll']} onChange={([rollDeg = '']) => setForm((f) => ({ ...f, tilt: { ...f.tilt, rollDeg } }))} />
            <VectorInput label="Tilt accuracy" unit="°" values={[form.tilt.accuracyDeg]} error={errors['tilt.accuracy']} onChange={([accuracyDeg = '']) => setForm((f) => ({ ...f, tilt: { ...f.tilt, accuracyDeg } }))} />
          </>
        ) : null}
      </fieldset>
      <fieldset className="group">
        <label className="check group-title">
          <input type="checkbox" checked={form.yaw.enabled} onChange={(e) => setForm((f) => ({ ...f, yaw: { ...f.yaw, enabled: e.target.checked } }))} />
          Yaw (heading, counter-clockwise from world +X)
        </label>
        {form.yaw.enabled ? (
          <>
            <VectorInput label="Yaw" unit="°" values={[form.yaw.valueDeg]} error={errors['yaw.value']} onChange={([valueDeg = '']) => setForm((f) => ({ ...f, yaw: { ...f.yaw, valueDeg } }))} />
            <VectorInput label="Yaw accuracy" unit="°" values={[form.yaw.accuracyDeg]} error={errors['yaw.accuracy']} onChange={([accuracyDeg = '']) => setForm((f) => ({ ...f, yaw: { ...f.yaw, accuracyDeg } }))} />
          </>
        ) : null}
      </fieldset>
    </Dialog>
  );
}

// ------------------------------------------------------------------ scale observation

export function ScaleObservationDialog({ onClose }: { onClose: () => void }) {
  const actions = useActions();
  const objects = useAppState((s) => s.objects);
  const [form, setForm] = useState<ScaleObservationForm>(() => emptyScaleObservationForm(objects[0]?.object_id ?? '', objects[1]?.object_id ?? objects[0]?.object_id ?? ''));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    setBusy(true);
    const result = await actions.addScaleObservation(form);
    setBusy(false);
    if (result.ok) onClose();
    else setErrors(result.errors);
  };
  const objectSelect = (label: string, value: string, onChange: (value: string) => void, error?: string) => (
    <Field label={label} error={error}>
      <select className="input" aria-label={label} value={value} onChange={(e) => onChange(e.target.value)}>
        {objects.length === 0 ? <option value="">No objects yet</option> : null}
        {objects.map((o) => (
          <option key={o.object_id} value={o.object_id}>
            {o.object_id}
          </option>
        ))}
      </select>
    </Field>
  );

  return (
    <Dialog title="Scale observation" onClose={onClose} onSubmit={() => void submit()} submitLabel="Add observation" busy={busy} error={errors.form} width={500}>
      <p className="dialog-note">A known distance between two points, each given as an offset in an object&apos;s own frame (metres).</p>
      {objectSelect('Object A', form.objectA, (objectA) => setForm((f) => ({ ...f, objectA })), errors.objectA)}
      <VectorInput label="Offset in A" unit="m" values={form.offsetA} error={errors.offsetA} onChange={(v) => setForm((f) => ({ ...f, offsetA: [v[0] ?? '', v[1] ?? '', v[2] ?? ''] }))} />
      {objectSelect('Object B', form.objectB, (objectB) => setForm((f) => ({ ...f, objectB })), errors.objectB)}
      <VectorInput label="Offset in B" unit="m" values={form.offsetB} error={errors.offsetB} onChange={(v) => setForm((f) => ({ ...f, offsetB: [v[0] ?? '', v[1] ?? '', v[2] ?? ''] }))} />
      <VectorInput label="Distance A–B" unit="m" values={[form.distance]} error={errors.distance} onChange={([distance = '']) => setForm((f) => ({ ...f, distance }))} />
      <VectorInput label="Accuracy" unit="m" values={[form.accuracy]} error={errors.accuracy} onChange={([accuracy = '']) => setForm((f) => ({ ...f, accuracy }))} />
    </Dialog>
  );
}

// ------------------------------------------------------------------ token

export function TokenDialog() {
  const actions = useActions();
  const [token, setToken] = useState('');
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    await actions.provideToken(token);
    setBusy(false);
  };
  return (
    <Dialog title="API token required" onSubmit={() => void submit()} submitLabel="Continue" busy={busy}>
      <p className="dialog-note">This server is protected. Enter the API token (PANDORA_API_TOKEN); it is kept in this browser only.</p>
      <Field label="Token">
        <input className="input" type="password" autoComplete="off" aria-label="API token" value={token} onChange={(e) => setToken(e.target.value)} />
      </Field>
    </Dialog>
  );
}
