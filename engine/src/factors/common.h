// Shared helpers for factor translation units.
#pragma once
#include "core/factor.h"

namespace pandora {

inline double scalarValue(double v) { return v; }
template <class T, int N>
double scalarValue(const g2o::ceres::Jet<T, N>& v) {
  return scalarValue(v.a);
}

// Norm that stays differentiable at zero.
template <class T>
T safeNorm(const Vec3T<T>& v) {
  using std::sqrt;
  return sqrt(v.squaredNorm() + T(1e-24));
}

template <class T>
Vec3T<T> constVec(const Vec3& v) {
  return Vec3T<T>(T(v.x()), T(v.y()), T(v.z()));
}

inline Vec3 blockVec3(const ParamBlock* b, int offset) {
  double buf[16];
  b->getAmbient(buf);
  return Vec3(buf[offset], buf[offset + 1], buf[offset + 2]);
}

}  // namespace pandora
