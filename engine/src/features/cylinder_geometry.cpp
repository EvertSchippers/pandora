// Feature geometry "cylinder_silhouette": an infinite cylinder in the object frame.
// Ambient [origin(3) axis(3) radius], 5 DoF: axis on the unit sphere, origin perpendicular to
// the axis, radius.
#include "features/geometry_common.h"

namespace pandora {
namespace {

class CylinderGeometryVertex final : public AmbientVertex<5, 7>, public GeometryVertex {
 public:
  static std::vector<std::string> fields() { return {"origin", "axis", "radius"}; }
  static nlohmann::json schema() {
    return {{"type", "object"},
            {"properties",
             {{"origin", vec3Schema()},
              {"axis", vec3Schema()},
              {"radius", {{"type", "number"}, {"exclusiveMinimum", 0}}}}},
            {"required", {"origin", "axis", "radius"}},
            {"additionalProperties", false}};
  }
  ParamBlock* block() override { return this; }
  void plusJacobian(double* J) const override {
    Vec3 e1, e2;
    tangentBasis(_estimate.segment<3>(3), e1, e2);
    Eigen::Map<Eigen::Matrix<double, 7, 5, Eigen::RowMajor>> M(J);
    M.setZero();
    M.block<3, 1>(3, 0) = e1;  // axis
    M.block<3, 1>(3, 1) = e2;
    M.block<3, 1>(0, 2) = e1;  // origin
    M.block<3, 1>(0, 3) = e2;
    M(6, 4) = 1.0;             // radius
  }
  void setToOriginImpl() override { setDefault(); }
  void oplusImpl(const double* d) override {
    Vec3 e1, e2;
    tangentBasis(_estimate.segment<3>(3), e1, e2);
    _estimate.head<3>() += d[2] * e1 + d[3] * e2;
    _estimate.segment<3>(3) = (_estimate.segment<3>(3) + d[0] * e1 + d[1] * e2).normalized();
    _estimate(6) = std::abs(_estimate(6) + d[4]);
  }
  void fromJson(const nlohmann::json& g) override {
    _estimate.head<3>() = fieldVec3(g, "origin");
    _estimate.segment<3>(3) = unitField(g, "axis");
    _estimate(6) = fieldPositive(g, "radius");
  }
  nlohmann::json toJson() const override {
    return {{"origin", vecJson(_estimate.head<3>())},
            {"axis", vecJson(_estimate.segment<3>(3))},
            {"radius", _estimate(6)}};
  }
  void setDefault() override { _estimate << 0, 0, 0, 0, 0, 1, 0.1; }
};

PANDORA_REGISTER_FEATURE_GEOMETRY("cylinder_silhouette", CylinderGeometryVertex);

}  // namespace
}  // namespace pandora
