// Linear (midpoint) triangulation: the point closest to a set of rays.
#pragma once
#include <Eigen/Eigenvalues>

#include "core/geometry.h"

namespace pandora {

// smallest eigenvalue of sum(I - w w^T) / n below which rays count as parallel (~0.5 deg rms)
constexpr double kMinParallax = 4e-5;

struct RayAccumulator {
  Mat3 A = Mat3::Zero();
  Vec3 b = Vec3::Zero();
  int n = 0;
  void add(const Vec3& origin, const Vec3& direction) {
    const Mat3 P = Mat3::Identity() - direction * direction.transpose();
    A += P;
    b += P * origin;
    ++n;
  }
  bool solve(Vec3& X, double min_parallax = kMinParallax) const {
    if (n < 2) return false;
    Eigen::SelfAdjointEigenSolver<Mat3> es;
    es.computeDirect(A);
    if (!(es.eigenvalues()(0) >= min_parallax * n)) return false;
    X = es.eigenvectors() *
        (es.eigenvalues().cwiseInverse().asDiagonal() * (es.eigenvectors().transpose() * b));
    return X.allFinite();
  }
};

}  // namespace pandora
