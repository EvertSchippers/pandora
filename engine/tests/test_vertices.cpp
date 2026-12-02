#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_floating_point.hpp>

#include <set>

#include "mini_world.h"

using namespace pandora;
using Catch::Matchers::WithinAbs;

namespace {

Eigen::VectorXd ambient(const ParamBlock& p) {
  Eigen::VectorXd x(p.ambientDim());
  p.getAmbient(x.data());
  return x;
}

// plusJacobian must equal d(ambient(oplus(delta)))/d(delta) at 0.
void checkPlusJacobian(ParamBlock& p) {
  const int a = p.ambientDim(), d = p.tangentDim();
  Eigen::Matrix<double, Eigen::Dynamic, Eigen::Dynamic, Eigen::RowMajor> J(a, d);
  p.plusJacobian(J.data());
  const double h = 1e-6;
  for (int k = 0; k < d; ++k) {
    std::vector<double> delta(d, 0.0);
    auto* v = p.g2oVertex();
    v->push();
    delta[k] = h;
    v->oplus(delta.data());
    const Eigen::VectorXd xp = ambient(p);
    v->pop();
    v->push();
    delta[k] = -h;
    v->oplus(delta.data());
    const Eigen::VectorXd xm = ambient(p);
    v->pop();
    const Eigen::VectorXd num = (xp - xm) / (2 * h);
    INFO("tangent direction " << k);
    REQUIRE((num - J.col(k)).norm() < 1e-7 * std::max(1.0, num.norm()));
  }
}

}  // namespace

TEST_CASE("vertex plus Jacobians match numeric differentiation", "[vertices]") {
  test::MiniWorld w(3);
  SECTION("trail") { checkPlusJacobian(w.trails[0]); }
  SECTION("frame") { checkPlusJacobian(w.frames[1]); }
  SECTION("object") { checkPlusJacobian(w.objects[1]); }
  SECTION("landmark") {
    LandmarkVertex l;
    l.setEstimate(Vec3(1, 2, 3));
    checkPlusJacobian(l);
  }
  SECTION("feature geometries") {
    for (auto& [id, f] : w.features) {
      INFO("feature " << id);
      checkPlusJacobian(*f.second->block());
    }
  }
}

TEST_CASE("every vertex type is registered", "[vertices]") {
  const auto desc = VertexRegistry::instance().describe();
  std::set<std::string> names;
  for (const auto& d : desc) names.insert(d.at("type").get<std::string>());
  for (const char* n : {"trail", "frame", "object", "landmark", "point_feature", "edge_line", "cylinder_silhouette"})
    REQUIRE(names.count(n) == 1);
}

TEST_CASE("geometry conventions of the contract", "[geometry]") {
  // yaw/pitch/roll round trip
  const double yaw = 0.7, pitch = -0.3, roll = 0.2;
  const Mat3 R = rotationFromYawPitchRoll(yaw, pitch, roll);
  REQUIRE_THAT((R.transpose() * R - Mat3::Identity()).norm(), WithinAbs(0, 1e-12));
  REQUIRE_THAT(R.determinant(), WithinAbs(1, 1e-12));
  REQUIRE_THAT(yawOf<double>(R), WithinAbs(yaw, 1e-12));
  REQUIRE_THAT(pitchOf<double>(R), WithinAbs(pitch, 1e-12));
  REQUIRE_THAT(rollOf<double>(R), WithinAbs(roll, 1e-12));
  // level camera heading +X: forward = +X, right = -Y, down = -Z
  const Mat3 L = rotationFromYawPitchRoll(0, 0, 0);
  REQUIRE((L.col(2) - Vec3(1, 0, 0)).norm() < 1e-12);
  REQUIRE((L.col(0) - Vec3(0, -1, 0)).norm() < 1e-12);
  REQUIRE((L.col(1) - Vec3(0, 0, -1)).norm() < 1e-12);
  // forward above the horizon is positive pitch; right side down is positive roll
  REQUIRE(rotationFromYawPitchRoll(0, 0.1, 0).col(2).z() > 0);
  REQUIRE(rotationFromYawPitchRoll(0, 0, 0.1).col(0).z() < 0);

  // similarity action and composition: T_world_frame = S_world_trail ∘ T_trail_frame
  const Sim3 S{expSO3(Vec3(0.1, -0.4, 0.8)), Vec3(1, 2, 3), 2.5};
  const Pose T{expSO3(Vec3(-0.3, 0.2, 0.5)), Vec3(0.4, -0.6, 0.9)};
  const Vec3 p(0.3, 0.1, -0.7);
  REQUIRE((S * p - (2.5 * (S.R * p) + S.t)).norm() < 1e-12);
  const Pose W = S.compose(T);
  REQUIRE((W.R - S.R * T.R).norm() < 1e-12);
  REQUIRE((W.t - (S.s * (S.R * T.t) + S.t)).norm() < 1e-12);
  REQUIRE(((S * S.inverse()) * p - p).norm() < 1e-12);

  // autodiff view of the same thing
  double trail[8], frame[7];
  TrailVertex tv;
  tv.setSim3(S);
  tv.getAmbient(trail);
  FrameVertex fv;
  fv.setPose(T);
  fv.getAmbient(frame);
  const WorldPoseT<double> wp(trail, frame);
  REQUIRE((wp.R - W.R).norm() < 1e-12);
  REQUIRE((wp.c - W.t).norm() < 1e-12);
}

TEST_CASE("world transforms move world-anchored vertices consistently", "[vertices]") {
  test::MiniWorld w(5);
  const Sim3 G{expSO3(Vec3(0.2, 0.1, -0.3)), Vec3(0.5, -1, 2), 1.7};
  const Pose before = w.worldPose(0);
  const Pose obj = w.objects[0].pose();
  w.trails[0].applyWorldTransform(G);
  w.objects[0].applyWorldTransform(G);
  const Pose after = w.worldPose(0);
  REQUIRE((after.t - G * before.t).norm() < 1e-9);
  REQUIRE((after.R - G.R * before.R).norm() < 1e-9);
  REQUIRE((w.objects[0].pose().t - G * obj.t).norm() < 1e-9);
}

TEST_CASE("umeyama recovers a similarity and rejects collinear points", "[geometry]") {
  const Sim3 S{expSO3(Vec3(0.4, -0.2, 1.1)), Vec3(3, -2, 1), 0.37};
  std::vector<Vec3> src = {{0, 0, 0}, {1, 0, 0}, {0, 2, 0}, {0.3, 0.4, 1.5}}, dst;
  for (const auto& p : src) dst.push_back(S * p);
  Sim3 X;
  REQUIRE(umeyama(src, dst, true, X));
  REQUIRE_THAT(X.s, WithinAbs(S.s, 1e-9));
  REQUIRE((X.R - S.R).norm() < 1e-9);
  REQUIRE((X.t - S.t).norm() < 1e-9);
  std::vector<Vec3> line = {{0, 0, 0}, {1, 1, 1}, {2, 2, 2}};
  REQUIRE_FALSE(umeyama(line, line, true, X));
}
