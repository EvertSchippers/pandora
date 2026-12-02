// Graph vertices.
//
// Every vertex is a g2o vertex and a ParamBlock. A ParamBlock exposes its state as a flat
// "ambient" parameter array (what factor error functions read) plus the Jacobian of its
// oplus retraction at zero (ambient x tangent). Factors are differentiated automatically with
// respect to the ambient parameters and chained through that Jacobian, so a factor never needs
// to know how a vertex is perturbed.
//
// Core vertex types (ambient layout -> tangent):
//   trail     S_world_trail  [qw qx qy qz tx ty tz s]  -> 7  (world-side similarity)
//   frame     T_trail_frame  [qw qx qy qz tx ty tz]    -> 6
//   object    T_world_object [qw qx qy qz tx ty tz]    -> 6
//   landmark  point in trail [x y z]                   -> 3
// Feature geometry vertices (one translation unit each, self-registering) live in features/.
#pragma once
#include <g2o/core/base_vertex.h>

#include <functional>
#include <map>
#include <memory>
#include <nlohmann/json.hpp>
#include <string>
#include <vector>

#include "core/geometry.h"

namespace pandora {

class ParamBlock {
 public:
  virtual ~ParamBlock() = default;
  virtual int ambientDim() const = 0;
  virtual int tangentDim() const = 0;
  virtual void getAmbient(double* x) const = 0;
  // Row-major ambientDim x tangentDim: d(oplus(x, delta)) / d(delta) at delta = 0.
  virtual void plusJacobian(double* J) const = 0;
  // Re-express the vertex after the world frame is transformed by G (new_world = G * old_world).
  // No-op for vertices that do not live in the world frame.
  virtual void applyWorldTransform(const Sim3&) {}
  virtual g2o::OptimizableGraph::Vertex* g2oVertex() = 0;
  // Forget the (short-lived) optimiser this vertex was last added to, so it can join the next.
  virtual void detachFromGraph() = 0;
  const g2o::OptimizableGraph::Vertex* g2oVertex() const {
    return const_cast<ParamBlock*>(this)->g2oVertex();
  }
  std::string label;  // id used in diagnostics and gauge notes
};

// Base for vertices whose g2o estimate is the ambient vector itself.
template <int D, int A>
class AmbientVertex : public g2o::BaseVertex<D, Eigen::Matrix<double, A, 1>>, public ParamBlock {
 public:
  using Ambient = Eigen::Matrix<double, A, 1>;
  int ambientDim() const override { return A; }
  int tangentDim() const override { return D; }
  void getAmbient(double* x) const override { Eigen::Map<Ambient> out(x); out = this->_estimate; }
  g2o::OptimizableGraph::Vertex* g2oVertex() override { return this; }
  void detachFromGraph() override {
    this->_graph = nullptr;
    this->edges().clear();
  }
  bool read(std::istream&) override { return false; }
  bool write(std::ostream&) const override { return false; }
};

// d(q')/d(w) at w = 0 for q' = exp(w) * q, with q = [w x y z]; row-major 4x3 block written into
// a Jacobian with `stride` columns, starting at column `col`.
void quatLeftPlusJacobian(const double* q, double* J, int stride, int col);

// q <- exp(w) * q for q = [w x y z]
void quatLeftPlus(double* q, const Vec3& w);

class TrailVertex final : public AmbientVertex<7, 8> {
 public:
  // delta = [omega(3), upsilon(3), sigma]: S <- G * S with G = (Exp(omega), upsilon, e^sigma)
  void setToOriginImpl() override;
  void oplusImpl(const double* d) override;
  void plusJacobian(double* J) const override;
  void applyWorldTransform(const Sim3& G) override;
  Sim3 sim3() const;
  void setSim3(const Sim3& S);
};

class ObjectVertex final : public AmbientVertex<6, 7> {
 public:
  // delta = [omega(3), upsilon(3)]: R <- Exp(omega) R, t <- t + upsilon
  void setToOriginImpl() override;
  void oplusImpl(const double* d) override;
  void plusJacobian(double* J) const override;
  void applyWorldTransform(const Sim3& G) override;
  Pose pose() const;
  void setPose(const Pose& p);
};

class LandmarkVertex final : public AmbientVertex<3, 3> {
 public:
  void setToOriginImpl() override { _estimate.setZero(); }
  void oplusImpl(const double* d) override { _estimate += Eigen::Map<const Vec3>(d); }
  void plusJacobian(double* J) const override {
    Eigen::Map<Eigen::Matrix<double, 3, 3, Eigen::RowMajor>>(J).setIdentity();
  }
};

// The frame vertex keeps its rotation as a matrix: the (very many) track_bearing edges read it
// directly on every evaluation.
struct FrameState {
  Mat3 R = Mat3::Identity();
  Vec3 t = Vec3::Zero();
  EIGEN_MAKE_ALIGNED_OPERATOR_NEW
};

class FrameVertex final : public g2o::BaseVertex<6, FrameState>, public ParamBlock {
 public:
  // delta = [omega(3), upsilon(3)]: R <- Exp(omega) R, t <- t + upsilon
  int ambientDim() const override { return 7; }
  int tangentDim() const override { return 6; }
  void getAmbient(double* x) const override;
  void plusJacobian(double* J) const override;
  g2o::OptimizableGraph::Vertex* g2oVertex() override { return this; }
  void detachFromGraph() override {
    _graph = nullptr;
    edges().clear();
  }
  void setToOriginImpl() override { _estimate = FrameState(); }
  void oplusImpl(const double* d) override;
  bool read(std::istream&) override { return false; }
  bool write(std::ostream&) const override { return false; }
  Pose pose() const { return {_estimate.R, _estimate.t}; }
  void setPose(const Pose& p);
  EIGEN_MAKE_ALIGNED_OPERATOR_NEW
};

// ---------------------------------------------------------------------------------------------
// Feature geometry vertices: the geometry of a feature in its object frame. Fixed unless the
// feature is marked free. One class per feature type, registered with
// PANDORA_REGISTER_FEATURE_GEOMETRY.
class GeometryVertex {
 public:
  virtual ~GeometryVertex() = default;
  virtual ParamBlock* block() = 0;
  const ParamBlock* block() const { return const_cast<GeometryVertex*>(this)->block(); }
  // Parses a Geometry JSON object; throws ProblemError on malformed input.
  virtual void fromJson(const nlohmann::json& geometry) = 0;
  virtual nlohmann::json toJson() const = 0;
  // Initial value used for a free feature given without geometry.
  virtual void setDefault() = 0;
};

struct GeometryTypeInfo {
  std::string type;                         // feature type, e.g. "edge_line"
  std::vector<std::string> geometry_fields; // JSON field names
  nlohmann::json schema;                    // JSON Schema fragment of the Geometry object
  std::function<std::unique_ptr<GeometryVertex>()> create;
};

class VertexRegistry {
 public:
  static VertexRegistry& instance();
  void addCore(const std::string& name, const std::string& description, int tangent_dim);
  void addGeometry(GeometryTypeInfo info);
  const GeometryTypeInfo* findGeometry(const std::string& type) const;
  std::vector<std::string> geometryTypes() const;  // sorted
  nlohmann::json describe() const;                 // for `capabilities`
  const std::map<std::string, GeometryTypeInfo>& geometry() const { return geometry_; }

 private:
  struct CoreInfo {
    std::string description;
    int tangent_dim;
  };
  std::map<std::string, CoreInfo> core_;
  std::map<std::string, GeometryTypeInfo> geometry_;
};

struct VertexRegistrar {
  VertexRegistrar(const std::string& name, const std::string& description, int tangent_dim) {
    VertexRegistry::instance().addCore(name, description, tangent_dim);
  }
  explicit VertexRegistrar(GeometryTypeInfo info) {
    VertexRegistry::instance().addGeometry(std::move(info));
  }
};

// Class must provide: static const char* geometryFields[] style info via
//   static std::vector<std::string> fields();  static nlohmann::json schema();
#define PANDORA_REGISTER_FEATURE_GEOMETRY(type_name, Class)                                    \
  static const ::pandora::VertexRegistrar pandora_geometry_registrar_##Class(                  \
      ::pandora::GeometryTypeInfo{type_name, Class::fields(), Class::schema(),                 \
                                  [] { return std::unique_ptr<::pandora::GeometryVertex>(new Class()); }})

#define PANDORA_REGISTER_VERTEX(type_name, description, Class)                                 \
  static const ::pandora::VertexRegistrar pandora_vertex_registrar_##Class(                    \
      type_name, description, Class::Dimension)

}  // namespace pandora
