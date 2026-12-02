// plane_point (demonstration of extensibility): a point of one object lies on a plane of another
// object, e.g. "the foot of the lamp post stands on the pavement".
//
//   plane (object frame of `object`):       normal · x = offset
//   point (object frame of `point_object`): point_offset
//   r = (normal · (T_world_object^-1 · T_world_pointobject · point_offset) - offset) / sigma
//
// This file is the whole factor: parameters, vertices, error function, registration. It appears
// in `capabilities`, in the generated problem schema and in the per-factor residual report
// without any other engine source being edited. See engine/docs/adding-a-factor.md.
#include "factors/common.h"

namespace pandora {
namespace {

class PlanePointFactor final : public AutoDiffFactor<PlanePointFactor, 1, 14> {
 public:
  static FactorInfo info() {
    FactorInfo i;
    i.description = "a point of one object lies on a plane of another object";
    i.fields = {{"object", "object", "object that owns the plane"},
                {"normal", "vec3", "plane normal in the object frame (need not be unit length)"},
                {"offset", "number", "plane offset along the unit normal (m): normal · x = offset"},
                {"point_object", "object", "object that owns the point"},
                {"point_offset", "vec3", "point in the frame of point_object (m)"},
                {"sigma", "positive", "standard deviation of the point-to-plane distance (m)"}};
    i.residual_dim = 1;
    return i;
  }

  PlanePointFactor(const nlohmann::json& j, BuildContext& ctx)
      : plane_object_(ctx.object(fieldString(j, "object"))),
        point_object_(ctx.object(fieldString(j, "point_object"))),
        normal_(fieldBearing(j, "normal")),
        offset_(fieldNumber(j, "offset")),
        point_(fieldVec3(j, "point_offset")),
        sigma_(fieldPositive(j, "sigma")) {
    addSlot(plane_object_);
    addSlot(point_object_);
  }

  template <class T>
  void residual(const T* const* x, T* r) const {
    const Vec3T<T> p_world = transformPoint(x[1], constVec<T>(point_));
    const Vec3T<T> p_plane = rotationFromQuat(x[0]).transpose() * (p_world - vec3(x[0] + 4));
    r[0] = (constVec<T>(normal_).dot(p_plane) - T(offset_)) / T(sigma_);
  }

 private:
  ObjectVertex *plane_object_, *point_object_;
  Vec3 normal_;
  double offset_;
  Vec3 point_;
  double sigma_;
};

PANDORA_REGISTER_FACTOR("plane_point", PlanePointFactor);

}  // namespace
}  // namespace pandora
