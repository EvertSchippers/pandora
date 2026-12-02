// track_bearing: implicit factor, one per record of the tracks file.
// Residual: chord between the predicted and the observed unit bearing of a landmark,
//   e = normalize(R_tf^T (X - t_tf)) - b,   information = I / sigma^2.
// Analytic Jacobians: this edge dominates the run time.
#pragma once
#include <g2o/core/base_binary_edge.h>

#include "core/vertices.h"

namespace pandora {

class TrackBearingEdge final
    : public g2o::BaseBinaryEdge<3, Vec3, FrameVertex, LandmarkVertex> {
 public:
  TrackBearingEdge(FrameVertex* frame, LandmarkVertex* landmark, const Vec3& bearing, double sigma);
  void computeError() override;
  void linearizeOplus() override;
  using g2o::BaseBinaryEdge<3, Vec3, FrameVertex, LandmarkVertex>::linearizeOplus;
  // Jacobians of the last linearisation (tests)
  Eigen::Matrix<double, 3, 6> frameJacobian() const { return _jacobianOplusXi; }
  Mat3 landmarkJacobian() const { return _jacobianOplusXj; }
  bool read(std::istream&) override { return false; }
  bool write(std::ostream&) const override { return false; }
  EIGEN_MAKE_ALIGNED_OPERATOR_NEW
};

}  // namespace pandora
