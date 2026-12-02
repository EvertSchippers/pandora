// camera_tilt: observed pitch and roll of a frame (contract §1 angle definitions).
#include "factors/common.h"

namespace pandora {
namespace {

class CameraTiltFactor final : public AutoDiffFactor<CameraTiltFactor, 2, 15> {
 public:
  static FactorInfo info() {
    FactorInfo i;
    i.description = "observed camera pitch and roll";
    i.fields = {{"frame", "frame", "frame id"},
                {"pitch", "number", "pitch (rad), forward axis above the horizon is positive"},
                {"roll", "number", "roll (rad), right side down is positive"},
                {"sigma", "positive", "standard deviation (rad)"}};
    i.residual_dim = 2;
    return i;
  }

  CameraTiltFactor(const nlohmann::json& j, BuildContext& ctx)
      : frame_(ctx.frame(fieldString(j, "frame"))),
        pitch_(fieldNumber(j, "pitch")),
        roll_(fieldNumber(j, "roll")),
        sigma_(fieldPositive(j, "sigma")) {
    addSlot(frame_.trail);
    addSlot(frame_.frame);
  }

  template <class T>
  void residual(const T* const* x, T* r) const {
    const WorldPoseT<T> cam(x[0], x[1]);
    r[0] = (pitchOf(cam.R) - T(pitch_)) / T(sigma_);
    r[1] = wrapAngle(rollOf(cam.R) - T(roll_)) / T(sigma_);
  }

  void alignHints(AlignHints& h) const override {
    // world up in the camera frame does not depend on yaw
    h.camera_ups.push_back(
        {frame_, rotationFromYawPitchRoll(0.0, pitch_, roll_).transpose() * Vec3::UnitZ()});
  }

 private:
  FrameRef frame_;
  double pitch_, roll_, sigma_;
};

PANDORA_REGISTER_FACTOR("camera_tilt", CameraTiltFactor);

}  // namespace
}  // namespace pandora
