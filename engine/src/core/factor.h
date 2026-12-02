// Factor interface and self-registration.
//
// A factor is one translation unit:
//
//   class MyFactor : public AutoDiffFactor<MyFactor, /*residuals*/ 1, /*max ambient*/ 16> {
//    public:
//     static FactorInfo info();                              // name, JSON fields, defaults
//     MyFactor(const nlohmann::json& j, BuildContext& ctx);  // parse own params, addSlot(...)
//     template <class T> void residual(const T* const* x, T* r) const;   // whitened residual
//   };
//   PANDORA_REGISTER_FACTOR("my_factor", MyFactor);
//
// The registry drives problem parsing, graph construction, `capabilities`, the generated JSON
// schema and residual reporting. See engine/docs/adding-a-factor.md.
#pragma once
#include <g2o/autodiff/jet.h>

#include <array>
#include <functional>
#include <map>
#include <memory>
#include <nlohmann/json.hpp>
#include <string>
#include <vector>

#include "core/errors.h"
#include "core/geometry.h"
#include "core/vertices.h"

namespace pandora {

// ---- description (capabilities + schema) ----------------------------------------------------
struct FieldSpec {
  // kind: "frame" | "feature" | "object" (ids), "vec3", "bearing", "number", "positive"
  std::string name;
  std::string kind;
  std::string description;
};

struct FactorInfo {
  std::string type;
  std::string description;
  std::vector<FieldSpec> fields;
  int residual_dim = 0;
  bool robust_default = false;  // Huber kernel (options.huber_delta) unless disabled
  bool implicit = false;        // not listed in problem.factors (track_bearing)
  bool dense_prior = false;     // generated per frame; does not force its frames to be keyframes
};

// ---- what a factor can ask the problem for while it is being built --------------------------
struct FrameRef {
  TrailVertex* trail = nullptr;
  FrameVertex* frame = nullptr;
};
struct FeatureRef {
  ObjectVertex* object = nullptr;
  GeometryVertex* geometry = nullptr;
};

class BuildContext {
 public:
  virtual ~BuildContext() = default;
  virtual FrameRef frame(const std::string& frame_id) = 0;
  // required_type: the feature must be of this type ("" = any)
  virtual FeatureRef feature(const std::string& feature_id, const std::string& required_type) = 0;
  virtual ObjectVertex* object(const std::string& object_id) = 0;
};

// JSON field accessors; throw ProblemError naming the field.
std::string fieldString(const nlohmann::json& j, const char* name);
double fieldNumber(const nlohmann::json& j, const char* name);
double fieldPositive(const nlohmann::json& j, const char* name);
Vec3 fieldVec3(const nlohmann::json& j, const char* name);
Vec3 fieldBearing(const nlohmann::json& j, const char* name);  // normalised, must be non-zero

// ---- hints for the closed-form alignment stage ----------------------------------------------
// A factor may describe what it observes in generic terms; the align stage only ever looks at
// these hints, never at concrete factor types.
struct AlignHints {
  struct PointRay {  // a ray from a frame towards a point rigidly attached to an object
    FrameRef frame;
    Vec3 bearing;
    ObjectVertex* object;
    Vec3 offset;  // point in the object frame
  };
  struct PlaneRay {  // a viewing plane (through the camera centre) parallel to an object axis
    FrameRef frame;
    Vec3 normal;     // plane normal in the camera frame
    Vec3 mid_bearing;
    ObjectVertex* object;
    Vec3 point;      // a point on the axis, object frame
    Vec3 direction;  // axis direction, object frame
  };
  struct CameraPosition {
    FrameRef frame;
    Vec3 position;  // camera centre in world
  };
  struct CameraUp {
    FrameRef frame;
    Vec3 up;  // world up (+Z) expressed in the camera frame
  };
  struct CameraYaw {
    FrameRef frame;
    double yaw;
  };
  struct Distance {
    ObjectVertex* a;
    Vec3 offset_a;
    ObjectVertex* b;
    Vec3 offset_b;
    double distance;
  };
  std::vector<PointRay> point_rays;
  std::vector<PlaneRay> plane_rays;
  std::vector<CameraPosition> camera_positions;
  std::vector<CameraUp> camera_ups;
  std::vector<CameraYaw> camera_yaws;
  std::vector<Distance> distances;
};

// ---- the factor itself ----------------------------------------------------------------------
class Factor {
 public:
  virtual ~Factor() = default;
  virtual int residualDim() const = 0;
  // Parameter blocks in the order the error function receives them. A vertex may appear in
  // more than one slot.
  const std::vector<ParamBlock*>& slots() const { return slots_; }
  // x[i]: ambient parameters of slot i. r: whitened residual (unit information).
  // jac (optional): jac[i] is row-major residualDim x ambientDim(slot i), or null to skip.
  virtual void evaluate(const double* const* x, double* r, double** jac) const = 0;
  virtual void alignHints(AlignHints&) const {}

  // Whitened residual at the current vertex estimates.
  Eigen::VectorXd residualNow() const;

 protected:
  int addSlot(ParamBlock* p) {
    slots_.push_back(p);
    return int(slots_.size()) - 1;
  }

 private:
  std::vector<ParamBlock*> slots_;
};

// Automatic differentiation: Derived provides
//   template <class T> void residual(const T* const* x, T* r) const;
// MaxAmbient bounds the summed ambientDim of all slots.
template <class Derived, int kResiduals, int kMaxAmbient>
class AutoDiffFactor : public Factor {
 public:
  static constexpr int ResidualDim = kResiduals;
  int residualDim() const override { return kResiduals; }

  void evaluate(const double* const* x, double* r, double** jac) const override {
    const Derived& self = static_cast<const Derived&>(*this);
    if (!jac) {
      self.residual(x, r);
      return;
    }
    using JetT = g2o::ceres::Jet<double, kMaxAmbient>;
    const auto& sl = slots();
    std::array<JetT, kMaxAmbient> buf;
    std::array<const JetT*, kMaxAmbient> ptr;
    std::array<int, kMaxAmbient> offset;
    int off = 0;
    for (size_t i = 0; i < sl.size(); ++i) {
      const int dim = sl[i]->ambientDim();
      if (off + dim > kMaxAmbient) throw SolveError("AutoDiffFactor: MaxAmbient too small");
      for (int k = 0; k < dim; ++k) buf[off + k] = JetT(x[i][k], off + k);
      ptr[i] = &buf[off];
      offset[i] = off;
      off += dim;
    }
    JetT res[kResiduals];
    self.residual(ptr.data(), res);
    for (int k = 0; k < kResiduals; ++k) r[k] = res[k].a;
    for (size_t i = 0; i < sl.size(); ++i) {
      if (!jac[i]) continue;
      const int dim = sl[i]->ambientDim();
      for (int k = 0; k < kResiduals; ++k)
        for (int c = 0; c < dim; ++c) jac[i][k * dim + c] = res[k].v[offset[i] + c];
    }
  }
};

// ---- registry -------------------------------------------------------------------------------
class FactorRegistry {
 public:
  using Creator = std::function<std::unique_ptr<Factor>(const nlohmann::json&, BuildContext&)>;
  struct Entry {
    FactorInfo info;
    Creator create;  // null for implicit factors
  };
  static FactorRegistry& instance();
  void add(const std::string& type, FactorInfo info, Creator create);
  const Entry* find(const std::string& type) const;
  // Throws ProblemError listing the supported types when `type` is unknown or implicit.
  const Entry& get(const std::string& type) const;
  std::vector<std::string> types(bool include_implicit) const;  // sorted
  const std::map<std::string, Entry>& entries() const { return entries_; }

 private:
  std::map<std::string, Entry> entries_;
};

struct FactorRegistrar {
  FactorRegistrar(const char* type, FactorInfo info, FactorRegistry::Creator create) {
    info.type = type;
    FactorRegistry::instance().add(type, std::move(info), std::move(create));
  }
};

#define PANDORA_REGISTER_FACTOR(type_name, Class)                                              \
  static const ::pandora::FactorRegistrar pandora_factor_registrar_##Class(                    \
      type_name, Class::info(),                                                                \
      [](const nlohmann::json& j, ::pandora::BuildContext& ctx)                                \
          -> std::unique_ptr<::pandora::Factor> { return std::make_unique<Class>(j, ctx); })

// For factors the pipeline instantiates itself (one per tracks.bin record).
#define PANDORA_REGISTER_IMPLICIT_FACTOR(type_name, info_expr)                                 \
  static const ::pandora::FactorRegistrar pandora_factor_registrar_implicit(type_name,         \
                                                                             info_expr, nullptr)

}  // namespace pandora
