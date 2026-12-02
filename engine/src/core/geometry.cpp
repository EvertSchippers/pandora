#include "core/geometry.h"

#include <Eigen/SVD>

namespace pandora {

bool umeyama(const std::vector<Vec3>& src, const std::vector<Vec3>& dst, bool with_scale,
             Sim3& out) {
  const size_t n = src.size();
  if (n < 3 || dst.size() != n) return false;
  Vec3 ms = Vec3::Zero(), md = Vec3::Zero();
  for (size_t i = 0; i < n; ++i) {
    ms += src[i];
    md += dst[i];
  }
  ms /= double(n);
  md /= double(n);
  Mat3 C = Mat3::Zero();
  double var_s = 0;
  for (size_t i = 0; i < n; ++i) {
    C += (dst[i] - md) * (src[i] - ms).transpose();
    var_s += (src[i] - ms).squaredNorm();
  }
  C /= double(n);
  var_s /= double(n);
  if (var_s < 1e-18) return false;
  Eigen::JacobiSVD<Mat3> svd(C, Eigen::ComputeFullU | Eigen::ComputeFullV);
  const Vec3 sv = svd.singularValues();
  // collinear (or coincident) points leave the rotation about the line undetermined
  if (sv(1) < 1e-6 * sv(0) || sv(0) < 1e-18) return false;
  Mat3 D = Mat3::Identity();
  if ((svd.matrixU() * svd.matrixV().transpose()).determinant() < 0) D(2, 2) = -1;
  out.R = svd.matrixU() * D * svd.matrixV().transpose();
  out.s = with_scale ? (sv(0) * D(0, 0) + sv(1) * D(1, 1) + sv(2) * D(2, 2)) / var_s : 1.0;
  if (!(out.s > 0) || !std::isfinite(out.s)) return false;
  out.t = md - out.s * (out.R * ms);
  return true;
}

}  // namespace pandora
