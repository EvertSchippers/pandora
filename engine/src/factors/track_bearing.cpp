#include "factors/track_bearing.h"

#include "core/factor.h"

namespace pandora {

TrackBearingEdge::TrackBearingEdge(FrameVertex* frame, LandmarkVertex* landmark,
                                   const Vec3& bearing, double sigma) {
  setVertex(0, frame);
  setVertex(1, landmark);
  setMeasurement(bearing);
  setInformation(Mat3::Identity() / (sigma * sigma));
}

void TrackBearingEdge::computeError() {
  const FrameState& f = static_cast<const FrameVertex*>(_vertices[0])->estimate();
  const Vec3& X = static_cast<const LandmarkVertex*>(_vertices[1])->estimate();
  const Vec3 p = f.R.transpose() * (X - f.t);
  _error = p / std::max(p.norm(), 1e-12) - _measurement;
}

void TrackBearingEdge::linearizeOplus() {
  const FrameState& f = static_cast<const FrameVertex*>(_vertices[0])->estimate();
  const Vec3& X = static_cast<const LandmarkVertex*>(_vertices[1])->estimate();
  const Vec3 pw = X - f.t;
  const Vec3 p = f.R.transpose() * pw;
  const double n = std::max(p.norm(), 1e-12);
  const Vec3 d = p / n;
  // d(normalize(p))/dp * R^T
  const Mat3 A = ((Mat3::Identity() - d * d.transpose()) / n) * f.R.transpose();
  Mat3 pwx;
  pwx << 0, -pw.z(), pw.y(), pw.z(), 0, -pw.x(), -pw.y(), pw.x(), 0;
  // frame: R <- Exp(w) R, t <- t + v  =>  p' = p + R^T [pw]x w - R^T v
  _jacobianOplusXi.leftCols<3>() = A * pwx;
  _jacobianOplusXi.rightCols<3>() = -A;
  _jacobianOplusXj = A;
}

namespace {
FactorInfo trackBearingInfo() {
  FactorInfo i;
  i.description = "angular reprojection error of a track landmark (one per tracks.bin record)";
  i.residual_dim = 3;
  i.robust_default = true;
  i.implicit = true;
  return i;
}
PANDORA_REGISTER_IMPLICIT_FACTOR("track_bearing", trackBearingInfo());
}  // namespace

}  // namespace pandora
