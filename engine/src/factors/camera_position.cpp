// camera_position: the camera centre of a frame observed in world coordinates.
#include "factors/common.h"

namespace pandora {
namespace {

class CameraPositionFactor final : public AutoDiffFactor<CameraPositionFactor, 3, 15> {
 public:
  static FactorInfo info() {
    FactorInfo i;
    i.description = "observed camera centre in world";
    i.fields = {{"frame", "frame", "frame id"},
                {"position", "vec3", "camera centre in world (m)"},
                {"sigma", "positive", "standard deviation (m)"}};
    i.residual_dim = 3;
    return i;
  }

  CameraPositionFactor(const nlohmann::json& j, BuildContext& ctx)
      : frame_(ctx.frame(fieldString(j, "frame"))),
        position_(fieldVec3(j, "position")),
        sigma_(fieldPositive(j, "sigma")) {
    addSlot(frame_.trail);
    addSlot(frame_.frame);
  }

  template <class T>
  void residual(const T* const* x, T* r) const {
    const WorldPoseT<T> cam(x[0], x[1]);
    for (int k = 0; k < 3; ++k) r[k] = (cam.c(k) - T(position_(k))) / T(sigma_);
  }

  void alignHints(AlignHints& h) const override { h.camera_positions.push_back({frame_, position_}); }

 private:
  FrameRef frame_;
  Vec3 position_;
  double sigma_;
};

PANDORA_REGISTER_FACTOR("camera_position", CameraPositionFactor);

}  // namespace
}  // namespace pandora
