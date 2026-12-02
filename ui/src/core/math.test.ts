import { describe, expect, it } from 'vitest';
import {
  cameraAngles, cross, dot, normalize, poseApply, poseCompose, poseInverse, quatFromAxisAngle, quatFromCameraAngles,
  quatFromColumns, quatMul, quatRotate, sim3Apply, sim3ComposePose, type Pose, type Quat, type Sim3, type Vec3,
} from './math';

const close = (a: readonly number[], b: readonly number[], digits = 9) => a.forEach((v, i) => expect(v).toBeCloseTo(b[i] as number, digits));

describe('vectors and quaternions', () => {
  it('cross / dot / normalize', () => {
    close(cross([1, 0, 0], [0, 1, 0]), [0, 0, 1]);
    expect(dot([1, 2, 3], [4, 5, 6])).toBe(32);
    close(normalize([3, 0, 4]), [0.6, 0, 0.8]);
    close(normalize([0, 0, 0]), [0, 0, 0]);
  });

  it('rotates with [w,x,y,z] quaternions', () => {
    const q = quatFromAxisAngle([0, 0, 1], Math.PI / 2);
    close(q, [Math.SQRT1_2, 0, 0, Math.SQRT1_2]);
    close(quatRotate(q, [1, 0, 0]), [0, 1, 0]);
    // composition: q1*q2 applies q2 first
    const qx = quatFromAxisAngle([1, 0, 0], Math.PI / 2);
    close(quatRotate(quatMul(q, qx), [0, 1, 0]), quatRotate(q, quatRotate(qx, [0, 1, 0])));
  });

  it('builds a quaternion from rotation matrix columns', () => {
    for (const [axis, angle] of [[[1, 2, 3], 0.7], [[0, 0, 1], 3.1], [[1, 0, 0], -2.5], [[0, 1, 0], 2.9]] as [Vec3, number][]) {
      const q = quatFromAxisAngle(axis, angle);
      const back = quatFromColumns(quatRotate(q, [1, 0, 0]), quatRotate(q, [0, 1, 0]), quatRotate(q, [0, 0, 1]));
      const sign = Math.sign(back[0] * q[0] + back[1] * q[1] + back[2] * q[2] + back[3] * q[3]);
      close(back.map((v) => v * sign), q);
    }
  });
});

describe('poses (T_a_b maps b to a)', () => {
  const T: Pose = { t: [1, 2, 3], q: quatFromAxisAngle([0, 0, 1], Math.PI / 2) };

  it('applies p_a = R p_b + t', () => {
    close(poseApply(T, [1, 0, 0]), [1, 3, 3]);
  });

  it('inverse and compose are consistent', () => {
    const p: Vec3 = [0.3, -1.2, 2];
    close(poseApply(poseInverse(T), poseApply(T, p)), p);
    const U: Pose = { t: [-1, 0, 4], q: quatFromAxisAngle([1, 1, 0], 0.4) };
    close(poseApply(poseCompose(T, U), p), poseApply(T, poseApply(U, p)));
  });

  it('similarity acts as p_a = s R p_b + t', () => {
    const S: Sim3 = { ...T, s: 2 };
    close(sim3Apply(S, [1, 0, 0]), [1, 4, 3]);
  });

  it('T_world_frame = S_world_trail ∘ T_trail_frame as R = R_wt R_tf, t = s R_wt t_tf + t_wt', () => {
    const S: Sim3 = { t: [10, 0, 0], q: quatFromAxisAngle([0, 0, 1], Math.PI / 2), s: 3 };
    const Ttf: Pose = { t: [1, 0, 0], q: quatFromAxisAngle([0, 0, 1], Math.PI / 2) };
    const Twf = sim3ComposePose(S, Ttf);
    close(Twf.t, [10, 3, 0]);
    close(quatRotate(Twf.q, [1, 0, 0]), [-1, 0, 0]);
  });
});

describe('camera orientation angles (README §1)', () => {
  it('level camera heading along +X has yaw = pitch = roll = 0', () => {
    const q = quatFromCameraAngles(0);
    close(quatRotate(q, [0, 0, 1]), [1, 0, 0]); // forward
    close(quatRotate(q, [0, 1, 0]), [0, 0, -1]); // camera y is down
    close(quatRotate(q, [1, 0, 0]), [0, -1, 0]); // right
    const a = cameraAngles(q);
    close([a.yaw, a.pitch, a.roll], [0, 0, 0]);
  });

  it('yaw is CCW from +X, pitch up is positive, right side down is positive roll', () => {
    expect(cameraAngles(quatFromCameraAngles(Math.PI / 2)).yaw).toBeCloseTo(Math.PI / 2);
    const up = quatFromCameraAngles(0, 0.3, 0);
    expect(quatRotate(up, [0, 0, 1])[2]).toBeCloseTo(Math.sin(0.3));
    const rolled = quatFromCameraAngles(0, 0, 0.2);
    expect(quatRotate(rolled, [1, 0, 0])[2]).toBeLessThan(0); // right side points down
    expect(cameraAngles(rolled).roll).toBeCloseTo(0.2);
  });

  it('round-trips yaw / pitch / roll', () => {
    for (const [yaw, pitch, roll] of [[0.4, 0.2, -0.1], [-2.8, -0.5, 0.3], [3.0, 1.0, 1.2]] as const) {
      const a = cameraAngles(quatFromCameraAngles(yaw, pitch, roll));
      close([a.yaw, a.pitch, a.roll], [yaw, pitch, roll]);
    }
  });

  it('accepts an explicit quaternion', () => {
    // 180° about the axis (x+z)/√2 maps camera z to world x and camera y to world -y (not level).
    const q: Quat = [0, Math.SQRT1_2, 0, Math.SQRT1_2];
    const a = cameraAngles(q);
    expect(a.yaw).toBeCloseTo(0);
    expect(a.pitch).toBeCloseTo(0);
    expect(Math.abs(a.roll)).toBeCloseTo(Math.PI / 2);
  });
});
