// Synthetic scene generator: random camera trajectories and scenes with ground truth, for both
// camera models. The engine only ever sees bearings; pixels (and pixel noise) exist only here.
#pragma once
#include <cstdint>
#include <nlohmann/json.hpp>
#include <string>
#include <vector>

#include "core/geometry.h"
#include "io/tracks.h"

namespace pandora::synth {

// Camera models of contracts/README.md §1.
struct Camera {
  std::string model = "equirect_360";  // or "pinhole"
  double width = 1920, height = 960;
  double f = 800, cx = 640, cy = 360;  // pinhole only
  static Camera equirect(double w = 1920, double h = 960);
  static Camera pinhole(double w = 1280, double h = 720, double f = 800);
  Vec3 unproject(double u, double v) const;
  // false when the bearing does not project into the image
  bool project(const Vec3& bearing, double& u, double& v) const;
  double radPerPixel() const;  // angular size of a pixel near the image centre
};

struct SceneConfig {
  uint64_t seed = 1;
  std::string camera_model = "equirect_360";  // "equirect_360" | "pinhole"
  std::string motion = "stable_level";        // "stable_level" | "stable_yaw" | "handheld"
  int trails = 1;
  int frames_per_trail = 40;
  int tracks_per_frame = 150;  // target number of live tracks
  double step = 0.25;          // distance between consecutive frames (m)
  double radius = 11.0;        // radius of the camera path around the scene centre (m)
  int track_length = 0;        // > 0: tracks live about this many frames and their landmarks are
                               // scattered along the path (long videos); 0: one landmark cloud
                               // around the scene centre with long-lived tracks
  double pixel_noise = 0.5;    // sigma of track/annotation noise (px); 0 = exact
  double outlier_ratio = 0.0;  // fraction of track observations replaced by random pixels
  double relpose_rot_noise = 0.002;  // rad, on the supplied frame-to-frame rotations
  double relpose_dir_noise = 0.03;   // rad, on the supplied translation directions
  bool supply_poses = false;         // also give (noisy) T_trail_frame for every frame
  double supplied_pose_noise = 0.02; // rad / trail units

  // hand-made annotations and observations
  int point_objects = 6;          // single-point objects, annotated in every trail
  int annotations_per_trail = 3;  // sightings of each feature per trail
  bool box_object = false;        // one object with 4 non-coplanar point features
  bool line_object = false;       // one object with an edge_line feature
  bool cylinder_object = false;   // one object with a cylinder_silhouette feature
  int camera_positions = 0;       // camera_position observations per trail
  double position_sigma = 0.05;   // m
  int camera_tilts = 0;           // per trail
  int camera_yaws = 0;            // per trail
  bool scale_observation = false; // one scale_distance between two point objects
  bool motion_priors = false;     // level / yaw-walk / smoothness priors as the server would add
  int keyframe_stride = 0;
  int threads = 0;
  int max_iterations = 50;

  // recorded in truth.json so that consumers of a fixture know how to compare against it
  std::string compare_gauge = "similarity";  // "none" | "rigid" | "similarity"
  double tolerance_rms_position = 0.1;       // m, after gauge alignment
  double tolerance_rms_rotation = 0.02;      // rad
};

struct Scene {
  nlohmann::json problem;            // problem.json ("tracks": {"file": "tracks.bin"})
  std::vector<TrackRecord> tracks;   // sorted
  nlohmann::json truth;              // ground truth (see writeScene)
};

Scene generate(const SceneConfig& config);

// Writes <dir>/problem.json, <dir>/tracks.bin and <dir>/truth.json.
void writeScene(const Scene& scene, const std::string& dir);

// ---- comparison against ground truth --------------------------------------------------------
struct PoseErrors {
  double max_position = 0, rms_position = 0;  // m (after gauge alignment)
  double max_rotation = 0, rms_rotation = 0;  // rad
  double scale = 1;                           // scale of the gauge alignment (1 when not fitted)
  int frames = 0;
};
enum class Gauge {
  kNone,        // compare directly in world
  kRigid,       // free rigid transform (scale observed)
  kSimilarity,  // free similarity
};
// Compares solution.frames[*].T_world_frame against truth.frames[*].T_world_frame.
PoseErrors comparePoses(const nlohmann::json& solution, const nlohmann::json& truth, Gauge gauge);

}  // namespace pandora::synth
