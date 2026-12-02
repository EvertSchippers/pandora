// Feature geometry "point_feature": a 3D offset in the object frame. Ambient [x y z], 3 DoF.
#include "features/geometry_common.h"

namespace pandora {
namespace {

class PointGeometryVertex final : public AmbientVertex<3, 3>, public GeometryVertex {
 public:
  static std::vector<std::string> fields() { return {"offset"}; }
  static nlohmann::json schema() {
    return {{"type", "object"},
            {"properties", {{"offset", vec3Schema()}}},
            {"required", {"offset"}},
            {"additionalProperties", false}};
  }
  ParamBlock* block() override { return this; }
  void plusJacobian(double* J) const override {
    Eigen::Map<Eigen::Matrix<double, 3, 3, Eigen::RowMajor>>(J).setIdentity();
  }
  void setToOriginImpl() override { _estimate.setZero(); }
  void oplusImpl(const double* d) override { _estimate += Eigen::Map<const Vec3>(d); }
  void fromJson(const nlohmann::json& g) override { _estimate = fieldVec3(g, "offset"); }
  nlohmann::json toJson() const override { return {{"offset", vecJson(_estimate)}}; }
  void setDefault() override { _estimate.setZero(); }
};

PANDORA_REGISTER_FEATURE_GEOMETRY("point_feature", PointGeometryVertex);

}  // namespace
}  // namespace pandora
