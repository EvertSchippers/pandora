// Per-factor tests: Jacobian against numeric differentiation (driven by the registry, so a newly
// registered factor is covered automatically), zero residual at ground truth, and the expected
// residual for a known perturbation.
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_floating_point.hpp>

#include "factors/track_bearing.h"
#include "mini_world.h"

using namespace pandora;
using namespace pandora::test;
using Catch::Matchers::WithinAbs;
using nlohmann::json;

namespace {

void checkJacobian(const Factor& f, double tol = 2e-5) {
  const FactorLinearization lin = linearize(f);
  const auto num = numericJacobians(f, lin);
  REQUIRE(lin.residual.size() == f.residualDim());
  for (size_t i = 0; i < lin.vertices.size(); ++i) {
    INFO("vertex " << i << "\nanalytic\n" << lin.jacobians[i] << "\nnumeric\n" << num[i]);
    REQUIRE((lin.jacobians[i] - num[i]).norm() <= tol * std::max(1.0, num[i].norm()));
  }
}

// Builds valid random parameters for any registered factor from its declared fields.
std::unique_ptr<Factor> randomFactor(MiniWorld& w, const std::string& type, const FactorInfo& info) {
  for (const char* feature : {"pt", "ln", "cyl"}) {
    json j;
    int frame = 0, object = 0;
    for (const FieldSpec& f : info.fields) {
      if (f.kind == "frame") j[f.name] = "f" + std::to_string(frame++);
      else if (f.kind == "feature") j[f.name] = feature;
      else if (f.kind == "object") j[f.name] = "o" + std::to_string(object++ % 2);
      else if (f.kind == "vec3") j[f.name] = jv(w.rvec(1.0));
      else if (f.kind == "bearing") j[f.name] = jv(w.rvec(1.0).normalized());
      else if (f.kind == "positive") j[f.name] = w.uni(0.5, 1.5);
      else j[f.name] = w.uni(-0.5, 0.5);
    }
    try {
      return w.make(type, j);
    } catch (const ProblemError&) {
      // wrong feature type for this factor: try the next one
    }
  }
  FAIL("could not build factor " << type);
  return nullptr;
}

// rotate b by alpha towards the unit vector m (m ⟂ b)
Vec3 tilt(const Vec3& b, const Vec3& m, double alpha) { return std::cos(alpha) * b + std::sin(alpha) * m; }

}  // namespace

TEST_CASE("Jacobians of every registered factor match numeric differentiation", "[factors]") {
  int checked = 0;
  for (const auto& [type, entry] : FactorRegistry::instance().entries()) {
    if (!entry.create) continue;
    for (unsigned seed = 1; seed <= 5; ++seed) {
      MiniWorld w(seed);
      // free feature geometry takes part in the check as well
      auto f = randomFactor(w, type, entry.info);
      INFO("factor " << type << " seed " << seed);
      REQUIRE(f->residualDim() == entry.info.residual_dim);
      checkJacobian(*f);
      ++checked;
    }
  }
  REQUIRE(checked >= 11 * 5);
}

TEST_CASE("the registry lists the v1 factors and rejects unknown types", "[factors]") {
  const auto types = FactorRegistry::instance().types(true);
  for (const char* t : {"track_bearing", "point_feature", "edge_line", "cylinder_silhouette", "camera_position",
                        "camera_tilt", "camera_yaw", "scale_distance", "level_prior", "yaw_walk_prior",
                        "motion_smoothness_prior"})
    REQUIRE(std::count(types.begin(), types.end(), t) == 1);
  try {
    FactorRegistry::instance().get("warp_drive");
    FAIL("expected ProblemError");
  } catch (const ProblemError& e) {
    const std::string msg = e.what();
    REQUIRE(msg.find("unknown factor type 'warp_drive'") != std::string::npos);
    REQUIRE(msg.find("supported types:") != std::string::npos);
    REQUIRE(msg.find("cylinder_silhouette") != std::string::npos);
  }
  REQUIRE_THROWS_AS(FactorRegistry::instance().get("track_bearing"), ProblemError);  // implicit
}

TEST_CASE("point_feature", "[factors]") {
  MiniWorld w;
  const Vec3 p = w.objectPose("pt") * Vec3(0.3, -0.2, 0.5);
  const Vec3 b = w.bearingOf(1, p);
  const double sigma = 0.004;
  auto f = w.make("point_feature", {{"frame", "f1"}, {"feature", "pt"}, {"bearing", jv(b)}, {"sigma", sigma}});
  REQUIRE(f->residualNow().norm() < 1e-9);
  // observed bearing off by alpha: |r| = chord / sigma = 2 sin(alpha/2) / sigma
  Vec3 e1, e2;
  tangentBasis(b, e1, e2);
  const double alpha = 0.01;
  auto g = w.make("point_feature", {{"frame", "f1"}, {"feature", "pt"}, {"bearing", jv(tilt(b, e1, alpha))}, {"sigma", sigma}});
  REQUIRE_THAT(g->residualNow().norm(), WithinAbs(2 * std::sin(alpha / 2) / sigma, 1e-9));
  // a point behind the camera is not mistaken for one in front (360° safe)
  auto back = w.make("point_feature", {{"frame", "f1"}, {"feature", "pt"}, {"bearing", jv(Vec3(-b))}, {"sigma", sigma}});
  REQUIRE_THAT(back->residualNow().norm(), WithinAbs(2.0 / sigma, 1e-6));
  REQUIRE_THROWS_AS(w.make("point_feature", {{"frame", "f1"}, {"feature", "ln"}, {"bearing", jv(b)}, {"sigma", sigma}}), ProblemError);
  REQUIRE_THROWS_AS(w.make("point_feature", {{"frame", "f1"}, {"feature", "pt"}, {"bearing", jv(b)}, {"sigma", 0.0}}), ProblemError);
}

TEST_CASE("edge_line", "[factors]") {
  MiniWorld w;
  const Pose To = w.objectPose("ln");
  const Vec3 P(0.1, 0.2, -0.3), D = Vec3(0.2, 0.3, 0.9).normalized();
  const Vec3 b0 = w.bearingOf(0, To * (P + 0.4 * D)), b1 = w.bearingOf(0, To * (P - 1.3 * D));
  const double sigma = 0.002;
  auto f = w.make("edge_line", {{"frame", "f0"}, {"feature", "ln"}, {"bearing_start", jv(b0)}, {"bearing_end", jv(b1)}, {"sigma", sigma}});
  REQUIRE(f->residualNow().norm() < 1e-9);
  // any two points of the line give zero, in either order
  auto f2 = w.make("edge_line", {{"frame", "f0"}, {"feature", "ln"}, {"bearing_start", jv(b1)}, {"bearing_end", jv(w.bearingOf(0, To * (P + 7.0 * D)))}, {"sigma", sigma}});
  REQUIRE(f2->residualNow().norm() < 1e-9);
  // start bearing lifted out of the viewing plane by alpha: r = [±sin(alpha), 0] / sigma
  const Vec3 n = b0.cross(b1).normalized();
  const double alpha = 0.003;
  auto g = w.make("edge_line", {{"frame", "f0"}, {"feature", "ln"}, {"bearing_start", jv(tilt(b0, n, alpha))}, {"bearing_end", jv(b1)}, {"sigma", sigma}});
  const Eigen::VectorXd r = g->residualNow();
  REQUIRE_THAT(std::abs(r(0)), WithinAbs(std::sin(alpha) / sigma, 1e-9));
  REQUIRE_THAT(r(1), WithinAbs(0.0, 1e-9));
  REQUIRE_THROWS_AS(w.make("edge_line", {{"frame", "f0"}, {"feature", "ln"}, {"bearing_start", jv(b0)}, {"bearing_end", jv(b0)}, {"sigma", sigma}}), ProblemError);
}

TEST_CASE("cylinder_silhouette", "[factors]") {
  MiniWorld w;
  const Pose To = w.objectPose("cyl");
  const Vec3 O(0.2, -0.1, 0.0), A = Vec3(0.1, -0.2, 1.0).normalized();
  const double rho = 0.25, sigma = 0.002;
  // put the camera well outside the cylinder
  Pose cam = w.worldPose(2);
  cam.t = To * (O + Vec3(3.0, 1.0, 0.5));
  w.setWorldPose(2, cam);
  // independent construction of the two tangent planes through the camera centre
  const Vec3 a = To.R * A, rel = To * O - cam.t;
  const Vec3 o = rel - a * a.dot(rel);
  const double h = o.norm();
  const Vec3 u = o / h, v = a.cross(u);
  for (double side : {1.0, -1.0}) {
    const double c = rho / h, s = side * std::sqrt(1 - c * c);
    const Vec3 m = c * u + s * v;                 // normal of the tangent plane (world)
    const Vec3 q = cam.t + o - rho * m;           // a point of tangency
    REQUIRE_THAT(m.dot(q - cam.t), WithinAbs(0.0, 1e-12));              // plane contains the camera
    REQUIRE_THAT((q - (cam.t + o)).norm(), WithinAbs(rho, 1e-12));      // q is on the cylinder
    const Vec3 b0 = w.bearingOf(2, q + 0.7 * a), b1 = w.bearingOf(2, q - 0.9 * a);
    auto f = w.make("cylinder_silhouette", {{"frame", "f2"}, {"feature", "cyl"}, {"bearing_start", jv(b0)}, {"bearing_end", jv(b1)}, {"sigma", sigma}});
    INFO("side " << side);
    REQUIRE(f->residualNow().norm() < 1e-8);
    // end bearing lifted off the tangent plane by alpha (away from the other silhouette)
    const Vec3 n = cam.R.transpose() * m;
    const double alpha = 0.002;
    auto g = w.make("cylinder_silhouette", {{"frame", "f2"}, {"feature", "cyl"}, {"bearing_start", jv(b0)}, {"bearing_end", jv(tilt(b1, n, alpha))}, {"sigma", sigma}});
    const Eigen::VectorXd r = g->residualNow();
    REQUIRE_THAT(r(0), WithinAbs(0.0, 1e-8));
    REQUIRE_THAT(std::abs(r(1)), WithinAbs(std::sin(alpha) / sigma, 1e-8));
  }
  // a wrong radius is seen: the viewing plane is no longer tangent
  const double c = rho / h, s = std::sqrt(1 - c * c);
  const Vec3 q = cam.t + o - rho * (c * u + s * v);
  const Vec3 p1 = q + 0.7 * a;
  auto f = w.make("cylinder_silhouette", {{"frame", "f2"}, {"feature", "cyl"}, {"bearing_start", jv(w.bearingOf(2, q))}, {"bearing_end", jv(w.bearingOf(2, p1))}, {"sigma", sigma}});
  auto* geom = w.features.at("cyl").second.get();
  geom->fromJson({{"origin", jv(O)}, {"axis", jv(A)}, {"radius", rho * 1.2}});
  // The angular half-width of the silhouette is asin(rho/h): the tangent plane turns about the
  // axis by the change of it. A bearing at angle theta from the axis is then sin(theta) *
  // sin(change) away from the plane; the bearing of q is perpendicular to the axis.
  const double turn = std::sin(std::asin(1.2 * rho / h) - std::asin(rho / h));
  const double sin_theta1 = (p1 - cam.t).normalized().cross(a).norm();
  const Eigen::VectorXd r = f->residualNow();
  REQUIRE_THAT(std::abs(r(0)), WithinAbs(turn / sigma, 1e-6));
  REQUIRE_THAT(std::abs(r(1)), WithinAbs(turn * sin_theta1 / sigma, 1e-6));
}

TEST_CASE("camera_position", "[factors]") {
  MiniWorld w;
  const Vec3 c = w.worldPose(3).t;
  auto f = w.make("camera_position", {{"frame", "f3"}, {"position", jv(c)}, {"sigma", 0.05}});
  REQUIRE(f->residualNow().norm() < 1e-9);
  const Vec3 d(0.1, -0.2, 0.05);
  auto g = w.make("camera_position", {{"frame", "f3"}, {"position", jv(c + d)}, {"sigma", 0.05}});
  REQUIRE((g->residualNow() + d / 0.05).norm() < 1e-9);
}

TEST_CASE("camera_tilt, camera_yaw, level_prior and yaw_walk_prior use the contract angles", "[factors]") {
  MiniWorld w;
  const double yaw = 2.1, pitch = 0.25, roll = -0.15, sigma = 0.01;
  w.setWorldPose(0, Pose{rotationFromYawPitchRoll(yaw, pitch, roll), Vec3(1, 2, 3)});
  auto tilt0 = w.make("camera_tilt", {{"frame", "f0"}, {"pitch", pitch}, {"roll", roll}, {"sigma", sigma}});
  REQUIRE(tilt0->residualNow().norm() < 1e-9);
  auto tilt1 = w.make("camera_tilt", {{"frame", "f0"}, {"pitch", pitch - 0.02}, {"roll", roll + 0.03}, {"sigma", sigma}});
  REQUIRE((tilt1->residualNow() - Eigen::Vector2d(0.02, -0.03) / sigma).norm() < 1e-9);

  auto yaw0 = w.make("camera_yaw", {{"frame", "f0"}, {"yaw", yaw}, {"sigma", sigma}});
  REQUIRE(std::abs(yaw0->residualNow()(0)) < 1e-9);
  // wrap-around: an observation of yaw - 2 pi + 0.01 is 0.01 away, not 2 pi
  auto yaw1 = w.make("camera_yaw", {{"frame", "f0"}, {"yaw", yaw - 2 * M_PI + 0.01}, {"sigma", sigma}});
  REQUIRE_THAT(yaw1->residualNow()(0), WithinAbs(-0.01 / sigma, 1e-9));

  auto level = w.make("level_prior", {{"frame", "f0"}, {"sigma", sigma}});
  REQUIRE((level->residualNow() - Eigen::Vector2d(pitch, roll) / sigma).norm() < 1e-9);
  w.setWorldPose(0, Pose{rotationFromYawPitchRoll(yaw, 0, 0), Vec3(1, 2, 3)});
  REQUIRE(level->residualNow().norm() < 1e-9);

  // yaw walk across two trails
  w.setWorldPose(3, Pose{rotationFromYawPitchRoll(yaw + 0.04, 0.1, 0.05), Vec3(-1, 0, 2)});
  auto walk = w.make("yaw_walk_prior", {{"frame_a", "f0"}, {"frame_b", "f3"}, {"sigma", sigma}});
  REQUIRE_THAT(walk->residualNow()(0), WithinAbs(0.04 / sigma, 1e-9));
  w.setWorldPose(1, Pose{rotationFromYawPitchRoll(yaw, -0.2, 0.1), Vec3(0, 0, 0)});
  auto same = w.make("yaw_walk_prior", {{"frame_a", "f0"}, {"frame_b", "f1"}, {"sigma", sigma}});
  REQUIRE_THAT(same->residualNow()(0), WithinAbs(0.0, 1e-9));
  checkJacobian(*same);  // trail vertex shared by both frames
}

TEST_CASE("scale_distance", "[factors]") {
  MiniWorld w;
  const Vec3 oa(0.1, 0.2, 0.3), ob(-0.5, 0.4, 0.0);
  const double d = (w.objects[0].pose() * oa - w.objects[1].pose() * ob).norm();
  auto f = w.make("scale_distance", {{"object_a", "o0"}, {"offset_a", jv(oa)}, {"object_b", "o1"}, {"offset_b", jv(ob)}, {"distance", d}, {"sigma", 0.01}});
  REQUIRE(std::abs(f->residualNow()(0)) < 1e-9);
  auto g = w.make("scale_distance", {{"object_a", "o0"}, {"offset_a", jv(oa)}, {"object_b", "o1"}, {"offset_b", jv(ob)}, {"distance", d + 0.05}, {"sigma", 0.01}});
  REQUIRE_THAT(g->residualNow()(0), WithinAbs(-5.0, 1e-9));
  REQUIRE_THROWS_AS(w.make("scale_distance", {{"object_a", "o0"}, {"offset_a", jv(oa)}, {"object_b", "nope"}, {"offset_b", jv(ob)}, {"distance", d}, {"sigma", 0.01}}), ProblemError);
}

TEST_CASE("motion_smoothness_prior", "[factors]") {
  MiniWorld w;
  const Vec3 p0(1, 2, 3), v(0.3, -0.1, 0.05);
  for (int k = 0; k < 3; ++k) w.frames[k].setPose(Pose{w.rrot(), p0 + double(k) * v});
  auto f = w.make("motion_smoothness_prior", {{"frame_a", "f0"}, {"frame_b", "f1"}, {"frame_c", "f2"}, {"sigma", 0.2}});
  REQUIRE(f->residualNow().norm() < 1e-9);
  const Vec3 d(0.1, 0.0, -0.2);
  w.frames[1].setPose(Pose{w.rrot(), p0 + v + d});
  REQUIRE((f->residualNow() + 2.0 * d / 0.2).norm() < 1e-9);
  // frames of different trails are rejected
  REQUIRE_THROWS_AS(w.make("motion_smoothness_prior", {{"frame_a", "f0"}, {"frame_b", "f1"}, {"frame_c", "f3"}, {"sigma", 0.2}}), ProblemError);
}

TEST_CASE("track_bearing: analytic Jacobian, zero at truth, chord for a known error", "[factors]") {
  MiniWorld w;
  FrameVertex& fv = w.frames[0];
  LandmarkVertex lm;
  lm.setId(1000);
  const Vec3 X = fv.pose() * Vec3(0.4, -0.3, 5.0);
  lm.setEstimate(X);
  const Vec3 b = (fv.pose().inverse() * X).normalized();
  const double sigma = 0.003;

  TrackBearingEdge exact(&fv, &lm, b, sigma);
  exact.computeError();
  REQUIRE(exact.chi2() < 1e-18);

  Vec3 e1, e2;
  tangentBasis(b, e1, e2);
  const double alpha = 0.02;
  TrackBearingEdge e(&fv, &lm, tilt(b, e1, alpha), sigma);
  e.computeError();
  REQUIRE_THAT(std::sqrt(e.chi2()), WithinAbs(2 * std::sin(alpha / 2) / sigma, 1e-9));

  // Jacobians vs central differences through the vertices' oplus
  double jac_frame[18], jac_lm[9];
  g2o::JacobianWorkspace ws;
  ws.updateSize(&e);
  ws.allocate();
  e.linearizeOplus(ws);
  (void)jac_frame;
  (void)jac_lm;
  const double h = 1e-6;
  auto numeric = [&](g2o::OptimizableGraph::Vertex* v, int dim) {
    Eigen::MatrixXd J(3, dim);
    for (int k = 0; k < dim; ++k) {
      std::vector<double> d(dim, 0.0);
      v->push();
      d[k] = h;
      v->oplus(d.data());
      e.computeError();
      const Vec3 rp = e.error();
      v->pop();
      v->push();
      d[k] = -h;
      v->oplus(d.data());
      e.computeError();
      const Vec3 rm = e.error();
      v->pop();
      J.col(k) = (rp - rm) / (2 * h);
    }
    return J;
  };
  const Eigen::MatrixXd nf = numeric(&fv, 6), nl = numeric(&lm, 3);
  REQUIRE((e.jacobianOplusXi() - nf).norm() < 1e-6 * std::max(1.0, nf.norm()));
  REQUIRE((e.jacobianOplusXj() - nl).norm() < 1e-6 * std::max(1.0, nl.norm()));
}
