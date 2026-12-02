// Observation forms: the UI edits degrees / metres as text, the wire format is radians / metres.
import type { CameraObservationIn, Capabilities, ObservationTypeCapability, ScaleObservationIn } from './api-types';
import type { Vec3 } from './math';
import { degToRad, isValidId, parseNumber } from './units';

export interface CameraObservationForm {
  position: { enabled: boolean; x: string; y: string; z: string; accuracy: string };
  tilt: { enabled: boolean; pitchDeg: string; rollDeg: string; accuracyDeg: string };
  yaw: { enabled: boolean; valueDeg: string; accuracyDeg: string };
}

export const emptyCameraObservationForm = (): CameraObservationForm => ({
  position: { enabled: false, x: '0', y: '0', z: '0', accuracy: '0.05' },
  tilt: { enabled: false, pitchDeg: '0', rollDeg: '0', accuracyDeg: '1' },
  yaw: { enabled: false, valueDeg: '0', accuracyDeg: '2' },
});

export type FormResult<T> = { ok: true; value: T } | { ok: false; errors: Record<string, string> };

export function buildCameraObservation(form: CameraObservationForm): FormResult<CameraObservationIn> {
  const errors: Record<string, string> = {};
  const value: CameraObservationIn = {};
  const need = (key: string, text: string, positive = false): number => {
    const n = parseNumber(text);
    if (n == null) errors[key] = 'Enter a number';
    else if (positive && !(n > 0)) errors[key] = 'Must be greater than 0';
    return n ?? 0;
  };
  if (form.position.enabled) {
    const p: Vec3 = [need('position.x', form.position.x), need('position.y', form.position.y), need('position.z', form.position.z)];
    value.position = { value: p, accuracy: need('position.accuracy', form.position.accuracy, true) };
  }
  if (form.tilt.enabled) {
    value.tilt = {
      pitch: degToRad(need('tilt.pitch', form.tilt.pitchDeg)),
      roll: degToRad(need('tilt.roll', form.tilt.rollDeg)),
      accuracy: degToRad(need('tilt.accuracy', form.tilt.accuracyDeg, true)),
    };
  }
  if (form.yaw.enabled) {
    value.yaw = {
      value: degToRad(need('yaw.value', form.yaw.valueDeg)),
      accuracy: degToRad(need('yaw.accuracy', form.yaw.accuracyDeg, true)),
    };
  }
  if (!form.position.enabled && !form.tilt.enabled && !form.yaw.enabled) {
    errors.form = 'Enable at least one of position, tilt or yaw';
  }
  return Object.keys(errors).length > 0 ? { ok: false, errors } : { ok: true, value };
}

export interface ScaleObservationForm {
  objectA: string;
  offsetA: [string, string, string];
  objectB: string;
  offsetB: [string, string, string];
  distance: string;
  accuracy: string;
}

export const emptyScaleObservationForm = (objectA = '', objectB = ''): ScaleObservationForm => ({
  objectA,
  offsetA: ['0', '0', '0'],
  objectB,
  offsetB: ['0', '0', '0'],
  distance: '1',
  accuracy: '0.01',
});

export function buildScaleObservation(form: ScaleObservationForm): FormResult<ScaleObservationIn> {
  const errors: Record<string, string> = {};
  const vec = (key: string, texts: string[]): Vec3 => {
    const n = [0, 1, 2].map((i) => parseNumber(texts[i]));
    if (n.some((v) => v == null)) errors[key] = 'Enter three numbers';
    return [n[0] ?? 0, n[1] ?? 0, n[2] ?? 0];
  };
  if (!isValidId(form.objectA)) errors.objectA = 'Pick object A';
  if (!isValidId(form.objectB)) errors.objectB = 'Pick object B';
  const offsetA = vec('offsetA', form.offsetA);
  const offsetB = vec('offsetB', form.offsetB);
  const distance = parseNumber(form.distance);
  if (distance == null || !(distance > 0)) errors.distance = 'Must be greater than 0';
  const accuracy = parseNumber(form.accuracy);
  if (accuracy == null || !(accuracy > 0)) errors.accuracy = 'Must be greater than 0';
  if (
    !errors.objectA && !errors.offsetA && !errors.offsetB && form.objectA === form.objectB &&
    offsetA.every((v, i) => v === offsetB[i])
  ) {
    errors.objectB = 'The two points must differ';
  }
  if (Object.keys(errors).length > 0) return { ok: false, errors };
  return {
    ok: true,
    value: {
      object_a_id: form.objectA,
      object_a_offset: offsetA,
      object_b_id: form.objectB,
      object_b_offset: offsetB,
      distance_a_b: distance ?? 0,
      accuracy: accuracy ?? 0.01,
    },
  };
}

export type ObservationKind = 'camera' | 'scale';
export interface ObservationMenuEntry {
  /** The UI dialog that handles it; null when this UI has no dialog for the type. */
  kind: ObservationKind | null;
  label: string;
  /** Server type names covered by this entry. */
  types: string[];
}

const typeName = (entry: ObservationTypeCapability): string => {
  if (typeof entry === 'string') return entry;
  const candidate = entry.type ?? entry.name ?? entry.kind;
  return typeof candidate === 'string' ? candidate : JSON.stringify(entry);
};

/**
 * Menu entries for the Observations ribbon group, from GET /capabilities. Camera observation
 * components (camera / position / tilt / yaw) share one dialog; anything with "scale" opens the
 * scale dialog; unknown types are listed (disabled) so a server-side addition is at least visible.
 */
export function resolveObservationMenu(capabilities: Pick<Capabilities, 'observation_types'> | null): ObservationMenuEntry[] {
  const entries: ObservationMenuEntry[] = [];
  const byKind = new Map<ObservationKind, ObservationMenuEntry>();
  for (const raw of capabilities?.observation_types ?? []) {
    const name = typeName(raw);
    const kind: ObservationKind | null = /scale/i.test(name) ? 'scale' : /camera|position|tilt|yaw/i.test(name) ? 'camera' : null;
    if (kind) {
      let entry = byKind.get(kind);
      if (!entry) {
        entry = { kind, label: kind === 'camera' ? 'Camera' : 'Scale', types: [] };
        byKind.set(kind, entry);
        entries.push(entry);
      }
      entry.types.push(name);
    } else {
      entries.push({ kind: null, label: name.replace(/[_-]+/g, ' '), types: [name] });
    }
  }
  return entries;
}
