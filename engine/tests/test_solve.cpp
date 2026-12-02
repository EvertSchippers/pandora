// End-to-end recovery tests against synthetic ground truth (up to the gauge the observations
// leave free). Tolerances are documented next to each test; the scenes use 0.5 px noise on
// tracks and annotations (1.6 mrad for the 1920 px equirect camera, 0.6 mrad for the pinhole).
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_floating_point.hpp>

#include <Eigen/Eigenvalues>
#include <map>

#include "solve_helpers.h"

using namespace pandora;
using namespace pandora::test;
using Catch::Matchers::WithinAbs;
using nlohmann::json;

namespace {

json withoutTiming(json s) {
  s["summary"].erase("time_s");
  return s;
}

// Copies poses of a solution into a problem, as the server does for a warm re-solve.
void feedBack(json& problem, const json& solution) {
  std::map<std::string, json> pose;
  for (const json& f : solution.at("frames")) pose[f.at("id")] = f.at("T_trail_frame");
  for (json& t : problem["trails"]) {
    for (const json& st : solution.at("trails"))
      if (st.at("id") == t.at("id")) t["S_world_trail"] = st.at("S_world_trail");
    for (json& f : t["frames"]) f["T_trail_frame"] = pose.at(f.at("id"));
  }
  for (json& o : problem["objects"])
    for (const json& so : solution.at("objects"))
      if (so.at("id") == o.at("id")) o["T_world_object"] = so.at("T_world_object");
}

}  // namespace

// Tolerances: world-anchored by 3 camera positions per trail (sigma 5 cm):
//   absolute: rms position < 0.15 m, rms rotation < 0.03 rad
//   shape (after a free similarity): rms position < 0.04 m, rms rotation < 0.006 rad
TEST_CASE("solve recovers ground truth for every motion type and camera model", "[solve]") {
  for (const char* camera : {"equirect_360", "pinhole"})
    for (const char* motion : {"stable_level", "stable_yaw", "handheld"}) {
      synth::SceneConfig c;
      c.camera_model = camera;
      c.motion = motion;
      c.trails = 2;
      c.frames_per_trail = 30;
      c.tracks_per_frame = 120;
      c.camera_positions = 3;
      c.motion_priors = true;
      c.seed = 11;
      const Run r = solveScene(std::string("recover_") + camera + "_" + motion, c);
      INFO(camera << " / " << motion << ": " << r.solution.at("summary").dump());
      REQUIRE(r.solution.at("status") == "converged");
      REQUIRE(r.solution.at("frames").size() == 60);
      REQUIRE_FALSE(hasNote(r.solution, "arbitrary"));
      const auto abs = synth::comparePoses(r.solution, r.scene.truth, synth::Gauge::kNone);
      const auto shape = synth::comparePoses(r.solution, r.scene.truth, synth::Gauge::kSimilarity);
      CAPTURE(abs.rms_position, abs.rms_rotation, shape.rms_position, shape.rms_rotation);
      REQUIRE(abs.frames == 60);
      REQUIRE(abs.rms_position < 0.15);
      REQUIRE(abs.rms_rotation < 0.03);
      REQUIRE(shape.rms_position < 0.04);
      REQUIRE(shape.rms_rotation < 0.006);
      // every explicit factor is reported with its residual
      REQUIRE(r.solution.at("factors").size() == r.scene.problem.at("factors").size());
    }
}

// Three trails, no world reference at all: they are tied together only by the annotations of
// six points. Tolerance after a free similarity: rms position < 0.12 m, rms rotation < 0.02 rad.
TEST_CASE("several trails are tied together by annotations alone", "[solve]") {
  for (const char* camera : {"equirect_360", "pinhole"}) {
    synth::SceneConfig c;
    c.camera_model = camera;
    c.trails = 3;
    c.frames_per_trail = 30;
    c.tracks_per_frame = 120;
    c.seed = 5;
    const Run r = solveScene(std::string("tied_") + camera, c);
    INFO(camera);
    REQUIRE(r.solution.at("status") == "converged");
    const auto e = synth::comparePoses(r.solution, r.scene.truth, synth::Gauge::kSimilarity);
    CAPTURE(e.rms_position, e.rms_rotation, e.max_position);
    REQUIRE(e.frames == 90);
    REQUIRE(e.rms_position < 0.12);
    REQUIRE(e.rms_rotation < 0.02);
    REQUIRE(hasNote(r.solution, "scale is arbitrary"));
    // one component: notes are not split per trail
    REQUIRE_FALSE(hasNote(r.solution, "trail t0:"));
  }
}

// The absolute scale comes from a single scale_distance observation (sigma 1 cm over a few
// metres). Tolerance: scale within 3 %, rigid-aligned rms position < 0.15 m.
TEST_CASE("scale is recovered from one scale observation", "[solve]") {
  synth::SceneConfig c;
  c.trails = 2;
  c.frames_per_trail = 30;
  c.tracks_per_frame = 120;
  c.scale_observation = true;
  c.seed = 3;
  const Run r = solveScene("scale_observation", c);
  REQUIRE(r.solution.at("status") == "converged");
  REQUIRE_FALSE(hasNote(r.solution, "scale is arbitrary"));
  const auto sim = synth::comparePoses(r.solution, r.scene.truth, synth::Gauge::kSimilarity);
  const auto rigid = synth::comparePoses(r.solution, r.scene.truth, synth::Gauge::kRigid);
  CAPTURE(sim.scale, rigid.rms_position);
  REQUIRE_THAT(sim.scale, WithinAbs(1.0, 0.03));
  REQUIRE(rigid.rms_position < 0.15);
  // the scale factor itself is honoured
  for (const json& f : r.solution.at("factors"))
    if (f.at("type") == "scale_distance") REQUIRE(f.at("chi2").get<double>() < 9.0);
  // and without it the engine says so
  c.scale_observation = false;
  REQUIRE(hasNote(solveScene("scale_observation_none", c).solution, "scale is arbitrary"));
}

TEST_CASE("line and cylinder annotations constrain the solution", "[solve]") {
  synth::SceneConfig c;
  c.trails = 2;
  c.frames_per_trail = 30;
  c.tracks_per_frame = 120;
  c.point_objects = 3;
  c.line_object = c.cylinder_object = c.box_object = true;
  c.annotations_per_trail = 4;
  const Run r = solveScene("line_cylinder", c);
  REQUIRE(r.solution.at("status") == "converged");
  const auto e = synth::comparePoses(r.solution, r.scene.truth, synth::Gauge::kRigid);
  CAPTURE(e.rms_position, e.rms_rotation);
  REQUIRE(e.rms_position < 0.15);
  REQUIRE(e.rms_rotation < 0.02);
  // the annotations are consistent with the solution: no gross residuals
  int line_like = 0;
  for (const json& f : r.solution.at("factors"))
    if (f.at("type") == "edge_line" || f.at("type") == "cylinder_silhouette") {
      ++line_like;
      REQUIRE(f.at("chi2").get<double>() < 25.0);
    }
  REQUIRE(line_like >= 12);
  // the cylinder axis ends up where it is: compare the axis line in world
  std::map<std::string, Pose> est, truth;
  for (const json& o : r.solution.at("objects")) est[o.at("id")] = poseFromJson(o.at("T_world_object"), "p");
  for (const json& o : r.scene.truth.at("objects")) truth[o.at("id")] = poseFromJson(o.at("T_world_object"), "p");
  // bring the estimate into the truth frame with the rigid transform that aligns the box
  const Pose G = truth.at("box") * est.at("box").inverse();
  const Vec3 axis_est = G.R * est.at("pole").R * Vec3::UnitZ(), axis_true = truth.at("pole").R * Vec3::UnitZ();
  REQUIRE(axis_est.cross(axis_true).norm() < 0.08);
  const Vec3 d = G * est.at("pole").t - truth.at("pole").t;
  REQUIRE((d - axis_true * axis_true.dot(d)).norm() < 0.12);  // distance between the axes
}

TEST_CASE("a bad annotation stands out in the residual report; outlier tracks are tolerated", "[solve]") {
  synth::SceneConfig c;
  c.trails = 1;
  c.frames_per_trail = 40;
  c.tracks_per_frame = 150;
  c.camera_positions = 4;
  c.annotations_per_trail = 6;  // enough sightings for one wrong click to be identifiable
  c.outlier_ratio = 0.10;
  std::string bad_id;
  const Run r = solveScene("outliers", c, [&](json& p) {
    for (json& f : p["factors"])
      if (f.at("type") == "point_feature") {
        // the user clicked 3 degrees off
        Vec3 b(f["bearing"][0], f["bearing"][1], f["bearing"][2]);
        Vec3 e1, e2;
        tangentBasis(b, e1, e2);
        b = (b + std::tan(0.05) * e1).normalized();
        f["bearing"] = {b.x(), b.y(), b.z()};
        bad_id = f.at("id");
        break;
      }
  });
  REQUIRE(r.solution.at("status") == "converged");
  // shape of the trajectory (the absolute frame hangs on four noisy positions)
  const auto e = synth::comparePoses(r.solution, r.scene.truth, synth::Gauge::kSimilarity);
  CAPTURE(e.rms_position, e.rms_rotation);
  REQUIRE(e.rms_position < 0.04);
  REQUIRE(e.rms_rotation < 0.006);
  double worst = 0, bad = 0;
  std::string worst_id;
  for (const json& f : r.solution.at("factors")) {
    if (f.at("id") == bad_id) bad = f.at("chi2");
    if (f.at("chi2").get<double>() > worst) {
      worst = f.at("chi2");
      worst_id = f.at("id");
    }
  }
  REQUIRE(worst_id == bad_id);
  REQUIRE(bad > 100.0);
}

TEST_CASE("free feature geometry is estimated; a fixed object anchors the world", "[solve]") {
  synth::SceneConfig c;
  c.trails = 2;
  c.frames_per_trail = 30;
  c.tracks_per_frame = 120;
  c.box_object = true;
  c.annotations_per_trail = 5;
  json box_truth;
  const Run r = solveScene("free_feature", c, [&](json& p) {
    for (json& f : p["features"])
      if (f.at("id") == "box_c3") {  // true offset (0, 0, 1)
        f["free"] = true;
        f["geometry"] = {{"offset", {0.2, -0.15, 0.7}}};
      }
  });
  REQUIRE(r.solution.at("status") == "converged");
  bool found = false;
  for (const json& f : r.solution.at("features"))
    if (f.at("id") == "box_c3") {
      const json o = f.at("geometry").at("offset");
      const Vec3 est(o[0], o[1], o[2]);
      CAPTURE(est.transpose());
      REQUIRE((est - Vec3(0, 0, 1)).norm() < 0.06);
      found = true;
    }
  REQUIRE(found);

  // Same scene, box pose given and fixed: the solution is in the world frame without any
  // camera observation. Tolerance: rms position < 0.2 m (lever arm of a 1 m box seen from 11 m).
  const Run w = solveScene("fixed_object", c, [&](json& p) {
    for (json& o : p["objects"])
      if (o.at("id") == "box") {
        o["fixed"] = true;
        for (const json& t : r.scene.truth.at("objects"))
          if (t.at("id") == "box") o["T_world_object"] = t.at("T_world_object");
      }
  });
  REQUIRE_FALSE(hasNote(w.solution, "arbitrary"));
  const auto e = synth::comparePoses(w.solution, w.scene.truth, synth::Gauge::kNone);
  CAPTURE(e.rms_position, e.rms_rotation);
  REQUIRE(e.rms_position < 0.2);
  REQUIRE(e.rms_rotation < 0.02);
}

TEST_CASE("warm start from a previous solution needs far fewer iterations", "[solve]") {
  synth::SceneConfig c;
  c.trails = 2;
  c.frames_per_trail = 40;
  c.tracks_per_frame = 150;
  c.camera_positions = 3;
  const Run cold = solveScene("warm_cold", c);
  REQUIRE(cold.solution.at("status") == "converged");

  json problem = cold.scene.problem;
  feedBack(problem, cold.solution);
  json extra = problem["factors"][0];
  extra["id"] = "added";
  problem["factors"].push_back(extra);
  const json warm = runSolve(parseProblem(problem, cold.dir));
  REQUIRE(warm.at("status") == "converged");
  CAPTURE(cold.solution.at("summary").dump(), warm.at("summary").dump());
  REQUIRE(warm.at("summary").at("iterations").get<int>() <= 4);
  const auto e = synth::comparePoses(warm, cold.scene.truth, synth::Gauge::kNone);
  const auto e0 = synth::comparePoses(cold.solution, cold.scene.truth, synth::Gauge::kNone);
  REQUIRE(e.rms_position < e0.rms_position + 0.01);

  // An identity S_world_trail (what the API reports before the first solve) echoed together
  // with init poses is not mistaken for a warm start: the trails still get aligned.
  json echoed = cold.scene.problem;
  feedBack(echoed, runInit(loadProblem(cold.dir + "/problem.json")));
  for (json& t : echoed["trails"]) REQUIRE(t.at("S_world_trail").at("s") == 1.0);
  const json first = runSolve(parseProblem(echoed, cold.dir));
  REQUIRE(first.at("status") == "converged");
  REQUIRE(synth::comparePoses(first, cold.scene.truth, synth::Gauge::kNone).rms_position < e0.rms_position + 0.02);

  // warm_start = false ignores the supplied S_world_trail / object poses and still gets there
  problem["options"]["warm_start"] = false;
  const json redo = runSolve(parseProblem(problem, cold.dir));
  REQUIRE(redo.at("status") == "converged");
  REQUIRE(synth::comparePoses(redo, cold.scene.truth, synth::Gauge::kNone).rms_position < e0.rms_position + 0.02);
}

TEST_CASE("a warm start that no longer fits the observations is discarded", "[solve]") {
  // What happens when the first solve had no world reference (arbitrary gauge) and the user then
  // adds camera positions: the fed-back S_world_trail / T_world_object live in another world
  // frame. Starting the optimisation there can end in a local minimum (objects turned the wrong
  // way under the robust kernel), so the engine must notice and align from scratch instead.
  synth::SceneConfig c;
  c.trails = 2;
  c.frames_per_trail = 40;
  c.tracks_per_frame = 150;
  c.camera_positions = 3;
  const Run cold = solveScene("warm_stale", c);
  REQUIRE(cold.solution.at("status") == "converged");
  const auto e0 = synth::comparePoses(cold.solution, cold.scene.truth, synth::Gauge::kNone);

  // the previous solution as seen from a different world frame: turned, moved and scaled, and
  // every object additionally turned about itself
  Sim3 G;
  G.R = expSO3(Vec3(0.4, -1.1, 2.0));
  G.t = Vec3(40.0, -25.0, 8.0);
  G.s = 3.0;
  json stale = cold.solution;
  for (json& t : stale["trails"]) t["S_world_trail"] = sim3ToJson(G * sim3FromJson(t.at("S_world_trail"), "S"));
  for (json& o : stale["objects"]) {
    Pose p = poseFromJson(o.at("T_world_object"), "T");
    p.R = G.R * p.R * expSO3(Vec3(0.0, 0.0, 2.5));
    p.t = G * p.t;
    o["T_world_object"] = poseToJson(p);
  }
  json problem = cold.scene.problem;
  feedBack(problem, stale);
  std::vector<std::string> diagnostics;
  RunHooks hooks;
  hooks.diagnostic = [&](const std::string& d) { diagnostics.push_back(d); };
  const json redo = runSolve(parseProblem(problem, cold.dir), hooks);
  REQUIRE(redo.at("status") == "converged");
  const auto e = synth::comparePoses(redo, cold.scene.truth, synth::Gauge::kNone);
  CAPTURE(e.rms_position, e0.rms_position, redo.at("summary").dump());
  REQUIRE(e.rms_position < e0.rms_position + 0.02);
  // from the stale placement itself the optimiser needs ~26 iterations for this scene
  REQUIRE(redo.at("summary").at("iterations").get<int>() <= 10);
  double worst = 0;
  for (const json& f : redo.at("factors")) worst = std::max(worst, f.at("chi2").get<double>());
  double worst0 = 0;
  for (const json& f : cold.solution.at("factors")) worst0 = std::max(worst0, f.at("chi2").get<double>());
  REQUIRE(worst < worst0 + 5.0);  // no annotation was left behind as an "outlier"
  bool said_so = false;
  for (const std::string& d : diagnostics) said_so = said_so || d.find("warm start discarded") != std::string::npos;
  REQUIRE(said_so);

  // a warm start that does fit is kept (and says nothing)
  json fits = cold.scene.problem;
  feedBack(fits, cold.solution);
  diagnostics.clear();
  REQUIRE(runSolve(parseProblem(fits, cold.dir), hooks).at("status") == "converged");
  for (const std::string& d : diagnostics) REQUIRE(d.find("warm start discarded") == std::string::npos);
}

TEST_CASE("supplied (perturbed) frame poses are used as the initialisation", "[solve]") {
  synth::SceneConfig c;
  c.trails = 2;
  c.frames_per_trail = 30;
  c.tracks_per_frame = 120;
  c.camera_positions = 3;
  c.supply_poses = true;  // truth perturbed by 0.02 rad / 0.02 m
  const Run r = solveScene("supplied_poses", c, [](json& p) {
    for (json& t : p["trails"]) t.erase("relative_poses");  // nothing else to initialise from
  });
  REQUIRE(r.solution.at("status") == "converged");
  const auto e = synth::comparePoses(r.solution, r.scene.truth, synth::Gauge::kNone);
  CAPTURE(e.rms_position, e.rms_rotation);
  REQUIRE(e.rms_position < 0.15);
  REQUIRE(e.rms_rotation < 0.03);
}

TEST_CASE("keyframe_stride: bundle adjustment on keyframes, pose-only refinement in between", "[solve]") {
  synth::SceneConfig c;
  c.trails = 2;
  c.frames_per_trail = 61;
  c.tracks_per_frame = 150;
  c.camera_positions = 3;
  c.keyframe_stride = 4;
  const Run r = solveScene("keyframes", c);
  REQUIRE(r.solution.at("status") == "converged");
  REQUIRE(r.solution.at("frames").size() == 122);  // every frame gets a pose
  REQUIRE(r.solution.at("summary").at("message").get<std::string>().find("keyframes") != std::string::npos);
  const auto e = synth::comparePoses(r.solution, r.scene.truth, synth::Gauge::kNone);
  const auto shape = synth::comparePoses(r.solution, r.scene.truth, synth::Gauge::kSimilarity);
  CAPTURE(e.rms_position, shape.rms_position, shape.max_position);
  REQUIRE(e.rms_position < 0.15);
  REQUIRE(shape.rms_position < 0.04);
  REQUIRE(shape.max_position < 0.12);
}

TEST_CASE("output is deterministic for a given problem and thread count", "[solve]") {
  synth::SceneConfig c;
  c.trails = 2;
  c.frames_per_trail = 20;
  c.tracks_per_frame = 80;
  c.camera_positions = 3;
  c.threads = 1;
  const Run a = solveScene("deterministic", c);
  const json b = runSolve(loadProblem(a.dir + "/problem.json"));
  REQUIRE(withoutTiming(a.solution) == withoutTiming(b));
}

TEST_CASE("optional pose covariances", "[solve]") {
  synth::SceneConfig c;
  c.trails = 1;
  c.frames_per_trail = 30;
  c.tracks_per_frame = 120;
  c.camera_positions = 3;
  const Run r = solveScene("covariance", c, [](json& p) { p["options"]["compute_covariance"] = true; });
  REQUIRE(r.solution.at("status") == "converged");
  int with = 0;
  double near = 0, far = 0;
  for (const json& f : r.solution.at("frames")) {
    if (!f.contains("covariance")) continue;  // the central (gauge) frame has none
    ++with;
    const auto cov = f.at("covariance").get<std::vector<double>>();
    REQUIRE(cov.size() == 36);
    Eigen::Map<const Eigen::Matrix<double, 6, 6, Eigen::RowMajor>> C(cov.data());
    REQUIRE((C - C.transpose()).norm() < 1e-9 * (1.0 + C.norm()));
    Eigen::SelfAdjointEigenSolver<Eigen::Matrix<double, 6, 6>> es(0.5 * (C + C.transpose()));
    REQUIRE(es.eigenvalues().minCoeff() > 0);
    // plausible size: rotation better than 0.6 deg, position better than half a trail unit
    for (int k = 0; k < 3; ++k) REQUIRE(std::sqrt(C(k, k)) < 0.01);
    for (int k = 3; k < 6; ++k) REQUIRE(std::sqrt(C(k, k)) < 0.5);
    const int index = f.at("index").get<int>();
    if (index == 14 || index == 16) near += C.block<3, 3>(3, 3).trace();
    if (index == 0 || index == 29) far += C.block<3, 3>(3, 3).trace();
  }
  REQUIRE(with == 29);
  // uncertainty relative to the central frame grows with the distance from it
  REQUIRE(far > near);
  // and it is absent unless asked for
  const Run plain = solveScene("covariance_off", c);
  for (const json& f : plain.solution.at("frames")) REQUIRE_FALSE(f.contains("covariance"));
}

TEST_CASE("degenerate inputs do not crash", "[solve]") {
  // a single frame, no tracks: the pose is identity and every freedom is reported
  json p = json::parse(R"({"format_version": 1, "tracks": null,
     "trails": [{"id": "t0", "frames": [{"id": "only", "index": 0}]}]})");
  json s = runSolve(parseProblem(p, "."));
  REQUIRE(s.at("status") == "converged");
  REQUIRE(s.at("frames").size() == 1);
  REQUIRE(hasNote(s, "scale is arbitrary"));
  s = runInit(parseProblem(p, "."));
  REQUIRE(s.at("frames").size() == 1);

  // two frames, pure rotation, no tracks
  p = json::parse(R"({"format_version": 1, "tracks": null,
     "trails": [{"id": "t0", "frames": [{"id": "a", "index": 0}, {"id": "b", "index": 1}],
                 "relative_poses": [{"from": 0, "to": 1, "q": [0.9238795, 0, 0.3826834, 0], "t_dir": [0,0,0]}]}]})");
  s = runSolve(parseProblem(p, "."));
  REQUIRE(s.at("frames").size() == 2);
  const Pose a = poseFromJson(s.at("frames")[0].at("T_trail_frame"), "a");
  REQUIRE_THAT(Eigen::AngleAxisd(a.R).angle(), WithinAbs(M_PI / 4, 1e-6));  // frame b is the central one

  // an object nobody observes, a factor between unobserved objects
  p["objects"] = json::parse(R"([{"id": "x"}, {"id": "y"}])");
  p["factors"] = json::parse(R"([{"id": "d", "type": "scale_distance", "object_a": "x", "offset_a": [0,0,0],
                                  "object_b": "y", "offset_b": [1,0,0], "distance": 2.0, "sigma": 0.01}])");
  s = runSolve(parseProblem(p, "."));
  REQUIRE(s.at("status") != "failed");
  REQUIRE(s.at("objects").size() == 2);
}
