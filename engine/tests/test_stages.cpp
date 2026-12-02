// Stage-level tests: init, closed-form alignment (no optimisation at all), gauge detection.
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_floating_point.hpp>

#include <map>
#include <set>

#include "solve_helpers.h"

using namespace pandora;
using namespace pandora::test;
using Catch::Matchers::WithinAbs;
using nlohmann::json;

namespace {
synth::SceneConfig exactConfig() {
  synth::SceneConfig c;
  c.pixel_noise = 0;
  c.relpose_rot_noise = 0;
  c.relpose_dir_noise = 0;
  c.position_sigma = 0;
  c.frames_per_trail = 20;
  c.tracks_per_frame = 60;
  return c;
}
}  // namespace

TEST_CASE("init: exact data gives exact trail-local poses in the contract gauge", "[stages][init]") {
  for (const char* camera : {"equirect_360", "pinhole"}) {
    synth::SceneConfig c = exactConfig();
    c.camera_model = camera;
    c.trails = 2;
    c.point_objects = 0;
    const Run r = solveScene(std::string("init_exact_") + camera, c, nullptr, /*init_only=*/true);
    INFO(camera);
    REQUIRE(r.solution.at("status") == "converged");
    REQUIRE(r.solution.at("frames").size() == 40);
    // each trail: central frame identity, unit mean consecutive baseline
    for (int t = 0; t < 2; ++t) {
      std::vector<Pose> poses;
      for (const json& f : r.solution.at("frames"))
        if (f.at("trail") == "t" + std::to_string(t)) poses.push_back(poseFromJson(f.at("T_trail_frame"), "pose"));
      REQUIRE(poses.size() == 20);
      REQUIRE(poses[10].t.norm() < 1e-9);
      REQUIRE((poses[10].R - Mat3::Identity()).norm() < 1e-9);
      double path = 0;
      for (size_t k = 1; k < poses.size(); ++k) path += (poses[k].t - poses[k - 1].t).norm();
      REQUIRE_THAT(path / 19.0, WithinAbs(1.0, 1e-4));
      // shape: similarity-align this trail to the truth
      json sol = {{"frames", json::array()}};
      for (const json& f : r.solution.at("frames"))
        if (f.at("trail") == "t" + std::to_string(t)) sol["frames"].push_back(f);
      const auto e = synth::comparePoses(sol, r.scene.truth, synth::Gauge::kSimilarity);
      REQUIRE(e.frames == 20);
      REQUIRE(e.max_position < 1e-5);
      REQUIRE(e.max_rotation < 1e-6);
      REQUIRE_THAT(e.scale, WithinAbs(c.step, 1e-5));  // 1 trail unit = one step
    }
  }
}

TEST_CASE("init: noisy relative poses and tracks still give a good trail", "[stages][init]") {
  synth::SceneConfig c;
  c.point_objects = 0;
  c.outlier_ratio = 0.05;
  const Run r = solveScene("init_noisy", c, nullptr, true);
  const auto e = synth::comparePoses(r.solution, r.scene.truth, synth::Gauge::kSimilarity);
  REQUIRE(e.frames == 40);
  REQUIRE(e.rms_position < 0.02);
  REQUIRE(e.rms_rotation < 0.005);
}

// With exact data and zero optimiser iterations, the result is whatever init + the closed-form
// alignment produce: it must already be exact.
TEST_CASE("align: closed-form alignment is exact on exact data", "[stages][align]") {
  auto run = [](const std::string& name, synth::SceneConfig c) {
    c.max_iterations = 0;
    return solveScene(name, c);
  };
  SECTION("three trails tied by annotated points only (free similarity)") {
    synth::SceneConfig c = exactConfig();
    c.trails = 3;
    const Run r = run("align_points", c);
    const auto e = synth::comparePoses(r.solution, r.scene.truth, synth::Gauge::kSimilarity);
    REQUIRE(e.frames == 60);
    REQUIRE(e.max_position < 1e-5);
    REQUIRE(e.max_rotation < 1e-6);
  }
  SECTION("camera positions fix the world frame") {
    synth::SceneConfig c = exactConfig();
    c.trails = 2;
    c.camera_positions = 4;
    const Run r = run("align_positions", c);
    const auto e = synth::comparePoses(r.solution, r.scene.truth, synth::Gauge::kNone);
    REQUIRE(e.max_position < 1e-5);
    REQUIRE(e.max_rotation < 1e-6);
  }
  SECTION("an object with known geometry fixes the scale") {
    synth::SceneConfig c = exactConfig();
    c.box_object = true;
    c.point_objects = 0;
    const Run r = run("align_box", c);
    const auto e = synth::comparePoses(r.solution, r.scene.truth, synth::Gauge::kSimilarity);
    REQUIRE(e.max_position < 1e-5);
    REQUIRE_THAT(e.scale, WithinAbs(1.0, 1e-6));
  }
  SECTION("one scale observation fixes the scale") {
    synth::SceneConfig c = exactConfig();
    c.scale_observation = true;
    const Run r = run("align_scale", c);
    const auto e = synth::comparePoses(r.solution, r.scene.truth, synth::Gauge::kSimilarity);
    REQUIRE(e.max_position < 1e-5);
    REQUIRE_THAT(e.scale, WithinAbs(1.0, 1e-6));
  }
  SECTION("tilt and yaw observations fix the orientation") {
    synth::SceneConfig c = exactConfig();
    c.motion = "handheld";
    c.camera_tilts = 2;
    c.camera_yaws = 1;
    c.scale_observation = true;
    synth::Scene s = synth::generate(c);
    // exact angle observations (the generator adds noise to them)
    std::map<std::string, Pose> truth;
    for (const json& f : s.truth.at("frames")) truth[f.at("id")] = poseFromJson(f.at("T_world_frame"), "p");
    c.max_iterations = 0;
    const Run r = solveScene("align_tilt_yaw", c, [&](json& p) {
      for (json& f : p["factors"]) {
        if (f.at("type") == "camera_tilt") {
          f["pitch"] = pitchOf<double>(truth.at(f.at("frame")).R);
          f["roll"] = rollOf<double>(truth.at(f.at("frame")).R);
        } else if (f.at("type") == "camera_yaw") {
          f["yaw"] = yawOf<double>(truth.at(f.at("frame")).R);
        }
      }
    });
    // only the position is free: compare rotations directly, positions after a pure translation
    std::map<std::string, Pose> est;
    for (const json& f : r.solution.at("frames")) est[f.at("id")] = poseFromJson(f.at("T_world_frame"), "p");
    const Vec3 shift = truth.begin()->second.t - est.at(truth.begin()->first).t;
    for (const auto& [id, T] : truth) {
      REQUIRE((est.at(id).R - T.R).norm() < 1e-6);
      REQUIRE((est.at(id).t + shift - T.t).norm() < 1e-5);
    }
  }
}

TEST_CASE("gauge: unobserved freedom is fixed and reported", "[stages][gauge]") {
  synth::SceneConfig base;
  base.frames_per_trail = 16;
  base.tracks_per_frame = 60;

  SECTION("tracks only") {
    synth::SceneConfig c = base;
    c.point_objects = 0;
    const Run r = solveScene("gauge_none", c);
    REQUIRE(r.solution.at("status") == "converged");
    REQUIRE(hasNote(r.solution, "scale is arbitrary"));
    REQUIRE(hasNote(r.solution, "orientation is arbitrary"));
    REQUIRE(hasNote(r.solution, "position is arbitrary"));
    // fixed explicitly: S_world_trail stays at identity
    const Sim3 S = sim3FromJson(r.solution.at("trails")[0].at("S_world_trail"), "S");
    REQUIRE_THAT(S.s, WithinAbs(1.0, 1e-12));
    REQUIRE(S.t.norm() < 1e-12);
  }
  SECTION("annotations of single points: everything about the world frame is free") {
    const Run r = solveScene("gauge_points", base);
    REQUIRE(hasNote(r.solution, "scale is arbitrary: fixing it needs a scale observation"));
    REQUIRE(hasNote(r.solution, "orientation is arbitrary"));
    REQUIRE(hasNote(r.solution, "position is arbitrary"));
  }
  SECTION("a scale observation removes the scale note only") {
    synth::SceneConfig c = base;
    c.scale_observation = true;
    const Run r = solveScene("gauge_scale", c);
    REQUIRE_FALSE(hasNote(r.solution, "scale is arbitrary"));
    REQUIRE(hasNote(r.solution, "orientation is arbitrary"));
    REQUIRE(hasNote(r.solution, "position is arbitrary"));
  }
  SECTION("level priors leave the heading free") {
    synth::SceneConfig c = base;
    c.motion_priors = true;
    const Run r = solveScene("gauge_level", c);
    REQUIRE(hasNote(r.solution, "yaw (heading) is arbitrary"));
    REQUIRE_FALSE(hasNote(r.solution, "orientation is arbitrary"));
    REQUIRE(hasNote(r.solution, "scale is arbitrary"));
  }
  SECTION("tilt + yaw observations: only position and scale remain") {
    synth::SceneConfig c = base;
    c.motion = "handheld";
    c.camera_tilts = 2;
    c.camera_yaws = 1;
    const Run r = solveScene("gauge_tilt_yaw", c);
    REQUIRE_FALSE(hasNote(r.solution, "orientation is"));
    REQUIRE_FALSE(hasNote(r.solution, "yaw (heading)"));
    REQUIRE(hasNote(r.solution, "position is arbitrary"));
    REQUIRE(hasNote(r.solution, "scale is arbitrary"));
  }
  SECTION("three camera positions fix everything") {
    synth::SceneConfig c = base;
    c.camera_positions = 3;
    const Run r = solveScene("gauge_positions", c);
    REQUIRE_FALSE(hasNote(r.solution, "arbitrary"));
  }
  SECTION("one camera position: scale and orientation about it remain") {
    synth::SceneConfig c = base;
    c.camera_positions = 1;
    const Run r = solveScene("gauge_one_position", c);
    REQUIRE(hasNote(r.solution, "scale is arbitrary"));
    REQUIRE(hasNote(r.solution, "orientation is arbitrary"));
    REQUIRE_FALSE(hasNote(r.solution, "position is arbitrary"));
  }
  SECTION("level priors + one camera position: the heading about that position remains") {
    // One position does not fix yaw: the scene can still turn about the vertical through it.
    synth::SceneConfig c = base;
    c.motion_priors = true;
    c.camera_positions = 1;
    const Run r = solveScene("gauge_level_one_position", c);
    REQUIRE(r.solution.at("status") == "converged");
    REQUIRE(hasNote(r.solution, "yaw (heading) is arbitrary: fixing it needs a yaw observation or two camera"));
    REQUIRE(hasNote(r.solution, "scale is arbitrary"));
    REQUIRE_FALSE(hasNote(r.solution, "orientation is arbitrary"));
    REQUIRE_FALSE(hasNote(r.solution, "position is arbitrary"));
  }
  SECTION("unconnected trails are reported separately") {
    synth::SceneConfig c = base;
    c.trails = 2;
    c.camera_positions = 3;
    const Run r = solveScene("gauge_unconnected", c, [](json& p) {
      // drop every factor that touches the second trail
      std::set<std::string> second;
      for (const json& f : p["trails"][1]["frames"]) second.insert(f.at("id").get<std::string>());
      json kept = json::array();
      for (const json& f : p["factors"])
        if (!f.contains("frame") || !second.count(f.at("frame").get<std::string>())) kept.push_back(f);
      p["factors"] = kept;
    });
    REQUIRE(r.solution.at("status") == "converged");
    REQUIRE(hasNote(r.solution, "trail t1: no annotations or observations"));
    REQUIRE(hasNote(r.solution, "trail t1: scale is arbitrary"));
    REQUIRE_FALSE(hasNote(r.solution, "trail t0:"));
    REQUIRE(r.solution.at("frames").size() == 32);
  }
}
