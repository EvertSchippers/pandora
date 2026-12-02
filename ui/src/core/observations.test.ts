import { describe, expect, it } from 'vitest';
import {
  buildCameraObservation, buildScaleObservation, emptyCameraObservationForm, emptyScaleObservationForm, resolveObservationMenu,
} from './observations';

describe('camera observation form', () => {
  it('needs at least one part', () => {
    expect(buildCameraObservation(emptyCameraObservationForm())).toEqual({ ok: false, errors: { form: 'Enable at least one of position, tilt or yaw' } });
  });

  it('sends radians and metres for degrees and metres', () => {
    const form = emptyCameraObservationForm();
    form.position = { enabled: true, x: '1', y: '2.5', z: '-3', accuracy: '0.1' };
    form.tilt = { enabled: true, pitchDeg: '90', rollDeg: '-45', accuracyDeg: '1' };
    form.yaw = { enabled: true, valueDeg: '180', accuracyDeg: '2' };
    const result = buildCameraObservation(form);
    expect(result.ok).toBe(true);
    if (!result.ok) return;
    expect(result.value.position).toEqual({ value: [1, 2.5, -3], accuracy: 0.1 });
    expect(result.value.tilt!.pitch).toBeCloseTo(Math.PI / 2);
    expect(result.value.tilt!.roll).toBeCloseTo(-Math.PI / 4);
    expect(result.value.tilt!.accuracy).toBeCloseTo(Math.PI / 180);
    expect(result.value.yaw!.value).toBeCloseTo(Math.PI);
    expect(result.value.yaw!.accuracy).toBeCloseTo(Math.PI / 90);
  });

  it('only includes the enabled parts', () => {
    const form = emptyCameraObservationForm();
    form.yaw = { enabled: true, valueDeg: '10', accuracyDeg: '1' };
    const result = buildCameraObservation(form);
    expect(result.ok && Object.keys(result.value)).toEqual(['yaw']);
  });

  it('validates numbers and accuracies', () => {
    const form = emptyCameraObservationForm();
    form.position = { enabled: true, x: 'a', y: '0', z: '0', accuracy: '0' };
    expect(buildCameraObservation(form)).toEqual({ ok: false, errors: { 'position.x': 'Enter a number', 'position.accuracy': 'Must be greater than 0' } });
  });
});

describe('scale observation form', () => {
  it('builds the request', () => {
    const form = { ...emptyScaleObservationForm('a', 'b'), offsetB: ['0', '0', '1.5'] as [string, string, string], distance: '2.5', accuracy: '0.02' };
    expect(buildScaleObservation(form)).toEqual({
      ok: true,
      value: { object_a_id: 'a', object_a_offset: [0, 0, 0], object_b_id: 'b', object_b_offset: [0, 0, 1.5], distance_a_b: 2.5, accuracy: 0.02 },
    });
  });

  it('rejects missing objects, bad numbers and identical points', () => {
    expect(buildScaleObservation({ ...emptyScaleObservationForm('', 'b'), distance: '-1', accuracy: 'x' })).toEqual({
      ok: false,
      errors: { objectA: 'Pick object A', distance: 'Must be greater than 0', accuracy: 'Must be greater than 0' },
    });
    expect(buildScaleObservation(emptyScaleObservationForm('a', 'a'))).toEqual({ ok: false, errors: { objectB: 'The two points must differ' } });
    const twoPointsOfOneObject = { ...emptyScaleObservationForm('a', 'a'), offsetB: ['1', '0', '0'] as [string, string, string] };
    expect(buildScaleObservation(twoPointsOfOneObject).ok).toBe(true);
  });
});

describe('observation menu from capabilities', () => {
  it('maps plain names', () => {
    expect(resolveObservationMenu({ observation_types: ['camera', 'scale'] }).map((e) => e.kind)).toEqual(['camera', 'scale']);
  });

  it('groups camera components into one dialog and accepts objects', () => {
    const menu = resolveObservationMenu({ observation_types: [{ type: 'camera_position' }, { type: 'camera_tilt' }, 'camera_yaw', { type: 'scale_distance' }] });
    expect(menu).toEqual([
      { kind: 'camera', label: 'Camera', types: ['camera_position', 'camera_tilt', 'camera_yaw'] },
      { kind: 'scale', label: 'Scale', types: ['scale_distance'] },
    ]);
  });

  it('lists unknown types without a dialog', () => {
    expect(resolveObservationMenu({ observation_types: ['gps_track'] })).toEqual([{ kind: null, label: 'gps track', types: ['gps_track'] }]);
    expect(resolveObservationMenu(null)).toEqual([]);
  });
});
