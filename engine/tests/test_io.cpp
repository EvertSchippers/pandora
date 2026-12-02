// Problem / tracks I/O: happy path, clear errors, and a mutation fuzzer over the parser.
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>

#include <filesystem>
#include <functional>
#include <fstream>
#include <random>

#include "core/errors.h"
#include "io/problem.h"
#include "io/tracks.h"
#include "solve/model.h"
#include "synth/synth.h"

using namespace pandora;
using Catch::Matchers::ContainsSubstring;
using nlohmann::json;

namespace {

std::string tmpDir(const std::string& name) {
  const auto p = std::filesystem::temp_directory_path() / "pandora-tests" / name;
  std::filesystem::create_directories(p);
  return p.string();
}

void writeBytes(const std::string& path, const std::string& bytes) {
  std::ofstream(path, std::ios::binary | std::ios::trunc) << bytes;
}

std::string tracksBytes(const std::vector<TrackRecord>& recs, const char* magic = "PTRK", uint32_t version = 1,
                        int64_t count_override = -1) {
  std::string s(magic, 4);
  uint64_t n = count_override >= 0 ? uint64_t(count_override) : recs.size();
  s.append(reinterpret_cast<const char*>(&version), 4);
  s.append(reinterpret_cast<const char*>(&n), 8);
  s.append(reinterpret_cast<const char*>(recs.data()), recs.size() * sizeof(TrackRecord));
  return s;
}

json minimalProblem() {
  return json::parse(R"({
    "format_version": 1,
    "tracks": null,
    "trails": [{"id": "t0", "frames": [{"id": "a:0", "index": 0}, {"id": "a:1", "index": 1}],
                "relative_poses": [{"from": 0, "to": 1, "q": [1,0,0,0], "t_dir": [0,0,-1]}]}],
    "objects": [{"id": "o1"}],
    "features": [{"id": "f1", "object": "o1", "type": "point_feature", "geometry": {"offset": [0,0,0]}}],
    "factors": [{"id": "a1", "type": "point_feature", "frame": "a:0", "feature": "f1", "bearing": [0,0,1], "sigma": 0.002}]
  })");
}

}  // namespace

TEST_CASE("tracks.bin round trip and validation", "[io]") {
  const std::string dir = tmpDir("tracks");
  const std::vector<TrackRecord> recs = {{1, 0, 0, 0, 1}, {2, 0, 1, 0, 0}, {1, 1, 0, 1, 0}};
  TracksFile::write(dir + "/ok.bin", recs.data(), recs.size());
  REQUIRE(std::filesystem::file_size(dir + "/ok.bin") == 16 + 3 * 20);
  TracksFile t(dir + "/ok.bin");
  REQUIRE(t.size() == 3);
  REQUIRE(t[1].track_id == 2);
  REQUIRE(t[2].frame_index == 1);
  REQUIRE(t[2].by == 1.0f);

  auto expectError = [&](const std::string& bytes, const char* what) {
    writeBytes(dir + "/bad.bin", bytes);
    REQUIRE_THROWS_WITH(TracksFile(dir + "/bad.bin"), ContainsSubstring(what));
  };
  expectError(tracksBytes(recs, "XTRK"), "bad magic");
  expectError(tracksBytes(recs, "PTRK", 2), "unsupported version");
  expectError(tracksBytes(recs, "PTRK", 1, 4), "size does not match");
  expectError(tracksBytes(recs).substr(0, 30), "size does not match");
  expectError("PTRK", "truncated");
  expectError(tracksBytes({{2, 0, 0, 0, 1}, {1, 0, 0, 0, 1}}), "not sorted");
  expectError(tracksBytes({{1, 1, 0, 0, 1}, {1, 0, 0, 0, 1}}), "not sorted");
  expectError(tracksBytes({{1, 0, 0, 0, 0}}), "not a unit vector");
  expectError(tracksBytes({{1, 0, std::nanf(""), 0, 1}}), "non-finite");
  REQUIRE_THROWS_AS(TracksFile(dir + "/missing.bin"), ProblemError);
}

TEST_CASE("problem parsing: defaults, errors name the culprit", "[io]") {
  const Problem p = parseProblem(minimalProblem(), ".");
  REQUIRE(p.options.max_iterations == 50);
  REQUIRE(p.options.track_sigma_rad == 0.003);
  REQUIRE(p.trails.size() == 1);
  REQUIRE(p.trails[0].relative_poses[0].t_dir.z() == -1.0);
  REQUIRE(p.tracks_path.empty());
  Model m(p, true);
  REQUIRE(m.factors.size() == 1);

  auto errorOf = [](json j) -> std::string {
    try {
      Model m(parseProblem(j, "."), true);
    } catch (const ProblemError& e) {
      return e.what();
    }
    return "";
  };
  json j = minimalProblem();
  j["factors"][0]["type"] = "telepathy";
  REQUIRE_THAT(errorOf(j), ContainsSubstring("factor 'a1'") && ContainsSubstring("unknown factor type 'telepathy'") &&
                               ContainsSubstring("supported types:") && ContainsSubstring("point_feature") &&
                               ContainsSubstring("scale_distance"));
  j = minimalProblem();
  j["factors"][0]["type"] = "track_bearing";
  REQUIRE_THAT(errorOf(j), ContainsSubstring("implicit"));
  j = minimalProblem();
  j["format_version"] = 2;
  REQUIRE_THAT(errorOf(j), ContainsSubstring("format_version"));
  j = minimalProblem();
  j["factors"][0]["frame"] = "a:9";
  REQUIRE_THAT(errorOf(j), ContainsSubstring("factor 'a1'") && ContainsSubstring("unknown frame 'a:9'"));
  j = minimalProblem();
  j["factors"][0].erase("sigma");
  REQUIRE_THAT(errorOf(j), ContainsSubstring("missing field 'sigma'"));
  j = minimalProblem();
  j["factors"][0]["bearing"] = {0, 0, 0};
  REQUIRE_THAT(errorOf(j), ContainsSubstring("bearing"));
  j = minimalProblem();
  j["features"][0]["type"] = "torus";
  REQUIRE_THAT(errorOf(j), ContainsSubstring("unknown feature type 'torus'") && ContainsSubstring("edge_line"));
  j = minimalProblem();
  j["features"][0].erase("geometry");
  REQUIRE_THAT(errorOf(j), ContainsSubstring("geometry is required"));
  j["features"][0]["free"] = true;  // free features may omit geometry
  REQUIRE(errorOf(j).empty());
  j = minimalProblem();
  j["trails"][0]["frames"][1]["index"] = 0;
  REQUIRE_THAT(errorOf(j), ContainsSubstring("duplicate frame index"));
  j = minimalProblem();
  j["trails"][0]["relative_poses"][0]["to"] = 7;
  REQUIRE_THAT(errorOf(j), ContainsSubstring("relative_pose"));
  j = minimalProblem();
  j["trails"][0]["relative_poses"][0]["q"] = {0, 0, 0, 0};
  REQUIRE_THAT(errorOf(j), ContainsSubstring("quaternion"));
  j = minimalProblem();
  j["tracks"] = {{"file", "does-not-exist.bin"}};
  REQUIRE_THAT(errorOf(j), ContainsSubstring("cannot open tracks file"));
  j = minimalProblem();
  j["cameras"] = {{"reserved", true}};  // reserved section is accepted and ignored
  REQUIRE(errorOf(j).empty());
}

TEST_CASE("a track spanning two trails is rejected", "[io]") {
  const std::string dir = tmpDir("span");
  const std::vector<TrackRecord> recs = {{5, 0, 0, 0, 1}, {5, 10, 0, 0, 1}};
  TracksFile::write(dir + "/tracks.bin", recs.data(), recs.size());
  json j = json::parse(R"({"format_version": 1, "tracks": {"file": "tracks.bin"},
    "trails": [{"id": "t0", "frames": [{"id": "a", "index": 0}]}, {"id": "t1", "frames": [{"id": "b", "index": 10}]}]})");
  REQUIRE_THROWS_WITH(Model(parseProblem(j, dir), true), ContainsSubstring("spans trails"));
}

// Structured fuzzing: random mutations of a valid problem must either parse or raise
// ProblemError. Anything else (another exception type, a crash, a sanitizer report) fails.
TEST_CASE("fuzz: mutated problems never crash the parser", "[io][fuzz]") {
  synth::SceneConfig cfg;
  cfg.frames_per_trail = 6;
  cfg.tracks_per_frame = 10;
  cfg.trails = 2;
  cfg.box_object = cfg.line_object = cfg.cylinder_object = cfg.scale_observation = cfg.motion_priors = true;
  cfg.camera_positions = cfg.camera_tilts = cfg.camera_yaws = 1;
  const synth::Scene scene = synth::generate(cfg);
  const std::string dir = tmpDir("fuzz");
  synth::writeScene(scene, dir);

  std::mt19937 gen(1234);
  auto pick = [&](size_t n) { return size_t(std::uniform_int_distribution<size_t>(0, n - 1)(gen)); };
  const std::vector<json> junk = {nullptr, true, -1, 0, 1e308, -1e308, "x", "", json::array(), json::object(),
                                  json::array({1, 2}), json::array({"a", "b", "c"}), 4294967296ll, 0.5, json::array({0, 0, 0}),
                                  json::array({0, 0, 0, 0}), json{{"t", 1}}, "point_feature", "t0", "vid:0"};
  // collect JSON pointers of every node
  std::vector<json::json_pointer> pointers;
  std::function<void(const json&, const json::json_pointer&)> walk = [&](const json& j, const json::json_pointer& p) {
    pointers.push_back(p);
    if (j.is_object())
      for (auto it = j.begin(); it != j.end(); ++it) walk(it.value(), p / it.key());
    else if (j.is_array())
      for (size_t i = 0; i < j.size() && i < 4; ++i) walk(j[i], p / i);
  };
  walk(scene.problem, json::json_pointer());

  int rejected = 0, accepted = 0;
  for (int iter = 0; iter < 3000; ++iter) {
    json j = scene.problem;
    const int n_mut = 1 + int(pick(3));
    for (int k = 0; k < n_mut; ++k) {
      const json::json_pointer& p = pointers[pick(pointers.size())];
      if (p.empty() || !j.contains(p)) continue;
      if (pick(4) == 0) {
        json& parent = j[p.parent_pointer()];
        if (parent.is_object()) parent.erase(p.back());
        else if (parent.is_array() && !parent.empty()) parent.erase(parent.begin());
      } else {
        j[p] = junk[pick(junk.size())];
      }
    }
    try {
      Model m(parseProblem(j, dir), true);
      ++accepted;
    } catch (const ProblemError&) {
      ++rejected;
    }
  }
  INFO("accepted " << accepted << ", rejected " << rejected);
  REQUIRE(rejected > 500);
  REQUIRE(accepted > 0);

  // byte-level corruption of the text goes through loadProblem
  const std::string text = scene.problem.dump();
  for (int iter = 0; iter < 300; ++iter) {
    std::string t = text;
    for (int k = 0; k < 3; ++k) {
      const size_t pos = pick(t.size());
      switch (pick(3)) {
        case 0: t[pos] = char(pick(256)); break;
        case 1: t.erase(pos, pick(20)); break;
        default: t.insert(pos, std::string(1 + pick(5), "{}[]\",:0-9e."[pick(13)])); break;
      }
    }
    writeBytes(dir + "/mutated.json", t);
    try {
      Model m(loadProblem(dir + "/mutated.json"), true);
    } catch (const ProblemError&) {
    }
  }
}
