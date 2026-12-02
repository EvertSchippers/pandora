import { describe, expect, it } from 'vitest';
import {
  buildGeometry, defaultGeometryForm, genericToolFromCapability, getRegisteredAnnotationTool, registerAnnotationTool,
  resolveAnnotationTools, sampleLineByViewAngle, type ReprojectContext,
} from './annotation-tools';
import type { AnnotationTypeCapability } from './api-types';
import { createCameraModel } from './camera-models';
import { norm, sub, type Vec3 } from './math';

const CAPS: AnnotationTypeCapability[] = [
  { type: 'point_feature', pixel_count: 1, geometry_fields: ['offset'] },
  { type: 'edge_line', pixel_count: 2, geometry_fields: ['point', 'direction'] },
  { type: 'cylinder_silhouette', pixel_count: 2, geometry_fields: ['origin', 'axis', 'radius'] },
];

// Camera at the object origin + (0,0,-5), looking along +z of the object frame.
const pinhole = createCameraModel('pinhole', { cx: 500, cy: 500, f: 500 }, 1000, 1000)!;
const ctx: ReprojectContext = { model: pinhole, toCamera: (p) => [p[0], p[1], p[2] + 5], cameraInObject: [0, 0, -5] };

describe('tool registry', () => {
  it('offers the tools announced by the server, in server order', () => {
    const tools = resolveAnnotationTools({ annotation_types: [...CAPS].reverse() });
    expect(tools.map((t) => t.type)).toEqual(['cylinder_silhouette', 'edge_line', 'point_feature']);
    expect(tools.map((t) => t.pixelCount)).toEqual([2, 2, 1]);
    expect(resolveAnnotationTools(null)).toEqual([]);
  });

  it('gives an unknown server type a generic, usable definition', () => {
    const cap = { type: 'plane_patch', pixel_count: 3, geometry_fields: ['normal', 'distance'] };
    const [tool] = resolveAnnotationTools({ annotation_types: [cap] });
    expect(tool).toMatchObject({ type: 'plane_patch', label: 'Plane patch', pixelCount: 3 });
    expect(tool!.clickHints).toHaveLength(3);
    expect(tool!.geometryFields.map((f) => [f.name, f.kind])).toEqual([['normal', 'vec3'], ['distance', 'scalar']]);
    expect(genericToolFromCapability({ type: 'x', pixel_count: 0, geometry_fields: [] }).pixelCount).toBe(1);
  });

  it('a fourth type needs only one registration', () => {
    registerAnnotationTool({ type: 'test_corner', label: 'Corner', description: '', pixelCount: 3, clickHints: ['a', 'b', 'c'], geometryFields: [] });
    const tools = resolveAnnotationTools({ annotation_types: [...CAPS, { type: 'test_corner', pixel_count: 3, geometry_fields: [] }] });
    expect(tools.at(-1)?.label).toBe('Corner');
  });
});

describe('geometry form', () => {
  const cylinder = getRegisteredAnnotationTool('cylinder_silhouette')!;

  it('starts from defaults or from an existing geometry', () => {
    expect(defaultGeometryForm(cylinder)).toEqual({ origin: ['0', '0', '0'], axis: ['0', '0', '1'], radius: ['0.1'] });
    expect(defaultGeometryForm(cylinder, { origin: [1, 2, 3], axis: [1, 0, 0], radius: 0.5 }).radius).toEqual(['0.5']);
  });

  it('builds wire geometry in metres', () => {
    const result = buildGeometry(cylinder, { origin: ['1', '2,5', '-3'], axis: ['0', '0', '2'], radius: ['0.25'] });
    expect(result).toEqual({ ok: true, geometry: { origin: [1, 2.5, -3], axis: [0, 0, 2], radius: 0.25 } });
  });

  it('reports invalid fields', () => {
    const result = buildGeometry(cylinder, { origin: ['1', '', '3'], axis: ['0', '0', '0'], radius: ['0'] });
    expect(result).toEqual({ ok: false, errors: { origin: 'Enter a number', axis: 'Must not be zero', radius: 'Must be greater than 0' } });
  });
});

describe('reprojection of the built-in types', () => {
  it('point: the pixel of the offset', () => {
    const lines = getRegisteredAnnotationTool('point_feature')!.reproject!({ offset: [1, -1, 0] }, ctx);
    expect(lines).toHaveLength(1);
    expect(lines[0]![0]![0]).toBeCloseTo(600);
    expect(lines[0]![0]![1]).toBeCloseTo(400);
    expect(getRegisteredAnnotationTool('point_feature')!.reproject!({ offset: [0, 0, -10] }, ctx)).toEqual([]);
  });

  it('edge line: a polyline along the image of the line', () => {
    const lines = getRegisteredAnnotationTool('edge_line')!.reproject!({ point: [1, 0, 0], direction: [0, 1, 0] }, ctx);
    expect(lines).toHaveLength(1);
    for (const p of lines[0]!) expect(p[0]).toBeCloseTo(600); // a vertical line at x = 1 m, 5 m away
    const vs = lines[0]!.map((p) => p[1]);
    expect(Math.min(...vs)).toBeLessThan(0);
    expect(Math.max(...vs)).toBeGreaterThan(1000);
  });

  it('cylinder: two silhouette lines, tangent to the cylinder', () => {
    const lines = getRegisteredAnnotationTool('cylinder_silhouette')!.reproject!({ origin: [0, 0, 0], axis: [0, 1, 0], radius: 1 }, ctx);
    expect(lines).toHaveLength(2);
    // Tangent direction from a camera 5 m away from a 1 m cylinder: tan = 1/sqrt(24).
    const expected = 500 / Math.sqrt(24);
    const us = lines.map((line) => line[0]![0]).sort((a, b) => a - b);
    expect(us[0]).toBeCloseTo(500 - expected, 4);
    expect(us[1]).toBeCloseTo(500 + expected, 4);
    // Inside the cylinder there is no silhouette.
    expect(getRegisteredAnnotationTool('cylinder_silhouette')!.reproject!({ origin: [0, 0, -5], axis: [0, 1, 0], radius: 1 }, ctx)).toEqual([]);
  });

  it('samples a line evenly in viewing angle around the nearest point', () => {
    const eye: Vec3 = [0, 0, 0];
    const points = sampleLineByViewAngle([3, -7, 4], [0, 2, 0], eye, 10, 80);
    expect(points).toHaveLength(17);
    const middle = points[8]!;
    expect(middle[1]).toBeCloseTo(0); // foot of the perpendicular
    expect(norm(sub(middle, eye))).toBeCloseTo(5);
    expect(sampleLineByViewAngle([0, 0, 0], [0, 0, 0], eye)).toEqual([]);
  });

  it('scene shapes are in the object frame', () => {
    expect(getRegisteredAnnotationTool('point_feature')!.sceneShape!({ offset: [1, 2, 3] })).toEqual({ kind: 'point', position: [1, 2, 3] });
    expect(getRegisteredAnnotationTool('edge_line')!.sceneShape!({ point: [0, 0, 0], direction: [0, 0, 4] })).toEqual({ kind: 'segment', a: [0, 0, -1.5], b: [0, 0, 1.5] });
    expect(getRegisteredAnnotationTool('cylinder_silhouette')!.sceneShape!({ origin: [0, 0, 0], axis: [2, 0, 0], radius: 0.2 })).toMatchObject({ kind: 'cylinder', radius: 0.2 });
    expect(getRegisteredAnnotationTool('edge_line')!.sceneShape!({ point: [0, 0, 0] })).toBeNull();
  });
});
