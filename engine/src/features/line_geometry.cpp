// Feature geometry "edge_line": an infinite 3D line in the object frame.
// Ambient [point(3) direction(3)], 4 DoF: the direction moves on the unit sphere and the point
// moves perpendicular to the line (sliding the point along the line changes nothing).
#include "features/geometry_common.h"

namespace pandora {
namespace {

class LineGeometryVertex final : public AmbientVertex<4, 6>, public GeometryVertex {
 public:
  static std::vector<std::string> fields() { return {"point", "direction"}; }
  static nlohmann::json schema() {
    return {{"type", "object"},
            {"properties", {{"point", vec3Schema()}, {"direction", vec3Schema()}}},
            {"required", {"point", "direction"}},
            {"additionalProperties", false}};
  }
  ParamBlock* block() override { return this; }
  void plusJacobian(double* J) const override {
    Vec3 e1, e2;
    tangentBasis(_estimate.tail<3>(), e1, e2);
    Eigen::Map<Eigen::Matrix<double, 6, 4, Eigen::RowMajor>> M(J);
    M.setZero();
    M.block<3, 1>(3, 0) = e1;  // direction
    M.block<3, 1>(3, 1) = e2;
    M.block<3, 1>(0, 2) = e1;  // point
    M.block<3, 1>(0, 3) = e2;
  }
  void setToOriginImpl() override { setDefault(); }
  void oplusImpl(const double* d) override {
    Vec3 e1, e2;
    tangentBasis(_estimate.tail<3>(), e1, e2);
    _estimate.head<3>() += d[2] * e1 + d[3] * e2;
    _estimate.tail<3>() = (_estimate.tail<3>() + d[0] * e1 + d[1] * e2).normalized();
  }
  void fromJson(const nlohmann::json& g) override {
    _estimate.head<3>() = fieldVec3(g, "point");
    _estimate.tail<3>() = unitField(g, "direction");
  }
  nlohmann::json toJson() const override {
    return {{"point", vecJson(_estimate.head<3>())}, {"direction", vecJson(_estimate.tail<3>())}};
  }
  void setDefault() override { _estimate << 0, 0, 0, 0, 0, 1; }
};

PANDORA_REGISTER_FEATURE_GEOMETRY("edge_line", LineGeometryVertex);

}  // namespace
}  // namespace pandora
