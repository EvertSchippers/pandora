// camera_yaw: observed heading of the camera forward axis (CCW from world +X).
#include "factors/common.h"

namespace pandora {
namespace {

class CameraYawFactor final : public AutoDiffFactor<CameraYawFactor, 1, 15> {
 public:
  static FactorInfo info() {
    FactorInfo i;
    i.description = "observed camera yaw";
    i.fields = {{"frame", "frame", "frame id"},
                {"yaw", "number", "yaw (rad)"},
                {"sigma", "positive", "standard deviation (rad)"}};
    i.residual_dim = 1;
    return i;
  }

  CameraYawFactor(const nlohmann::json& j, BuildContext& ctx)
      : frame_(ctx.frame(fieldString(j, "frame"))),
        yaw_(fieldNumber(j, "yaw")),
        sigma_(fieldPositive(j, "sigma")) {
    addSlot(frame_.trail);
    addSlot(frame_.frame);
  }

  template <class T>
  void residual(const T* const* x, T* r) const {
    const WorldPoseT<T> cam(x[0], x[1]);
    r[0] = wrapAngle(yawOf(cam.R) - T(yaw_)) / T(sigma_);
  }

  void alignHints(AlignHints& h) const override { h.camera_yaws.push_back({frame_, yaw_}); }

 private:
  FrameRef frame_;
  double yaw_, sigma_;
};

PANDORA_REGISTER_FACTOR("camera_yaw", CameraYawFactor);

}  // namespace
}  // namespace pandora
