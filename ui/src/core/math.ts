// Small vector / quaternion / pose toolbox. Conventions follow contracts/README.md §1:
// pose JSON {t:[x,y,z], q:[w,x,y,z]}, T_a_b maps b -> a, similarity p_a = s·R·p_b + t.

export type Vec3 = [number, number, number];
/** Quaternion as [w, x, y, z]. */
export type Quat = [number, number, number, number];
export interface Pose {
  t: Vec3;
  q: Quat;
}
export interface Sim3 extends Pose {
  s: number;
}

export const IDENTITY_QUAT: Quat = [1, 0, 0, 0];
export const IDENTITY_POSE: Pose = { t: [0, 0, 0], q: [1, 0, 0, 0] };

export const add = (a: Vec3, b: Vec3): Vec3 => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
export const sub = (a: Vec3, b: Vec3): Vec3 => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
export const scale = (a: Vec3, s: number): Vec3 => [a[0] * s, a[1] * s, a[2] * s];
export const dot = (a: Vec3, b: Vec3): number => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
export const cross = (a: Vec3, b: Vec3): Vec3 => [
  a[1] * b[2] - a[2] * b[1],
  a[2] * b[0] - a[0] * b[2],
  a[0] * b[1] - a[1] * b[0],
];
export const norm = (a: Vec3): number => Math.hypot(a[0], a[1], a[2]);
export function normalize(a: Vec3): Vec3 {
  const n = norm(a);
  return n > 0 ? [a[0] / n, a[1] / n, a[2] / n] : [0, 0, 0];
}
export const distance = (a: Vec3, b: Vec3): number => norm(sub(a, b));

export function quatNormalize(q: Quat): Quat {
  const n = Math.hypot(q[0], q[1], q[2], q[3]);
  return n > 0 ? [q[0] / n, q[1] / n, q[2] / n, q[3] / n] : [1, 0, 0, 0];
}
export const quatConj = (q: Quat): Quat => [q[0], -q[1], -q[2], -q[3]];
export function quatMul(a: Quat, b: Quat): Quat {
  const [aw, ax, ay, az] = a;
  const [bw, bx, by, bz] = b;
  return [
    aw * bw - ax * bx - ay * by - az * bz,
    aw * bx + ax * bw + ay * bz - az * by,
    aw * by - ax * bz + ay * bw + az * bx,
    aw * bz + ax * by - ay * bx + az * bw,
  ];
}
export function quatRotate(q: Quat, v: Vec3): Vec3 {
  const [w, x, y, z] = q;
  const u: Vec3 = [x, y, z];
  const t = scale(cross(u, v), 2);
  return add(add(v, scale(t, w)), cross(u, t));
}
export function quatFromAxisAngle(axis: Vec3, angle: number): Quat {
  const a = normalize(axis);
  const s = Math.sin(angle / 2);
  return [Math.cos(angle / 2), a[0] * s, a[1] * s, a[2] * s];
}
/** Quaternion of the rotation whose matrix has the given columns (must be orthonormal, right-handed). */
export function quatFromColumns(cx: Vec3, cy: Vec3, cz: Vec3): Quat {
  const m00 = cx[0], m10 = cx[1], m20 = cx[2];
  const m01 = cy[0], m11 = cy[1], m21 = cy[2];
  const m02 = cz[0], m12 = cz[1], m22 = cz[2];
  const trace = m00 + m11 + m22;
  let q: Quat;
  if (trace > 0) {
    const s = Math.sqrt(trace + 1) * 2;
    q = [s / 4, (m21 - m12) / s, (m02 - m20) / s, (m10 - m01) / s];
  } else if (m00 > m11 && m00 > m22) {
    const s = Math.sqrt(1 + m00 - m11 - m22) * 2;
    q = [(m21 - m12) / s, s / 4, (m01 + m10) / s, (m02 + m20) / s];
  } else if (m11 > m22) {
    const s = Math.sqrt(1 + m11 - m00 - m22) * 2;
    q = [(m02 - m20) / s, (m01 + m10) / s, s / 4, (m12 + m21) / s];
  } else {
    const s = Math.sqrt(1 + m22 - m00 - m11) * 2;
    q = [(m10 - m01) / s, (m02 + m20) / s, (m12 + m21) / s, s / 4];
  }
  return quatNormalize(q);
}

/** p_a = R·p_b + t */
export const poseApply = (T: Pose, p: Vec3): Vec3 => add(quatRotate(T.q, p), T.t);
export function poseInverse(T: Pose): Pose {
  const qi = quatConj(T.q);
  return { q: qi, t: scale(quatRotate(qi, T.t), -1) };
}
/** T_a_c = T_a_b ∘ T_b_c */
export function poseCompose(a: Pose, b: Pose): Pose {
  return { q: quatNormalize(quatMul(a.q, b.q)), t: poseApply(a, b.t) };
}
/** p_a = s·R·p_b + t */
export const sim3Apply = (S: Sim3, p: Vec3): Vec3 => add(scale(quatRotate(S.q, p), S.s), S.t);
/** T_world_frame = S_world_trail ∘ T_trail_frame, reported as a rigid pose (README §1). */
export function sim3ComposePose(S: Sim3, T: Pose): Pose {
  return { q: quatNormalize(quatMul(S.q, T.q)), t: sim3Apply(S, T.t) };
}

export interface CameraAngles {
  yaw: number;
  pitch: number;
  roll: number;
}
/**
 * Orientation angles of a camera with rotation q = R_world_camera (README §1):
 * f, r, d are the camera z, x, y axes expressed in world.
 */
export function cameraAngles(q: Quat): CameraAngles {
  const f = quatRotate(q, [0, 0, 1]);
  const r = quatRotate(q, [1, 0, 0]);
  const d = quatRotate(q, [0, 1, 0]);
  return {
    yaw: Math.atan2(f[1], f[0]),
    pitch: Math.asin(Math.max(-1, Math.min(1, f[2]))),
    roll: Math.atan2(-r[2], -d[2]),
  };
}
/** R_world_camera for a camera with the given yaw / pitch / roll (inverse of cameraAngles). */
export function quatFromCameraAngles(yaw: number, pitch = 0, roll = 0): Quat {
  // Level camera looking along the heading: f = (cos yaw, sin yaw, 0), d = (0,0,-1), r = d × f.
  const f: Vec3 = [Math.cos(yaw), Math.sin(yaw), 0];
  const d: Vec3 = [0, 0, -1];
  const r = cross(d, f);
  const level = quatFromColumns(r, d, f);
  // A positive rotation about camera x tips the forward axis towards -y (up); roll is about forward.
  const qPitch = quatFromAxisAngle([1, 0, 0], pitch);
  const qRoll = quatFromAxisAngle([0, 0, 1], roll);
  return quatNormalize(quatMul(quatMul(level, qPitch), qRoll));
}
