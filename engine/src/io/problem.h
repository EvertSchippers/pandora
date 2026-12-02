// problem.json (contract §3) parsed into plain data. No graph objects here.
#pragma once
#include <cstdint>
#include <nlohmann/json.hpp>
#include <optional>
#include <string>
#include <vector>

#include "core/geometry.h"

namespace pandora {

constexpr int kFormatVersion = 1;

struct Options {
  int max_iterations = 50;
  int threads = 0;                 // 0 = all hardware threads
  double track_sigma_rad = 0.003;
  double huber_delta = 2.0;        // <= 0 disables robust kernels
  bool compute_covariance = false;
  int keyframe_stride = 0;         // 0/1 = every frame is a keyframe
  bool warm_start = true;          // engine extension: use supplied S_world_trail / T_world_object
  static nlohmann::json defaults();
};

struct FrameIn {
  std::string id;
  uint32_t index = 0;
  std::optional<Pose> T_trail_frame;
};

struct RelativePoseIn {  // p_to = R p_from + lambda t_dir
  uint32_t from = 0, to = 0;
  Mat3 R = Mat3::Identity();
  Vec3 t_dir = Vec3::Zero();
};

struct TrailIn {
  std::string id;
  std::optional<Sim3> S_world_trail;
  std::vector<FrameIn> frames;
  std::vector<RelativePoseIn> relative_poses;
};

struct ObjectIn {
  std::string id;
  std::optional<Pose> T_world_object;
  bool fixed = false;
};

struct FeatureIn {
  std::string id, object, type;
  nlohmann::json geometry;  // null when absent
  bool free = false;
};

struct Problem {
  Options options;
  std::string tracks_path;  // resolved; empty when "tracks" is null
  std::vector<TrailIn> trails;
  std::vector<ObjectIn> objects;
  std::vector<FeatureIn> features;
  std::vector<nlohmann::json> factors;
};

// base_dir: directory of problem.json, used to resolve tracks.file. Throws ProblemError.
Problem parseProblem(const nlohmann::json& j, const std::string& base_dir);
Problem loadProblem(const std::string& path);

nlohmann::json poseToJson(const Pose& p);
nlohmann::json sim3ToJson(const Sim3& s);
Pose poseFromJson(const nlohmann::json& j, const std::string& what);
Sim3 sim3FromJson(const nlohmann::json& j, const std::string& what);

// JSON Schemas generated from the registries (contracts/problem.schema.json and
// contracts/solution.schema.json are the checked-in output).
nlohmann::json problemSchema();
nlohmann::json solutionSchema();

}  // namespace pandora
