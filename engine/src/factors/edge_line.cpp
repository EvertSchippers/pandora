// edge_line: a 3D line of an object (point + direction in the object frame) sighted as two
// bearings (start / end of the visible edge).
//
// Constraint: the viewing plane through the camera centre and the two observed bearings must
// contain the line. Equivalently, both observed bearings must lie in the plane through the
// camera centre that contains the predicted line. With m the unit normal of that predicted
// plane (m ∝ p × d, p a point of the line and d its direction, both in the camera frame),
//
//     r = [ m·b_start, m·b_end ] / sigma
//
// m·b is the sine of the angular distance between an observed bearing and the predicted edge,
// so sigma is the angular accuracy (rad) of each clicked point across the edge. The residual
// does not depend on which point of the line the feature stores, nor on the sign of d.
#include "factors/common.h"

namespace pandora {
namespace {

class EdgeLineFactor final : public AutoDiffFactor<EdgeLineFactor, 2, 28> {
 public:
  static FactorInfo info() {
    FactorInfo i;
    i.description = "two observed bearings on a 3D line of an object";
    i.fields = {{"frame", "frame", "frame id"},
                {"feature", "feature", "id of an edge_line feature"},
                {"bearing_start", "bearing", "observed unit bearing of one point on the edge"},
                {"bearing_end", "bearing", "observed unit bearing of another point on the edge"},
                {"sigma", "positive", "angular standard deviation of each bearing (rad)"}};
    i.residual_dim = 2;
    i.robust_default = true;
    return i;
  }

  EdgeLineFactor(const nlohmann::json& j, BuildContext& ctx)
      : frame_(ctx.frame(fieldString(j, "frame"))),
        feature_(ctx.feature(fieldString(j, "feature"), "edge_line")),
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
    const WorldPoseT<T> cam(x[0], x[1]);
    const Mat3T<T> R_wo = rotationFromQuat(x[2]);
    const Vec3T<T> p = cam.toCamera(R_wo * vec3(x[3]) + vec3(x[2] + 4));
    const Vec3T<T> d = cam.R.transpose() * (R_wo * vec3(x[3] + 3));
    Vec3T<T> m = p.cross(d);
    m /= safeNorm(m);
    r[0] = m.dot(constVec<T>(b0_)) / T(sigma_);
    r[1] = m.dot(constVec<T>(b1_)) / T(sigma_);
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

PANDORA_REGISTER_FACTOR("edge_line", EdgeLineFactor);

}  // namespace
}  // namespace pandora
