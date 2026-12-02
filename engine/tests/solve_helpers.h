#pragma once
#include <filesystem>
#include <functional>
#include <string>

#include "solve/pipeline.h"
#include "synth/synth.h"

namespace pandora::test {

inline std::string sceneDir(const std::string& name) {
  const auto p = std::filesystem::temp_directory_path() / "pandora-tests" / name;
  std::filesystem::create_directories(p);
  return p.string();
}

struct Run {
  synth::Scene scene;
  std::string dir;
  nlohmann::json solution;
};

// Generates a scene, writes it to disk and solves it through the same entry point as the CLI.
inline Run solveScene(const std::string& name, synth::SceneConfig cfg,
                      const std::function<void(nlohmann::json&)>& edit = nullptr, bool init_only = false) {
  Run r;
  if (cfg.threads == 0) cfg.threads = 2;
  r.scene = synth::generate(cfg);
  if (edit) edit(r.scene.problem);
  r.dir = sceneDir(name);
  synth::writeScene(r.scene, r.dir);
  const Problem p = loadProblem(r.dir + "/problem.json");
  r.solution = init_only ? runInit(p) : runSolve(p);
  return r;
}

inline bool hasNote(const nlohmann::json& solution, const std::string& needle) {
  for (const auto& n : solution.at("gauge_notes"))
    if (n.get<std::string>().find(needle) != std::string::npos) return true;
  return false;
}

}  // namespace pandora::test
