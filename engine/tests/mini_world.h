// A tiny hand-built world for factor tests: 2 trails, 4 frames, 2 objects, one feature of each
// type, all with random values. Implements the BuildContext factors are created against.
#pragma once
#include <map>
#include <memory>
#include <random>
#include <string>

#include "core/factor.h"
#include "core/factor_edge.h"

namespace pandora::test {

struct MiniWorld : BuildContext {
  std::mt19937 gen;
  TrailVertex trails[2];
  FrameVertex frames[4];       // f0..f2 in trail 0, f3 in trail 1
  ObjectVertex objects[2];     // o0, o1
  std::map<std::string, std::pair<int, std::unique_ptr<GeometryVertex>>> features;  // id -> (object, geometry)
  std::map<std::string, std::string> feature_type;

  double uni(double a, double b) { return std::uniform_real_distribution<double>(a, b)(gen); }
  Vec3 rvec(double s) { return Vec3(uni(-s, s), uni(-s, s), uni(-s, s)); }
  Mat3 rrot(double s = 2.0) { return expSO3(rvec(s)); }

  explicit MiniWorld(unsigned seed = 7) : gen(seed) {
    int id = 0;
    for (auto& t : trails) {
      t.setId(id++);
      t.setSim3(Sim3{rrot(), rvec(3), uni(0.5, 2.0)});
    }
    for (auto& f : frames) {
      f.setId(id++);
      f.setPose(Pose{rrot(), rvec(3)});
    }
    for (auto& o : objects) {
      o.setId(id++);
      o.setPose(Pose{rrot(), rvec(3)});
    }
    addFeature("pt", 0, "point_feature", {{"offset", {0.3, -0.2, 0.5}}});
    addFeature("pt1", 1, "point_feature", {{"offset", {-0.4, 0.1, 0.2}}});
    addFeature("ln", 0, "edge_line", {{"point", {0.1, 0.2, -0.3}}, {"direction", {0.2, 0.3, 0.9}}});
    addFeature("cyl", 1, "cylinder_silhouette",
               {{"origin", {0.2, -0.1, 0.0}}, {"axis", {0.1, -0.2, 1.0}}, {"radius", 0.25}});
    for (auto& [fid, f] : features) f.second->block()->g2oVertex()->setId(id++);
  }

  void addFeature(const std::string& id, int object, const std::string& type, const nlohmann::json& geometry) {
    auto g = VertexRegistry::instance().findGeometry(type)->create();
    g->fromJson(geometry);
    features[id] = {object, std::move(g)};
    feature_type[id] = type;
  }

  static int frameNumber(const std::string& id) {
    if (id.size() != 2 || id[0] != 'f' || id[1] < '0' || id[1] > '3') throw ProblemError("unknown frame '" + id + "'");
    return id[1] - '0';
  }
  TrailVertex& trailOf(int frame) { return trails[frame < 3 ? 0 : 1]; }

  FrameRef frame(const std::string& id) override {
    const int k = frameNumber(id);
    return {&trailOf(k), &frames[k]};
  }
  FeatureRef feature(const std::string& id, const std::string& required_type) override {
    auto it = features.find(id);
    if (it == features.end()) throw ProblemError("unknown feature '" + id + "'");
    if (!required_type.empty() && feature_type[id] != required_type)
      throw ProblemError("feature '" + id + "' has type '" + feature_type[id] + "', expected '" + required_type + "'");
    return {&objects[it->second.first], it->second.second.get()};
  }
  ObjectVertex* object(const std::string& id) override {
    if (id == "o0") return &objects[0];
    if (id == "o1") return &objects[1];
    throw ProblemError("unknown object '" + id + "'");
  }

  // ---- ground-truth helpers
  Pose worldPose(int k) { return trailOf(k).sim3().compose(frames[k].pose()); }
  // Set T_trail_frame so that the world pose of frame k is T.
  void setWorldPose(int k, const Pose& T) {
    const Sim3 S = trailOf(k).sim3();
    frames[k].setPose(Pose{S.R.transpose() * T.R, S.R.transpose() * (T.t - S.t) / S.s});
  }
  Pose objectPose(const std::string& feature_id) { return objects[features.at(feature_id).first].pose(); }
  // bearing of a world point in frame k
  Vec3 bearingOf(int k, const Vec3& p_world) { return (worldPose(k).inverse() * p_world).normalized(); }

  std::unique_ptr<Factor> make(const std::string& type, nlohmann::json j) {
    j["id"] = "x";
    j["type"] = type;
    return FactorRegistry::instance().get(type).create(j, *this);
  }
};

inline nlohmann::json jv(const Vec3& v) { return nlohmann::json::array({v.x(), v.y(), v.z()}); }

// Numeric Jacobian of the whitened residual w.r.t. the tangent of each unique vertex, through
// the vertices' own oplus.
inline std::vector<Eigen::MatrixXd> numericJacobians(const Factor& f, const FactorLinearization& lin, double h = 1e-6) {
  std::vector<Eigen::MatrixXd> out;
  for (ParamBlock* p : lin.vertices) {
    const int d = p->tangentDim();
    Eigen::MatrixXd J(f.residualDim(), d);
    for (int k = 0; k < d; ++k) {
      std::vector<double> delta(d, 0.0);
      auto* v = p->g2oVertex();
      v->push();
      delta[k] = h;
      v->oplus(delta.data());
      const Eigen::VectorXd rp = f.residualNow();
      v->pop();
      v->push();
      delta[k] = -h;
      v->oplus(delta.data());
      const Eigen::VectorXd rm = f.residualNow();
      v->pop();
      J.col(k) = (rp - rm) / (2 * h);
    }
    out.push_back(J);
  }
  return out;
}

}  // namespace pandora::test
