// pandora-synth: writes a synthetic problem (problem.json + tracks.bin) and its ground truth
// (truth.json) into a directory.
//
//   pandora-synth --out DIR [--camera equirect_360|pinhole] [--motion stable_level|stable_yaw|handheld]
//                 [--trails N] [--frames N] [--tracks N] [--seed N] [--pixel-noise PX]
//                 [--outliers RATIO] [--point-objects N] [--annotations N] [--box] [--line]
//                 [--cylinder] [--positions N] [--tilts N] [--yaws N] [--scale] [--priors]
//                 [--supply-poses] [--keyframe-stride N] [--threads N] [--radius M] [--step M]
//                 [--track-length FRAMES] [--max-iterations N]
//                 [--gauge none|rigid|similarity] [--tol-position M] [--tol-rotation RAD]
//                   (how to compare against truth.json; recorded in it)
//
//   pandora-synth compare --solution solution.json --truth truth.json [--gauge none|rigid|similarity]
//     prints the pose errors of a solution against the ground truth as JSON
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <string>

#include "synth/synth.h"

int main(int argc, char** argv) {
  pandora::synth::SceneConfig cfg;
  std::string out;
  try {
    if (argc > 1 && std::string(argv[1]) == "compare") {
      std::string sol, truth, gauge = "none";
      for (int i = 2; i + 1 < argc; i += 2) {
        const std::string a = argv[i];
        if (a == "--solution") sol = argv[i + 1];
        else if (a == "--truth") truth = argv[i + 1];
        else if (a == "--gauge") gauge = argv[i + 1];
        else throw std::runtime_error("unknown argument " + a);
      }
      std::ifstream fs(sol), ft(truth);
      if (!fs || !ft) throw std::runtime_error("cannot open solution or truth");
      const auto g = gauge == "similarity" ? pandora::synth::Gauge::kSimilarity
                     : gauge == "rigid"    ? pandora::synth::Gauge::kRigid
                                           : pandora::synth::Gauge::kNone;
      const auto e = pandora::synth::comparePoses(nlohmann::json::parse(fs), nlohmann::json::parse(ft), g);
      std::cout << nlohmann::json{{"frames", e.frames}, {"gauge", gauge}, {"gauge_scale", e.scale},
                                  {"max_position_m", e.max_position}, {"rms_position_m", e.rms_position},
                                  {"max_rotation_rad", e.max_rotation}, {"rms_rotation_rad", e.rms_rotation}}
                       .dump() << "\n";
      return 0;
    }
    for (int i = 1; i < argc; ++i) {
      const std::string a = argv[i];
      auto value = [&]() -> std::string {
        if (i + 1 >= argc) throw std::runtime_error("missing value for " + a);
        return argv[++i];
      };
      if (a == "--out") out = value();
      else if (a == "--camera") cfg.camera_model = value();
      else if (a == "--motion") cfg.motion = value();
      else if (a == "--trails") cfg.trails = std::stoi(value());
      else if (a == "--frames") cfg.frames_per_trail = std::stoi(value());
      else if (a == "--tracks") cfg.tracks_per_frame = std::stoi(value());
      else if (a == "--seed") cfg.seed = std::stoull(value());
      else if (a == "--step") cfg.step = std::stod(value());
      else if (a == "--radius") cfg.radius = std::stod(value());
      else if (a == "--track-length") cfg.track_length = std::stoi(value());
      else if (a == "--pixel-noise") cfg.pixel_noise = std::stod(value());
      else if (a == "--outliers") cfg.outlier_ratio = std::stod(value());
      else if (a == "--point-objects") cfg.point_objects = std::stoi(value());
      else if (a == "--annotations") cfg.annotations_per_trail = std::stoi(value());
      else if (a == "--box") cfg.box_object = true;
      else if (a == "--line") cfg.line_object = true;
      else if (a == "--cylinder") cfg.cylinder_object = true;
      else if (a == "--positions") cfg.camera_positions = std::stoi(value());
      else if (a == "--tilts") cfg.camera_tilts = std::stoi(value());
      else if (a == "--yaws") cfg.camera_yaws = std::stoi(value());
      else if (a == "--scale") cfg.scale_observation = true;
      else if (a == "--priors") cfg.motion_priors = true;
      else if (a == "--supply-poses") cfg.supply_poses = true;
      else if (a == "--keyframe-stride") cfg.keyframe_stride = std::stoi(value());
      else if (a == "--threads") cfg.threads = std::stoi(value());
      else if (a == "--max-iterations") cfg.max_iterations = std::stoi(value());
      else if (a == "--gauge") cfg.compare_gauge = value();
      else if (a == "--tol-position") cfg.tolerance_rms_position = std::stod(value());
      else if (a == "--tol-rotation") cfg.tolerance_rms_rotation = std::stod(value());
      else throw std::runtime_error("unknown argument " + a);
    }
    if (out.empty()) throw std::runtime_error("usage: pandora-synth --out DIR [options] (see the header of synth_main.cpp)");
    const pandora::synth::Scene scene = pandora::synth::generate(cfg);
    pandora::synth::writeScene(scene, out);
    std::cout << "wrote " << out << ": " << scene.truth.at("frames").size() << " frames, " << scene.tracks.size()
              << " track observations, " << scene.problem.at("factors").size() << " factors\n";
  } catch (const std::exception& e) {
    std::cerr << "pandora-synth: " << e.what() << "\n";
    return 2;
  }
  return 0;
}
