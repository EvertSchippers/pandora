// scale_distance: measured distance between (object A + offset) and (object B + offset).
#include "factors/common.h"

namespace pandora {
namespace {

class ScaleDistanceFactor final : public AutoDiffFactor<ScaleDistanceFactor, 1, 14> {
 public:
  static FactorInfo info() {
    FactorInfo i;
    i.description = "measured distance between two object points";
    i.fields = {{"object_a", "object", "object id"},
                {"offset_a", "vec3", "point in the frame of object A (m)"},
                {"object_b", "object", "object id"},
                {"offset_b", "vec3", "point in the frame of object B (m)"},
                {"distance", "positive", "measured distance (m)"},
                {"sigma", "positive", "standard deviation (m)"}};
    i.residual_dim = 1;
    return i;
  }

  ScaleDistanceFactor(const nlohmann::json& j, BuildContext& ctx)
      : a_(ctx.object(fieldString(j, "object_a"))),
        b_(ctx.object(fieldString(j, "object_b"))),
        offset_a_(fieldVec3(j, "offset_a")),
        offset_b_(fieldVec3(j, "offset_b")),
        distance_(fieldPositive(j, "distance")),
        sigma_(fieldPositive(j, "sigma")) {
    addSlot(a_);
    addSlot(b_);
  }

  template <class T>
  void residual(const T* const* x, T* r) const {
    const Vec3T<T> pa = transformPoint(x[0], constVec<T>(offset_a_));
    const Vec3T<T> pb = transformPoint(x[1], constVec<T>(offset_b_));
    r[0] = (safeNorm<T>(pa - pb) - T(distance_)) / T(sigma_);
  }

  void alignHints(AlignHints& h) const override {
    h.distances.push_back({a_, offset_a_, b_, offset_b_, distance_});
  }

 private:
  ObjectVertex *a_, *b_;
  Vec3 offset_a_, offset_b_;
  double distance_, sigma_;
};

PANDORA_REGISTER_FACTOR("scale_distance", ScaleDistanceFactor);

}  // namespace
}  // namespace pandora
