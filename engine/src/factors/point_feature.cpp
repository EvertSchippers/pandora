// point_feature: a point of an object (3D offset in the object frame) sighted as one bearing.
// Residual: chord between the observed and the predicted unit bearing, divided by sigma
// (|chord| = 2 sin(angle/2) ~ angle in radians; monotonic over the whole sphere, so it is safe
// for 360° cameras).
#include "factors/common.h"

namespace pandora {
namespace {

class PointFeatureFactor final : public AutoDiffFactor<PointFeatureFactor, 3, 25> {
 public:
  static FactorInfo info() {
    FactorInfo i;
    i.description = "observed bearing of an object point";
    i.fields = {{"frame", "frame", "frame id"},
                {"feature", "feature", "id of a point_feature feature"},
                {"bearing", "bearing", "observed unit bearing in the camera frame"},
                {"sigma", "positive", "angular standard deviation (rad)"}};
    i.residual_dim = 3;
    i.robust_default = true;
    return i;
  }

  PointFeatureFactor(const nlohmann::json& j, BuildContext& ctx)
      : frame_(ctx.frame(fieldString(j, "frame"))),
        feature_(ctx.feature(fieldString(j, "feature"), "point_feature")),
        bearing_(fieldBearing(j, "bearing")),
        sigma_(fieldPositive(j, "sigma")) {
    addSlot(frame_.trail);
    addSlot(frame_.frame);
    addSlot(feature_.object);
    addSlot(feature_.geometry->block());
  }

  template <class T>
  void residual(const T* const* x, T* r) const {
    const WorldPoseT<T> cam(x[0], x[1]);
    const Vec3T<T> p_world = transformPoint(x[2], vec3(x[3]));
    const Vec3T<T> p_cam = cam.toCamera(p_world);
    const Vec3T<T> d = p_cam / safeNorm(p_cam);
    for (int k = 0; k < 3; ++k) r[k] = (d(k) - T(bearing_(k))) / T(sigma_);
  }

  void alignHints(AlignHints& h) const override {
    h.point_rays.push_back({frame_, bearing_, feature_.object, blockVec3(feature_.geometry->block(), 0)});
  }

 private:
  FrameRef frame_;
  FeatureRef feature_;
  Vec3 bearing_;
  double sigma_;
};

PANDORA_REGISTER_FACTOR("point_feature", PointFeatureFactor);

}  // namespace
}  // namespace pandora
