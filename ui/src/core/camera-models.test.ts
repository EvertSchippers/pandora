import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import type { Pixel } from './api-types';
import { createCameraModel, getCameraModelDef, projectPolyline } from './camera-models';
import type { Vec3 } from './math';

const close = (a: readonly number[], b: readonly number[], digits = 9) => a.forEach((v, i) => expect(v).toBeCloseTo(b[i] as number, digits));

interface Case {
  pixel: Pixel;
  bearing: Vec3;
}

describe('equirect_360 (README §1 formulas)', () => {
  const W = 4000;
  const H = 2000;
  const model = createCameraModel('equirect_360', {}, W, H)!;
  // lon = (u/W − 0.5)·2π, lat = (0.5 − v/H)·π, bearing = (cos lat·sin lon, −sin lat, cos lat·cos lon)
  const cases: Case[] = [
    { pixel: [2000, 1000], bearing: [0, 0, 1] }, // centre looks forward
    { pixel: [3000, 1000], bearing: [1, 0, 0] }, // lon = +90° is to the right
    { pixel: [1000, 1000], bearing: [-1, 0, 0] },
    { pixel: [2000, 0], bearing: [0, -1, 0] }, // top row looks up (camera y is down)
    { pixel: [2000, 2000], bearing: [0, 1, 0] },
    { pixel: [2500, 500], bearing: [Math.cos(Math.PI / 4) * Math.sin(Math.PI / 4), -Math.sin(Math.PI / 4), Math.cos(Math.PI / 4) * Math.cos(Math.PI / 4)] },
    { pixel: [0, 1000], bearing: [0, 0, -1] }, // left edge looks backwards
  ];

  it.each(cases)('unprojects $pixel', ({ pixel, bearing }) => {
    close(model.unproject(pixel), bearing);
  });

  it('projects bearings back to the pixel (any length)', () => {
    for (const { pixel, bearing } of cases.slice(0, 6)) {
      if (Math.abs(bearing[1]) === 1) continue; // poles: u is undefined
      close(model.project([bearing[0] * 7, bearing[1] * 7, bearing[2] * 7])!, pixel, 6);
    }
  });

  it('round-trips sub-pixel positions', () => {
    for (const pixel of [[12.25, 34.5], [3999.75, 1999.5], [1234.567, 890.123]] as Pixel[]) {
      close(model.project(model.unproject(pixel))!, pixel, 6);
    }
  });

  it('has no parameters', () => {
    expect(getCameraModelDef('equirect_360')?.paramNames).toEqual([]);
  });
});

describe('pinhole (README §1 formulas)', () => {
  const params = { cx: 960, cy: 540, f: 1000 };
  const model = createCameraModel('pinhole', params, 1920, 1080)!;

  it('unprojects to normalize((u−cx)/f, (v−cy)/f, 1)', () => {
    close(model.unproject([960, 540]), [0, 0, 1]);
    const n = Math.hypot(1, 0.5, 1);
    close(model.unproject([1960, 1040]), [1 / n, 0.5 / n, 1 / n]);
    const m = Math.hypot(-0.96, -0.54, 1);
    close(model.unproject([0, 0]), [-0.96 / m, -0.54 / m, 1 / m]);
  });

  it('projects with u = f·x/z + cx, valid only for z > 0', () => {
    close(model.project([1, 0.5, 1])!, [1960, 1040]);
    close(model.project([0.2, -0.1, 2])!, [1060, 490]);
    expect(model.project([0, 0, 0])).toBeNull();
    expect(model.project([1, 1, -1])).toBeNull();
  });

  it('declares cx, cy, f', () => {
    expect(getCameraModelDef('pinhole')?.paramNames).toEqual(['cx', 'cy', 'f']);
  });
});

describe('createCameraModel', () => {
  it('returns null for unknown models or sizes', () => {
    expect(createCameraModel('fisheye_9000', {}, 100, 100)).toBeNull();
    expect(createCameraModel('pinhole', {}, 0, 0)).toBeNull();
  });
});

describe('projectPolyline', () => {
  it('splits at the equirect seam and where points are invisible', () => {
    const eq = createCameraModel('equirect_360', {}, 360, 180)!;
    // A horizontal ring crossing the back of the camera (lon ±180°).
    const ring: Vec3[] = [160, 170, 179, -179, -170, -160].map((deg) => [Math.sin((deg * Math.PI) / 180), 0, Math.cos((deg * Math.PI) / 180)]);
    const pieces = projectPolyline(ring, eq);
    expect(pieces).toHaveLength(2);
    expect(pieces[0]!.at(-1)![0]).toBeCloseTo(359);
    expect(pieces[1]![0]![0]).toBeCloseTo(1);

    const pin = createCameraModel('pinhole', { cx: 50, cy: 50, f: 50 }, 100, 100)!;
    const line: Vec3[] = [[0, 0, 2], [0, 0, 1], [0, 0, -1], [0.1, 0, 1], [0.2, 0, 1]];
    expect(projectPolyline(line, pin).map((p) => p.length)).toEqual([2, 2]);
  });
});

// Shared numeric fixtures (owned by the contracts; may not exist yet in a fresh checkout).
const fixtureDir = resolve(process.cwd(), '../contracts/fixtures/camera_models');
const fixtureFiles = existsSync(fixtureDir) ? readdirSync(fixtureDir).filter((f) => f.endsWith('.json')) : [];

describe.skipIf(fixtureFiles.length === 0)('contracts/fixtures/camera_models', () => {
  it.each(fixtureFiles)('%s', (file) => {
    const fixture = JSON.parse(readFileSync(resolve(fixtureDir, file), 'utf8')) as {
      model: string;
      params: Record<string, number>;
      width: number;
      height: number;
      cases: Case[];
    };
    const model = createCameraModel(fixture.model, fixture.params, fixture.width, fixture.height);
    expect(model, `camera model ${fixture.model} is not implemented`).not.toBeNull();
    expect(fixture.cases.length).toBeGreaterThan(0);
    for (const { pixel, bearing } of fixture.cases) {
      close(model!.unproject(pixel), bearing, 6);
      const projected = model!.project(bearing);
      // At the equirect poles and seam the pixel is not unique; compare bearings instead.
      if (projected) close(model!.unproject(projected), bearing, 6);
      else expect(fixture.model).toBe('pinhole');
    }
  });
});
