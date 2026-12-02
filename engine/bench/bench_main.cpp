// pandora-bench: times the engine on a synthetic long video.
//
//   pandora-bench [--frames 3000] [--tracks 500] [--track-length 30] [--threads 2]
//                 [--keyframe-stride 0] [--camera equirect_360|pinhole] [--dir DIR]
//                 [--budget-cold S] [--budget-warm S]
//
// Prints one JSON object with the timings of a cold solve and of a warm re-solve (previous
// solution fed back, one annotation added). With --budget-* the exit code is 3 when a budget is
// exceeded, so CI can fail on regressions.
//
// Measured 2026-12-02 on a shared 4-core VM (other jobs running, load average 2-4), Release
// build, 3000 frames x 500 live tracks (1 487 749 track observations), equirect_360, --threads 2:
//
//   --keyframe-stride 0   cold 44.8 s (init 0.9, local 31.4, global 12.4)   warm 10.7 s
//                         rms position error 0.073 m, max 0.19 m
//   --keyframe-stride 4   cold 14.3 s (init 0.9, local 6.5, global 6.9)     warm  4.3 s
//                         rms position error 0.114 m, max 0.43 m
//
// The budgets proposed in the issue (cold < 60 s, warm < 5 s) are met with keyframe_stride 4;
// with every frame as a keyframe the cold budget is met and the warm one is not.
#include <chrono>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>

#include "solve/pipeline.h"
#include "synth/synth.h"

using nlohmann::json;

namespace {
double now() {
  return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
}

struct Timed {
  json solution;
  double total = 0;
  std::map<std::string, double> stages;
};

Timed timedSolve(const std::string& problem_path) {
  Timed out;
  std::string current;
  double t_stage = now();
  const double t0 = t_stage;
  pandora::RunHooks hooks;
  hooks.progress = [&](const std::string& stage, double, const std::string&) {
    const double t = now();
    if (!current.empty()) out.stages[current] += t - t_stage;
    t_stage = t;
    current = stage;
  };
  const double t_load0 = now();
  const pandora::Problem problem = pandora::loadProblem(problem_path);
  out.stages["load_json"] = now() - t_load0;
  out.solution = pandora::runSolve(problem, hooks);
  out.total = now() - t0;
  return out;
}
}  // namespace

int main(int argc, char** argv) {
  pandora::synth::SceneConfig cfg;
  cfg.frames_per_trail = 3000;
  cfg.tracks_per_frame = 500;
  cfg.track_length = 30;
  cfg.threads = 2;
  cfg.point_objects = 6;
  cfg.annotations_per_trail = 4;
  cfg.camera_positions = 6;
  cfg.motion_priors = false;
  std::string dir = (std::filesystem::temp_directory_path() / "pandora-bench").string();
  double budget_cold = 0, budget_warm = 0;
  for (int i = 1; i + 1 < argc; i += 2) {
    const std::string a = argv[i], v = argv[i + 1];
    if (a == "--frames") cfg.frames_per_trail = std::stoi(v);
    else if (a == "--tracks") cfg.tracks_per_frame = std::stoi(v);
    else if (a == "--track-length") cfg.track_length = std::stoi(v);
    else if (a == "--threads") cfg.threads = std::stoi(v);
    else if (a == "--keyframe-stride") cfg.keyframe_stride = std::stoi(v);
    else if (a == "--camera") cfg.camera_model = v;
    else if (a == "--dir") dir = v;
    else if (a == "--budget-cold") budget_cold = std::stod(v);
    else if (a == "--budget-warm") budget_warm = std::stod(v);
    else {
      std::cerr << "unknown argument " << a << "\n";
      return 2;
    }
  }
  // a long, non-repeating walk: 3/4 of a circle
  cfg.radius = std::max(11.0, cfg.frames_per_trail * cfg.step / (1.5 * M_PI));

  const double t_gen = now();
  pandora::synth::Scene scene = pandora::synth::generate(cfg);
  pandora::synth::writeScene(scene, dir);
  const double gen_s = now() - t_gen;

  const Timed cold = timedSolve(dir + "/problem.json");
  const auto err_cold = pandora::synth::comparePoses(cold.solution, scene.truth, pandora::synth::Gauge::kNone);

  // warm re-solve: feed the solution back and add one annotation
  json warm_problem = scene.problem;
  std::map<std::string, json> pose_of;
  for (const json& f : cold.solution.at("frames")) pose_of[f.at("id")] = f.at("T_trail_frame");
  for (json& t : warm_problem["trails"]) {
    for (const json& st : cold.solution.at("trails"))
      if (st.at("id") == t.at("id")) t["S_world_trail"] = st.at("S_world_trail");
    for (json& f : t["frames"]) f["T_trail_frame"] = pose_of.at(f.at("id"));
  }
  for (json& o : warm_problem["objects"])
    for (const json& so : cold.solution.at("objects"))
      if (so.at("id") == o.at("id")) o["T_world_object"] = so.at("T_world_object");
  {
    json extra = warm_problem["factors"][0];  // repeat the first annotation as a "new" one
    extra["id"] = "added_annotation";
    warm_problem["factors"].push_back(extra);
  }
  std::ofstream(dir + "/problem_warm.json") << warm_problem.dump() << "\n";
  const Timed warm = timedSolve(dir + "/problem_warm.json");
  const auto err_warm = pandora::synth::comparePoses(warm.solution, scene.truth, pandora::synth::Gauge::kNone);

  auto describe = [](const Timed& t, const pandora::synth::PoseErrors& e) {
    return json{{"total_s", t.total},
                {"stages_s", t.stages},
                {"status", t.solution.at("status")},
                {"global_iterations", t.solution.at("summary").at("iterations")},
                {"rms_position_error_m", e.rms_position},
                {"max_position_error_m", e.max_position},
                {"rms_rotation_error_rad", e.rms_rotation}};
  };
  json report = {{"frames", cfg.frames_per_trail},
                 {"tracks_per_frame", cfg.tracks_per_frame},
                 {"track_observations", scene.tracks.size()},
                 {"camera", cfg.camera_model},
                 {"threads", cfg.threads},
                 {"keyframe_stride", cfg.keyframe_stride},
                 {"generate_s", gen_s},
                 {"cold", describe(cold, err_cold)},
                 {"warm", describe(warm, err_warm)}};
  std::cout << report.dump(1) << std::endl;
  if ((budget_cold > 0 && cold.total > budget_cold) || (budget_warm > 0 && warm.total > budget_warm)) {
    std::cerr << "benchmark budget exceeded\n";
    return 3;
  }
  return 0;
}
