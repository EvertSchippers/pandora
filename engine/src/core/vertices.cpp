#include "core/vertices.h"

#include <algorithm>

namespace pandora {

void quatLeftPlusJacobian(const double* q, double* J, int stride, int col) {
  const double w = q[0], x = q[1], y = q[2], z = q[3];
  // q' = (1, w/2) (x) q  ->  dw' = -1/2 v.omega ; dv' = 1/2 (w omega + omega x v)
  const double M[4][3] = {{-x, -y, -z}, {w, z, -y}, {-z, w, x}, {y, -x, w}};
  for (int r = 0; r < 4; ++r)
    for (int c = 0; c < 3; ++c) J[r * stride + col + c] = 0.5 * M[r][c];
}

void quatLeftPlus(double* q, const Vec3& w) {
  Quat cur(q[0], q[1], q[2], q[3]);
  Quat dq(expSO3(w));
  Quat r = (dq * cur).normalized();
  if (r.w() < 0) r.coeffs() *= -1.0;
  q[0] = r.w();
  q[1] = r.x();
  q[2] = r.y();
  q[3] = r.z();
}

static Mat3 rotOf(const double* q) { return Quat(q[0], q[1], q[2], q[3]).normalized().toRotationMatrix(); }
static void setQuat(double* q, const Mat3& R) {
  Quat r(R);
  r.normalize();
  if (r.w() < 0) r.coeffs() *= -1.0;
  q[0] = r.w();
  q[1] = r.x();
  q[2] = r.y();
  q[3] = r.z();
}

// ---- trail ----------------------------------------------------------------------------------
void TrailVertex::setToOriginImpl() { _estimate << 1, 0, 0, 0, 0, 0, 0, 1; }

void TrailVertex::oplusImpl(const double* d) {
  Sim3 G;
  G.R = expSO3(Vec3(d[0], d[1], d[2]));
  G.t = Vec3(d[3], d[4], d[5]);
  G.s = std::exp(d[6]);
  setSim3(G * sim3());
}

void TrailVertex::plusJacobian(double* J) const {
  // ambient rows: q(4) t(3) s(1); tangent cols: omega(3) upsilon(3) sigma(1)
  std::fill(J, J + 8 * 7, 0.0);
  quatLeftPlusJacobian(_estimate.data(), J, 7, 0);
  const Vec3 t = _estimate.segment<3>(4);
  // t' = e^sigma Exp(omega) t + upsilon -> dt/domega = -[t]x, dt/dupsilon = I, dt/dsigma = t
  Mat3 tx;
  tx << 0, -t.z(), t.y(), t.z(), 0, -t.x(), -t.y(), t.x(), 0;
  for (int r = 0; r < 3; ++r) {
    for (int c = 0; c < 3; ++c) J[(4 + r) * 7 + c] = -tx(r, c);
    J[(4 + r) * 7 + 3 + r] = 1.0;
    J[(4 + r) * 7 + 6] = t(r);
  }
  J[7 * 7 + 6] = _estimate(7);
}

void TrailVertex::applyWorldTransform(const Sim3& G) { setSim3(G * sim3()); }

Sim3 TrailVertex::sim3() const {
  Sim3 S;
  S.R = rotOf(_estimate.data());
  S.t = _estimate.segment<3>(4);
  S.s = _estimate(7);
  return S;
}

void TrailVertex::setSim3(const Sim3& S) {
  setQuat(_estimate.data(), S.R);
  _estimate.segment<3>(4) = S.t;
  _estimate(7) = S.s;
}

// ---- object ---------------------------------------------------------------------------------
void ObjectVertex::setToOriginImpl() { _estimate << 1, 0, 0, 0, 0, 0, 0; }

void ObjectVertex::oplusImpl(const double* d) {
  quatLeftPlus(_estimate.data(), Vec3(d[0], d[1], d[2]));
  _estimate.segment<3>(4) += Vec3(d[3], d[4], d[5]);
}

void ObjectVertex::plusJacobian(double* J) const {
  std::fill(J, J + 7 * 6, 0.0);
  quatLeftPlusJacobian(_estimate.data(), J, 6, 0);
  for (int r = 0; r < 3; ++r) J[(4 + r) * 6 + 3 + r] = 1.0;
}

void ObjectVertex::applyWorldTransform(const Sim3& G) {
  Pose p = pose();
  setPose({G.R * p.R, G * p.t});
}

Pose ObjectVertex::pose() const { return {rotOf(_estimate.data()), _estimate.segment<3>(4)}; }

void ObjectVertex::setPose(const Pose& p) {
  setQuat(_estimate.data(), p.R);
  _estimate.segment<3>(4) = p.t;
}

// ---- frame ----------------------------------------------------------------------------------
void FrameVertex::getAmbient(double* x) const {
  setQuat(x, _estimate.R);
  x[4] = _estimate.t.x();
  x[5] = _estimate.t.y();
  x[6] = _estimate.t.z();
}

void FrameVertex::plusJacobian(double* J) const {
  double q[4];
  setQuat(q, _estimate.R);
  std::fill(J, J + 7 * 6, 0.0);
  quatLeftPlusJacobian(q, J, 6, 0);
  for (int r = 0; r < 3; ++r) J[(4 + r) * 6 + 3 + r] = 1.0;
}

void FrameVertex::oplusImpl(const double* d) {
  // re-orthonormalise through a quaternion so that rotation drift cannot accumulate
  Quat q(expSO3(Vec3(d[0], d[1], d[2])) * _estimate.R);
  _estimate.R = q.normalized().toRotationMatrix();
  _estimate.t += Vec3(d[3], d[4], d[5]);
}

void FrameVertex::setPose(const Pose& p) {
  FrameState s;
  s.R = Quat(p.R).normalized().toRotationMatrix();
  s.t = p.t;
  setEstimate(s);
}

// ---- registry -------------------------------------------------------------------------------
VertexRegistry& VertexRegistry::instance() {
  static VertexRegistry r;
  return r;
}

void VertexRegistry::addCore(const std::string& name, const std::string& description, int dim) {
  core_[name] = CoreInfo{description, dim};
}

void VertexRegistry::addGeometry(GeometryTypeInfo info) {
  std::string key = info.type;
  geometry_[key] = std::move(info);
}

const GeometryTypeInfo* VertexRegistry::findGeometry(const std::string& type) const {
  auto it = geometry_.find(type);
  return it == geometry_.end() ? nullptr : &it->second;
}

std::vector<std::string> VertexRegistry::geometryTypes() const {
  std::vector<std::string> out;
  for (const auto& [k, v] : geometry_) out.push_back(k);
  return out;
}

nlohmann::json VertexRegistry::describe() const {
  nlohmann::json out = nlohmann::json::array();
  for (const auto& [k, v] : core_)
    out.push_back({{"type", k}, {"kind", "core"}, {"dof", v.tangent_dim}, {"description", v.description}});
  for (const auto& [k, v] : geometry_) {
    auto vtx = v.create();
    out.push_back({{"type", k},
                   {"kind", "feature_geometry"},
                   {"dof", vtx->block()->tangentDim()},
                   {"geometry_fields", v.geometry_fields}});
  }
  return out;
}

PANDORA_REGISTER_VERTEX("trail", "S_world_trail, Sim(3) per trail", TrailVertex);
PANDORA_REGISTER_VERTEX("frame", "T_trail_frame, SE(3) per frame", FrameVertex);
PANDORA_REGISTER_VERTEX("object", "T_world_object, SE(3) per object", ObjectVertex);
PANDORA_REGISTER_VERTEX("landmark", "track landmark, 3D point in the trail frame", LandmarkVertex);

}  // namespace pandora
