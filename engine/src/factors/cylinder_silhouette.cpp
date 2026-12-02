// cylinder_silhouette: an infinite cylinder of an object (axis origin + axis direction + radius
// in the object frame) whose silhouette edge is sighted as two bearings.
//
// Constraint: the viewing plane through the camera centre and the two observed bearings must be
// tangent to the cylinder. Equivalently, both observed bearings must lie in one of the two
// planes through the camera centre that are tangent to the predicted cylinder.
//
// In the camera frame let a be the unit axis, o the axis point closest to the camera centre,
// h = |o|, u = o/h, v = a × u. A plane through the camera centre is parallel to the axis and at
// distance rho from it iff its unit normal is
//
//     m± = cos(phi) u ± sin(phi) v,   cos(phi) = rho / h
//
// (m·a = 0 and m·o = rho). The residual uses the tangent plane nearer to the observation:
//
//     r = [ m·b_start, m·b_end ] / sigma
//
// i.e. the sine of the angular distance of each observed bearing from the predicted silhouette
// edge; sigma is the angular accuracy (rad) of each clicked point. When the camera is inside
// the cylinder (h <= rho) no tangent plane exists and phi is clamped to 0.
#include "factors/common.h"

namespace pandora {
namespace {

class CylinderSilhouetteFactor final : public AutoDiffFactor<CylinderSilhouetteFactor, 2, 29> {
 public:
  static FactorInfo info() {
    FactorInfo i;
    i.description = "two observed bearings on a silhouette edge of a cylinder of an object";
    i.fields = {{"frame", "frame", "frame id"},
                {"feature", "feature", "id of a cylinder_silhouette feature"},
                {"bearing_start", "bearing", "observed unit bearing of one point on the silhouette"},
                {"bearing_end", "bearing", "observed unit bearing of another point on the same silhouette edge"},
                {"sigma", "positive", "angular standard deviation of each bearing (rad)"}};
    i.residual_dim = 2;
    i.robust_default = true;
    return i;
  }

  CylinderSilhouetteFactor(const nlohmann::json& j, BuildContext& ctx)
      : frame_(ctx.frame(fieldString(j, "frame"))),
        feature_(ctx.feature(fieldString(j, "feature"), "cylinder_silhouette")),
        b0_(fieldBearing(j, "bearing_start")),
        b1_(fieldBearing(j, "bearing_end")),
        sigma_(fieldPositive(j, "sigma")) {
    if (b0_.cross(b1_).norm() < 1e-9)
      throw ProblemError("bearing_start and bearing_end must not be (anti)parallel");
    addSlot(frame_.trail);
    addSlot(frame_.frame);
    addSlot(feature_.object);
    addSlot(feature_.geometry->block());
  }

  template <class T>
  void residual(const T* const* x, T* r) const {
    using std::sqrt;
    const WorldPoseT<T> cam(x[0], x[1]);
    const Mat3T<T> R_wo = rotationFromQuat(x[2]);
    const Vec3T<T> o_cam = cam.toCamera(R_wo * vec3(x[3]) + vec3(x[2] + 4));
    Vec3T<T> a = cam.R.transpose() * (R_wo * vec3(x[3] + 3));
    a /= safeNorm(a);
    T rho = x[3][6];
    if (rho < T(0.0)) rho = -rho;
    const Vec3T<T> o = o_cam - a * a.dot(o_cam);
    const T h = safeNorm(o);
    const Vec3T<T> u = o / h;
    const Vec3T<T> v = a.cross(u);
    T c = rho / h, s = T(0.0);
    if (c < T(1.0)) {
      s = sqrt(T(1.0) - c * c);
    } else {
      c = T(1.0);
    }
    const Vec3T<T> b0 = constVec<T>(b0_), b1 = constVec<T>(b1_);
    const Vec3T<T> mp = c * u + s * v, mm = c * u - s * v;
    const T p0 = mp.dot(b0), p1 = mp.dot(b1), m0 = mm.dot(b0), m1 = mm.dot(b1);
    const bool plus = scalarValue(p0 * p0 + p1 * p1) <= scalarValue(m0 * m0 + m1 * m1);
    r[0] = (plus ? p0 : m0) / T(sigma_);
    r[1] = (plus ? p1 : m1) / T(sigma_);
  }

  void alignHints(AlignHints& h) const override {
    h.plane_rays.push_back({frame_, b0_.cross(b1_).normalized(), (b0_ + b1_).normalized(),
                            feature_.object, blockVec3(feature_.geometry->block(), 0),
                            blockVec3(feature_.geometry->block(), 3)});
  }

 private:
  FrameRef frame_;
  FeatureRef feature_;
  Vec3 b0_, b1_;
  double sigma_;
};

PANDORA_REGISTER_FACTOR("cylinder_silhouette", CylinderSilhouetteFactor);

}  // namespace
}  // namespace pandora
