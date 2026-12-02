// Contract tests: the checked-in schemas are what the registries generate, and the golden
// problems under contracts/fixtures/problems solve to their expected solutions and to truth.
#include <catch2/catch_test_macros.hpp>

#include <filesystem>
#include <fstream>
#include <map>

#include "solve_helpers.h"

using namespace pandora;
using nlohmann::json;

namespace {
const std::string kContracts = PANDORA_CONTRACTS_DIR;

json readJson(const std::string& path) {
  std::ifstream f(path);
  REQUIRE(f.good());
  return json::parse(f);
}
}  // namespace

TEST_CASE("checked-in schemas match the registries", "[contracts]") {
  // regenerate with: pandora-engine schema problem > contracts/problem.schema.json (same for solution)
  REQUIRE(readJson(kContracts + "/problem.schema.json") == problemSchema());
  REQUIRE(readJson(kContracts + "/solution.schema.json") == solutionSchema());
}

TEST_CASE("capabilities follow the contract", "[contracts]") {
  const json caps = capabilities();
  REQUIRE(caps.at("version").is_string());
  REQUIRE(caps.at("format_version") == 1);
  for (const char* key : {"factors", "feature_types", "commands"}) REQUIRE(caps.at(key).is_array());
  const auto factors = caps.at("factors").get<std::vector<std::string>>();
  for (const char* t : {"track_bearing", "point_feature", "edge_line", "cylinder_silhouette", "camera_position",
                        "camera_tilt", "camera_yaw", "scale_distance", "level_prior", "yaw_walk_prior",
                        "motion_smoothness_prior", "plane_point"})
    REQUIRE(std::count(factors.begin(), factors.end(), t) == 1);
  REQUIRE(caps.at("feature_types") == json::array({"cylinder_silhouette", "edge_line", "point_feature"}));
  // every factor of the contract table declares exactly the contract's field names
  std::map<std::string, std::vector<std::string>> expected = {
      {"point_feature", {"frame", "feature", "bearing", "sigma"}},
      {"edge_line", {"frame", "feature", "bearing_start", "bearing_end", "sigma"}},
      {"cylinder_silhouette", {"frame", "feature", "bearing_start", "bearing_end", "sigma"}},
      {"camera_position", {"frame", "position", "sigma"}},
      {"camera_tilt", {"frame", "pitch", "roll", "sigma"}},
      {"camera_yaw", {"frame", "yaw", "sigma"}},
      {"scale_distance", {"object_a", "offset_a", "object_b", "offset_b", "distance", "sigma"}},
      {"level_prior", {"frame", "sigma"}},
      {"yaw_walk_prior", {"frame_a", "frame_b", "sigma"}},
      {"motion_smoothness_prior", {"frame_a", "frame_b", "frame_c", "sigma"}}};
  for (const json& d : caps.at("factor_details")) {
    auto it = expected.find(d.at("type").get<std::string>());
    if (it == expected.end()) continue;
    std::vector<std::string> names;
    for (const json& f : d.at("fields")) names.push_back(f.at("name"));
    INFO(it->first);
    REQUIRE(names == it->second);
    expected.erase(it);
  }
  REQUIRE(expected.empty());
}

TEST_CASE("golden problems reproduce their expected solutions and ground truth", "[golden]") {
  const std::string root = kContracts + "/fixtures/problems";
  REQUIRE(std::filesystem::is_directory(root));
  int count = 0;
  for (const auto& entry : std::filesystem::directory_iterator(root)) {
    if (!entry.is_directory()) continue;
    const std::string dir = entry.path().string();
    INFO("fixture " << entry.path().filename().string());
    const json truth = readJson(dir + "/truth.json");
    const json expected = readJson(dir + "/expected_solution.json");
    const json solution = runSolve(loadProblem(dir + "/problem.json"));
    REQUIRE(solution.at("status") == expected.at("status"));
    REQUIRE(solution.at("gauge_notes") == expected.at("gauge_notes"));
    REQUIRE(solution.at("frames").size() == expected.at("frames").size());
    REQUIRE(solution.at("factors").size() == expected.at("factors").size());

    // against the recorded solution: same poses (the fixtures run single-threaded)
    std::map<std::string, Pose> exp;
    for (const json& f : expected.at("frames")) exp[f.at("id")] = poseFromJson(f.at("T_world_frame"), "p");
    for (const json& f : solution.at("frames")) {
      const Pose a = poseFromJson(f.at("T_world_frame"), "p"), b = exp.at(f.at("id"));
      REQUIRE((a.t - b.t).norm() < 1e-4);
      REQUIRE((a.R - b.R).norm() < 1e-5);
    }

    // against ground truth, with the gauge and tolerance the fixture documents
    const std::string g = truth.at("compare").at("gauge");
    const auto gauge = g == "none" ? synth::Gauge::kNone : g == "rigid" ? synth::Gauge::kRigid : synth::Gauge::kSimilarity;
    const auto e = synth::comparePoses(solution, truth, gauge);
    CAPTURE(e.rms_position, e.rms_rotation);
    REQUIRE(e.frames == int(truth.at("frames").size()));
    REQUIRE(e.rms_position < truth.at("compare").at("rms_position_m").get<double>());
    REQUIRE(e.rms_rotation < truth.at("compare").at("rms_rotation_rad").get<double>());
    ++count;
  }
  REQUIRE(count >= 4);
}
