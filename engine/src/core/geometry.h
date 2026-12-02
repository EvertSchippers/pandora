// Geometry conventions of contracts/README.md §1, as scalar-generic (double / Jet) helpers.
//
//   T_a_b maps b -> a.  Pose JSON {"t":[x,y,z],"q":[w,x,y,z]}; similarity adds "s":
//   p_a = s * R * p_b + t.
//   World: right-handed, Z up.  Camera: x right, y down, z forward.
#pragma once
#include <Eigen/Core>
#include <Eigen/Geometry>
#include <cmath>
#include <vector>

namespace pandora {

using Vec3 = Eigen::Vector3d;
using Mat3 = Eigen::Matrix3d;
using Quat = Eigen::Quaterniond;

template <class T>
using Vec3T = Eigen::Matrix<T, 3, 1>;
template <class T>
using Mat3T = Eigen::Matrix<T, 3, 3>;

struct Pose {  // rigid T_a_b
  Mat3 R = Mat3::Identity();
  Vec3 t = Vec3::Zero();
  Vec3 operator*(const Vec3& p) const { return R * p + t; }
  Pose operator*(const Pose& o) const { return {R * o.R, R * o.t + t}; }
  Pose inverse() const { return {R.transpose(), -(R.transpose() * t)}; }
  Quat q() const { return Quat(R).normalized(); }
};

struct Sim3 {  // similarity S_a_b: p_a = s R p_b + t
  Mat3 R = Mat3::Identity();
  Vec3 t = Vec3::Zero();
  double s = 1.0;
  Vec3 operator*(const Vec3& p) const { return s * (R * p) + t; }
  Sim3 operator*(const Sim3& o) const { return {R * o.R, s * (R * o.t) + t, s * o.s}; }
  Sim3 inverse() const {
    Mat3 Rt = R.transpose();
    return {Rt, -(Rt * t) / s, 1.0 / s};
  }
  // S_world_trail ∘ T_trail_frame reported as a rigid pose (contract §1).
  Pose compose(const Pose& p) const { return {R * p.R, s * (R * p.t) + t}; }
};

// Rotation matrix from a quaternion given as [w,x,y,z] (not assumed normalised: the result is
// the rotation of the normalised quaternion, which keeps autodiff over the ambient 4-vector
// well defined).
template <class T>
Mat3T<T> rotationFromQuat(const T* q) {
  const T w = q[0], x = q[1], y = q[2], z = q[3];
  const T n = w * w + x * x + y * y + z * z;
  const T s = T(2.0) / n;
  Mat3T<T> R;
  R(0, 0) = T(1.0) - s * (y * y + z * z);
  R(0, 1) = s * (x * y - w * z);
  R(0, 2) = s * (x * z + w * y);
  R(1, 0) = s * (x * y + w * z);
  R(1, 1) = T(1.0) - s * (x * x + z * z);
  R(1, 2) = s * (y * z - w * x);
  R(2, 0) = s * (x * z - w * y);
  R(2, 1) = s * (y * z + w * x);
  R(2, 2) = T(1.0) - s * (x * x + y * y);
  return R;
}

template <class T>
Vec3T<T> vec3(const T* p) {
  return Vec3T<T>(p[0], p[1], p[2]);
}

// World pose of a camera frame from the ambient parameters of its trail (q[4], t[3], s) and its
// frame-in-trail pose (q[4], t[3]):  R = R_wt R_tf,  c = s R_wt t_tf + t_wt.
template <class T>
struct WorldPoseT {
  Mat3T<T> R;  // R_world_frame
  Vec3T<T> c;  // camera centre in world
  WorldPoseT(const T* trail, const T* frame) {
    const Mat3T<T> Rwt = rotationFromQuat(trail);
    R = Rwt * rotationFromQuat(frame);
    c = trail[7] * (Rwt * vec3(frame + 4)) + vec3(trail + 4);
  }
  // world point -> camera frame
  Vec3T<T> toCamera(const Vec3T<T>& p_world) const { return R.transpose() * (p_world - c); }
};

// Rigid object pose (q[4], t[3]) applied to a point in the object frame.
template <class T>
Vec3T<T> transformPoint(const T* pose, const Vec3T<T>& p) {
  return rotationFromQuat(pose) * p + vec3(pose + 4);
}

// Orientation angles (contract §1) with f, r, d the camera z, x, y axes in world.
template <class T>
T yawOf(const Mat3T<T>& R) {
  using std::atan2;
  return atan2(R(1, 2), R(0, 2));
}
template <class T>
T pitchOf(const Mat3T<T>& R) {
  using std::asin;
  T fz = R(2, 2);
  if (fz > T(1.0 - 1e-12)) fz = T(1.0 - 1e-12);
  if (fz < T(-1.0 + 1e-12)) fz = T(-1.0 + 1e-12);
  return asin(fz);
}
template <class T>
T rollOf(const Mat3T<T>& R) {
  using std::atan2;
  return atan2(-R(2, 0), -R(2, 1));
}

// Wrap an angle difference to (-pi, pi] without disturbing derivatives.
template <class T>
T wrapAngle(T a) {
  const double two_pi = 2.0 * M_PI;
  while (a > T(M_PI)) a -= T(two_pi);
  while (a < T(-M_PI)) a += T(two_pi);
  return a;
}

// R_world_frame from yaw, pitch, roll (inverse of yawOf/pitchOf/rollOf).
inline Mat3 rotationFromYawPitchRoll(double yaw, double pitch, double roll) {
  // forward axis
  Vec3 f(std::cos(pitch) * std::cos(yaw), std::cos(pitch) * std::sin(yaw), std::sin(pitch));
  // level right axis for this heading (roll = 0): horizontal, to the right of forward
  Vec3 r0(std::sin(yaw), -std::cos(yaw), 0.0);
  Vec3 d0 = f.cross(r0);  // camera y (down) for roll = 0
  // positive roll: right side down -> rotate (r, d) about f
  Vec3 r = std::cos(roll) * r0 + std::sin(roll) * d0;
  Vec3 d = f.cross(r);
  Mat3 R;
  R.col(0) = r;
  R.col(1) = d;
  R.col(2) = f;
  return R;
}

inline Mat3 expSO3(const Vec3& w) {
  const double th = w.norm();
  if (th < 1e-12) {
    Mat3 W;
    W << 0, -w.z(), w.y(), w.z(), 0, -w.x(), -w.y(), w.x(), 0;
    return Mat3::Identity() + W;
  }
  return Eigen::AngleAxisd(th, w / th).toRotationMatrix();
}

inline Vec3 logSO3(const Mat3& R) {
  Eigen::AngleAxisd aa(R);
  double a = aa.angle();
  if (a > M_PI) a -= 2.0 * M_PI;
  return aa.axis() * a;
}

// Two unit vectors spanning the plane orthogonal to n (deterministic).
inline void tangentBasis(const Vec3& n, Vec3& e1, Vec3& e2) {
  Vec3 a = std::abs(n.x()) < 0.7 ? Vec3::UnitX() : Vec3::UnitY();
  e1 = (a - n * n.dot(a)).normalized();
  e2 = n.cross(e1).normalized();
}

inline double angleBetween(const Vec3& a, const Vec3& b) {
  return std::atan2(a.cross(b).norm(), a.dot(b));
}

// Least-squares similarity (Umeyama) dst ≈ s R src + t. Returns false when the configuration
// is degenerate (fewer than 3 points or collinear).
bool umeyama(const std::vector<Vec3>& src, const std::vector<Vec3>& dst, bool with_scale,
             Sim3& out);

}  // namespace pandora
