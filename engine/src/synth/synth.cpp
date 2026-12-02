#include "synth/synth.h"

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <map>
#include <random>

#include "io/problem.h"

namespace pandora::synth {

using nlohmann::json;

// ---- camera models (contract §1) -------------------------------------------------------------
Camera Camera::equirect(double w, double h) {
  Camera c;
  c.model = "equirect_360";
  c.width = w;
  c.height = h;
  return c;
}

Camera Camera::pinhole(double w, double h, double f) {
  Camera c;
  c.model = "pinhole";
  c.width = w;
  c.height = h;
  c.f = f;
  c.cx = w / 2;
  c.cy = h / 2;
  return c;
}

Vec3 Camera::unproject(double u, double v) const {
  if (model == "pinhole") return Vec3((u - cx) / f, (v - cy) / f, 1.0).normalized();
  const double lon = (u / width - 0.5) * 2.0 * M_PI, lat = (0.5 - v / height) * M_PI;
  return Vec3(std::cos(lat) * std::sin(lon), -std::sin(lat), std::cos(lat) * std::cos(lon));
}

bool Camera::project(const Vec3& b, double& u, double& v) const {
  if (model == "pinhole") {
    if (b.z() <= 1e-6) return false;
    u = cx + f * b.x() / b.z();
    v = cy + f * b.y() / b.z();
    return u >= 0 && u < width && v >= 0 && v < height;
  }
  const Vec3 n = b.normalized();
  const double lon = std::atan2(n.x(), n.z()), lat = -std::asin(std::clamp(n.y(), -1.0, 1.0));
  u = (lon / (2.0 * M_PI) + 0.5) * width;
  v = (0.5 - lat / M_PI) * height;
  return true;
}

double Camera::radPerPixel() const { return model == "pinhole" ? 1.0 / f : 2.0 * M_PI / width; }

// ---- scene -------------------------------------------------------------------------------------
namespace {

struct Rng {
  std::mt19937_64 gen;
  explicit Rng(uint64_t seed) : gen(seed) {}
  // Portable (implementation-independent) distributions, so fixtures are reproducible.
  double uniform(double a = 0.0, double b = 1.0) {
    return a + (b - a) * (double(gen() >> 11) * (1.0 / 9007199254740992.0));
  }
  double normal(double sigma = 1.0) {
    const double u1 = std::max(uniform(), 1e-300), u2 = uniform();
    return sigma * std::sqrt(-2.0 * std::log(u1)) * std::cos(2.0 * M_PI * u2);
  }
  int index(int n) { return std::min(n - 1, int(uniform() * n)); }
  Vec3 normal3(double sigma) { return Vec3(normal(sigma), normal(sigma), normal(sigma)); }
};

json vecJson(const Vec3& v) { return json::array({v.x(), v.y(), v.z()}); }

struct FrameTruth {
  std::string id;
  uint32_t index;
  Pose T_world_frame;
};

}  // namespace

Scene generate(const SceneConfig& cfg) {
  Rng rng(cfg.seed);
  const Camera cam = cfg.camera_model == "pinhole" ? Camera::pinhole() : Camera::equirect();
  const bool pinhole = cam.model == "pinhole";
  const double px = cam.radPerPixel();
  if (cfg.camera_model != "pinhole" && cfg.camera_model != "equirect_360")
    throw std::runtime_error("unknown camera model '" + cfg.camera_model + "'");
  if (cfg.motion != "stable_level" && cfg.motion != "stable_yaw" && cfg.motion != "handheld")
    throw std::runtime_error("unknown motion type '" + cfg.motion + "'");

  // The scene is centred on the origin: annotated objects within a few metres of it, cameras
  // moving at 9..13 m looking (pinhole) towards it.
  const double kRadius = cfg.radius;

  // ---- trajectories
  std::vector<std::vector<FrameTruth>> trails(cfg.trails);
  uint32_t next_index = 0;
  for (int t = 0; t < cfg.trails; ++t) {
    const double az0 = 2.0 * M_PI * t / std::max(cfg.trails, 1) + rng.uniform(-0.2, 0.2);
    const double radius = kRadius + rng.uniform(-1.5, 1.5);
    const double height = 1.6 + rng.uniform(-0.2, 0.2);
    const double yaw_const = az0 + M_PI + rng.uniform(-0.1, 0.1);  // towards the centre
    // smooth handheld wobble: a few random sinusoids
    double ph[6], fr[6];
    for (int k = 0; k < 6; ++k) {
      ph[k] = rng.uniform(0, 2 * M_PI);
      fr[k] = rng.uniform(0.05, 0.25);
    }
    const Vec3 start(radius * std::cos(az0), radius * std::sin(az0), height);
    const Vec3 tangent(-std::sin(az0), std::cos(az0), 0);
    const int n = cfg.frames_per_trail;
    for (int k = 0; k < n; ++k) {
      const double s = cfg.step * (k - 0.5 * (n - 1));  // arc length from the trail middle
      Vec3 c;
      double yaw, pitch = 0, roll = 0;
      if (cfg.motion == "stable_yaw") {
        c = start + tangent * s;  // straight chord, constant heading with a slow drift
        yaw = yaw_const + 0.02 * std::sin(0.05 * k + ph[0]);
      } else {
        const double az = az0 + s / radius;
        c = Vec3(radius * std::cos(az), radius * std::sin(az), height);
        yaw = std::atan2(-c.y(), -c.x());  // look at the centre
      }
      if (cfg.motion == "handheld") {
        yaw += 0.08 * std::sin(fr[0] * k + ph[0]);
        pitch = 0.10 * std::sin(fr[1] * k + ph[1]);
        roll = 0.08 * std::sin(fr[2] * k + ph[2]);
        c += Vec3(0.05 * std::sin(fr[3] * k + ph[3]), 0.05 * std::sin(fr[4] * k + ph[4]),
                  0.08 * std::sin(fr[5] * k + ph[5]));
      }
      FrameTruth f;
      f.index = next_index++;
      f.id = "vid:" + std::to_string(f.index);
      f.T_world_frame = Pose{rotationFromYawPitchRoll(yaw, pitch, roll), c};
      trails[t].push_back(f);
    }
  }

  Scene scene;
  uint32_t next_track = 0;
  auto addObservation = [&](uint32_t id, const FrameTruth& f, const Vec3& X) {
    const Vec3 b = (f.T_world_frame.inverse() * X).normalized();
    double u, v;
    if (!cam.project(b, u, v)) return;
    if (rng.uniform() < cfg.outlier_ratio) {
      u = rng.uniform(0, cam.width);
      v = rng.uniform(0, cam.height);
    } else {
      u += rng.normal(cfg.pixel_noise);
      v += rng.normal(cfg.pixel_noise);
    }
    const Vec3 bn = cam.unproject(u, v);
    scene.tracks.push_back({id, f.index, float(bn.x()), float(bn.y()), float(bn.z())});
  };

  if (cfg.track_length > 0) {
    // Long videos: tracks are born continuously and live ~track_length frames; each landmark
    // sits a few metres from the camera position in the middle of its life.
    for (int t = 0; t < cfg.trails; ++t) {
      const int n = int(trails[t].size());
      const double births = double(cfg.tracks_per_frame) / cfg.track_length;
      double due = cfg.tracks_per_frame;  // a full set at the first frame
      for (int k = -cfg.track_length; k < n; ++k) {
        if (k > -cfg.track_length) due += births;
        if (k < 0 && k > -cfg.track_length) continue;
        while (due >= 1.0) {
          due -= 1.0;
          const int len = std::max(4, int(cfg.track_length * rng.uniform(0.5, 1.5)));
          const int begin = k <= 0 ? int(rng.uniform(-0.5 * len, 0)) : k;
          const int mid = std::clamp(begin + len / 2, 0, n - 1);
          const Pose& T = trails[t][mid].T_world_frame;
          Vec3 X;
          if (pinhole) {
            X = T * Vec3(rng.uniform(-5, 5), rng.uniform(-2.5, 2.5), rng.uniform(4, 14));
          } else {
            const double a = rng.uniform(0, 2 * M_PI), r = rng.uniform(3, 14);
            X = T.t + Vec3(r * std::cos(a), r * std::sin(a), rng.uniform(-1.5, 4.0));
          }
          const uint32_t id = next_track++;
          for (int j = std::max(begin, 0); j < std::min(begin + len, n); ++j) addObservation(id, trails[t][j], X);
        }
      }
    }
  } else {
    // A cloud around the centre plus, for 360°, a shell all around; long-lived tracks.
    const int n_landmarks = cfg.tracks_per_frame * 2;
    std::vector<Vec3> landmarks(n_landmarks);
    for (Vec3& X : landmarks) {
      const bool far = !pinhole && rng.uniform() < 0.5;
      const double r = far ? rng.uniform(14.0, 30.0) : 7.0 * std::sqrt(rng.uniform());
      const double a = rng.uniform(0, 2 * M_PI);
      X = Vec3(r * std::cos(a), r * std::sin(a), rng.uniform(0.0, far ? 8.0 : 5.0));
    }
    for (int t = 0; t < cfg.trails; ++t) {
      const int n = int(trails[t].size());
      for (int l = 0; l < n_landmarks; ++l) {
        // lifetime window within the trail: about half of the landmarks alive at any time
        const int len = std::max(8, int(n * rng.uniform(0.3, 0.9)));
        const int begin = int(rng.uniform(-0.5 * len, n - 0.5 * len));
        const uint32_t id = next_track++;
        for (int k = std::max(begin, 0); k < std::min(begin + len, n); ++k) addObservation(id, trails[t][k], landmarks[l]);
      }
    }
  }
  std::sort(scene.tracks.begin(), scene.tracks.end(), [](const TrackRecord& a, const TrackRecord& b) {
    return a.frame_index != b.frame_index ? a.frame_index < b.frame_index : a.track_id < b.track_id;
  });

  // ---- problem: trails, frames, relative poses
  json jtrails = json::array();
  for (int t = 0; t < cfg.trails; ++t) {
    const auto& fr = trails[t];
    const int n = int(fr.size());
    json frames = json::array(), rel = json::array();
    const Pose T_w_central = fr[n / 2].T_world_frame;
    for (int k = 0; k < n; ++k) {
      json f = {{"id", fr[k].id}, {"index", fr[k].index}};
      if (cfg.supply_poses) {
        Pose T = T_w_central.inverse() * fr[k].T_world_frame;  // truth, metric trail frame
        if (k != n / 2) {
          T.R = expSO3(rng.normal3(cfg.supplied_pose_noise)) * T.R;
          T.t += rng.normal3(cfg.supplied_pose_noise);
        }
        f["T_trail_frame"] = poseToJson(T);
      }
      frames.push_back(f);
      if (k + 1 < n) {
        const Pose &A = fr[k].T_world_frame, &B = fr[k + 1].T_world_frame;  // from = k, to = k+1
        Mat3 R = B.R.transpose() * A.R;
        Vec3 dir = B.R.transpose() * (A.t - B.t);
        R = expSO3(rng.normal3(cfg.relpose_rot_noise)) * R;
        if (dir.norm() > 1e-9) {
          dir = expSO3(rng.normal3(cfg.relpose_dir_noise)) * dir.normalized();
        } else {
          dir.setZero();
        }
        rel.push_back({{"from", fr[k].index},
                       {"to", fr[k + 1].index},
                       {"q", poseToJson(Pose{R, Vec3::Zero()})["q"]},
                       {"t_dir", vecJson(dir)}});
      }
    }
    jtrails.push_back({{"id", "t" + std::to_string(t)}, {"frames", frames}, {"relative_poses", rel}});
  }

  // ---- objects, features, factors
  json objects = json::array(), features = json::array(), factors = json::array();
  json truth_objects = json::array(), truth_features = json::array();
  int next_factor = 0;
  auto factorId = [&](const char* prefix) { return std::string(prefix) + std::to_string(next_factor++); };
  const double ann_sigma = std::max(cfg.pixel_noise, 0.5) * px;

  // observe a world point from a frame, with pixel noise; false if not visible
  auto observe = [&](const FrameTruth& f, const Vec3& p_world, Vec3& bearing) {
    const Vec3 b = (f.T_world_frame.inverse() * p_world).normalized();
    double u, v;
    if (!cam.project(b, u, v)) return false;
    bearing = cam.unproject(u + rng.normal(cfg.pixel_noise), v + rng.normal(cfg.pixel_noise));
    return true;
  };
  // `count` frames spread over a trail
  auto pickFrames = [&](int trail, int count) {
    std::vector<int> out;
    const int n = int(trails[trail].size());
    for (int i = 0; i < count; ++i) {
      const int lo = i * n / count, hi = std::max(lo + 1, (i + 1) * n / count);
      out.push_back(lo + rng.index(hi - lo));
    }
    return out;
  };
  auto addObject = [&](const std::string& id, const Pose& T) {
    objects.push_back({{"id", id}});
    truth_objects.push_back({{"id", id}, {"T_world_object", poseToJson(T)}});
  };
  auto randomPose = [&](double radius) {
    Pose T;
    T.R = expSO3(Vec3(rng.uniform(-0.6, 0.6), rng.uniform(-0.6, 0.6), rng.uniform(-M_PI, M_PI)));
    const double r = radius * std::sqrt(rng.uniform()), a = rng.uniform(0, 2 * M_PI);
    T.t = Vec3(r * std::cos(a), r * std::sin(a), rng.uniform(0.3, 2.5));
    return T;
  };

  std::vector<Vec3> point_positions;
  for (int o = 0; o < cfg.point_objects; ++o) {
    const std::string oid = "p" + std::to_string(o), fid = oid + "_f";
    Pose T = randomPose(3.0);
    T.R.setIdentity();  // the orientation of a single-point object is unobservable
    addObject(oid, T);
    point_positions.push_back(T.t);
    json geom = {{"offset", {0.0, 0.0, 0.0}}};
    features.push_back({{"id", fid}, {"object", oid}, {"type", "point_feature"}, {"geometry", geom}, {"free", false}});
    truth_features.push_back({{"id", fid}, {"object", oid}, {"type", "point_feature"}, {"geometry", geom}});
    for (int t = 0; t < cfg.trails; ++t)
      for (int k : pickFrames(t, cfg.annotations_per_trail)) {
        Vec3 b;
        if (!observe(trails[t][k], T.t, b)) continue;
        factors.push_back({{"id", factorId("ann")}, {"type", "point_feature"}, {"frame", trails[t][k].id},
                           {"feature", fid}, {"bearing", vecJson(b)}, {"sigma", ann_sigma}});
      }
  }

  if (cfg.box_object) {
    const Pose T = randomPose(2.0);
    addObject("box", T);
    const Vec3 corners[4] = {Vec3(0, 0, 0), Vec3(1.2, 0, 0), Vec3(0, 0.8, 0), Vec3(0, 0, 1.0)};
    for (int c = 0; c < 4; ++c) {
      const std::string fid = "box_c" + std::to_string(c);
      json geom = {{"offset", vecJson(corners[c])}};
      features.push_back({{"id", fid}, {"object", "box"}, {"type", "point_feature"}, {"geometry", geom}, {"free", false}});
      truth_features.push_back({{"id", fid}, {"object", "box"}, {"type", "point_feature"}, {"geometry", geom}});
      for (int t = 0; t < cfg.trails; ++t)
        for (int k : pickFrames(t, cfg.annotations_per_trail)) {
          Vec3 b;
          if (!observe(trails[t][k], T * corners[c], b)) continue;
          factors.push_back({{"id", factorId("ann")}, {"type", "point_feature"}, {"frame", trails[t][k].id},
                             {"feature", fid}, {"bearing", vecJson(b)}, {"sigma", ann_sigma}});
        }
    }
  }

  if (cfg.line_object) {
    const Pose T = randomPose(2.0);
    addObject("edge", T);
    const Vec3 P(0.2, -0.1, 0.0), D = Vec3(0.1, 0.2, 1.0).normalized();
    json geom = {{"point", vecJson(P)}, {"direction", vecJson(D)}};
    features.push_back({{"id", "edge_l"}, {"object", "edge"}, {"type", "edge_line"}, {"geometry", geom}, {"free", false}});
    truth_features.push_back({{"id", "edge_l"}, {"object", "edge"}, {"type", "edge_line"}, {"geometry", geom}});
    for (int t = 0; t < cfg.trails; ++t)
      for (int k : pickFrames(t, cfg.annotations_per_trail + 1)) {
        // the user clicks two arbitrary points of the visible edge
        const double l0 = rng.uniform(-0.2, 0.4), l1 = l0 + rng.uniform(0.8, 1.6);
        Vec3 b0, b1;
        if (!observe(trails[t][k], T * (P + l0 * D), b0) || !observe(trails[t][k], T * (P + l1 * D), b1)) continue;
        factors.push_back({{"id", factorId("ann")}, {"type", "edge_line"}, {"frame", trails[t][k].id},
                           {"feature", "edge_l"}, {"bearing_start", vecJson(b0)}, {"bearing_end", vecJson(b1)},
                           {"sigma", ann_sigma}});
      }
  }

  if (cfg.cylinder_object) {
    Pose T = randomPose(2.0);
    T.R = expSO3(Vec3(rng.uniform(-0.15, 0.15), rng.uniform(-0.15, 0.15), rng.uniform(-M_PI, M_PI)));
    addObject("pole", T);
    const Vec3 O(0, 0, 0), A = Vec3::UnitZ();
    const double rho = 0.3;
    json geom = {{"origin", vecJson(O)}, {"axis", vecJson(A)}, {"radius", rho}};
    features.push_back({{"id", "pole_c"}, {"object", "pole"}, {"type", "cylinder_silhouette"}, {"geometry", geom}, {"free", false}});
    truth_features.push_back({{"id", "pole_c"}, {"object", "pole"}, {"type", "cylinder_silhouette"}, {"geometry", geom}});
    const Vec3 a_w = T.R * A, o_w = T * O;
    for (int t = 0; t < cfg.trails; ++t)
      for (int k : pickFrames(t, cfg.annotations_per_trail + 1)) {
        const FrameTruth& f = trails[t][k];
        // tangent plane through the camera centre: normal m, tangent line through q, along a
        const Vec3 rel = o_w - f.T_world_frame.t;
        const Vec3 o = rel - a_w * a_w.dot(rel);
        const double h = o.norm();
        if (h <= rho * 1.05) continue;
        const Vec3 u = o / h, v = a_w.cross(u);
        const double c = rho / h, s = std::sqrt(1 - c * c) * (rng.uniform() < 0.5 ? 1.0 : -1.0);
        const Vec3 mvec = c * u + s * v;
        const Vec3 q = f.T_world_frame.t + o - rho * mvec;  // point of tangency (at the axis point nearest the camera)
        const double l0 = rng.uniform(-1.0, 0.0), l1 = l0 + rng.uniform(0.8, 1.6);
        Vec3 b0, b1;
        if (!observe(f, q + l0 * a_w, b0) || !observe(f, q + l1 * a_w, b1)) continue;
        factors.push_back({{"id", factorId("ann")}, {"type", "cylinder_silhouette"}, {"frame", f.id},
                           {"feature", "pole_c"}, {"bearing_start", vecJson(b0)}, {"bearing_end", vecJson(b1)},
                           {"sigma", ann_sigma}});
      }
  }

  for (int t = 0; t < cfg.trails; ++t) {
    for (int k : pickFrames(t, cfg.camera_positions)) {
      const FrameTruth& f = trails[t][k];
      factors.push_back({{"id", factorId("pos")}, {"type", "camera_position"}, {"frame", f.id},
                         {"position", vecJson(f.T_world_frame.t + rng.normal3(cfg.position_sigma))},
                         {"sigma", std::max(cfg.position_sigma, 1e-3)}});
    }
    for (int k : pickFrames(t, cfg.camera_tilts)) {
      const FrameTruth& f = trails[t][k];
      const double sig = 0.005;
      factors.push_back({{"id", factorId("tilt")}, {"type", "camera_tilt"}, {"frame", f.id},
                         {"pitch", pitchOf<double>(f.T_world_frame.R) + rng.normal(sig)},
                         {"roll", rollOf<double>(f.T_world_frame.R) + rng.normal(sig)}, {"sigma", sig}});
    }
    for (int k : pickFrames(t, cfg.camera_yaws)) {
      const FrameTruth& f = trails[t][k];
      const double sig = 0.01;
      factors.push_back({{"id", factorId("yaw")}, {"type", "camera_yaw"}, {"frame", f.id},
                         {"yaw", yawOf<double>(f.T_world_frame.R) + rng.normal(sig)}, {"sigma", sig}});
    }
  }

  if (cfg.scale_observation && cfg.point_objects >= 2) {
    // the two point objects that are farthest apart
    int a = 0, b = 1;
    for (int i = 0; i < cfg.point_objects; ++i)
      for (int j = i + 1; j < cfg.point_objects; ++j)
        if ((point_positions[i] - point_positions[j]).norm() > (point_positions[a] - point_positions[b]).norm()) {
          a = i;
          b = j;
        }
    factors.push_back({{"id", factorId("scale")}, {"type", "scale_distance"},
                       {"object_a", "p" + std::to_string(a)}, {"offset_a", {0.0, 0.0, 0.0}},
                       {"object_b", "p" + std::to_string(b)}, {"offset_b", {0.0, 0.0, 0.0}},
                       {"distance", (point_positions[a] - point_positions[b]).norm()}, {"sigma", 0.01}});
  }

  if (cfg.motion_priors) {
    for (int t = 0; t < cfg.trails; ++t) {
      const auto& fr = trails[t];
      for (size_t k = 0; k < fr.size(); ++k) {
        if (cfg.motion != "handheld")
          factors.push_back({{"id", factorId("level")}, {"type", "level_prior"}, {"frame", fr[k].id}, {"sigma", 0.01}});
        if (cfg.motion == "stable_yaw" && k + 1 < fr.size())
          factors.push_back({{"id", factorId("yawwalk")}, {"type", "yaw_walk_prior"}, {"frame_a", fr[k].id},
                             {"frame_b", fr[k + 1].id}, {"sigma", 0.01}});
        if (k + 2 < fr.size())
          factors.push_back({{"id", factorId("smooth")}, {"type", "motion_smoothness_prior"}, {"frame_a", fr[k].id},
                             {"frame_b", fr[k + 1].id}, {"frame_c", fr[k + 2].id}, {"sigma", 0.5}});
      }
    }
  }

  json options = Options::defaults();
  options["track_sigma_rad"] = std::max(cfg.pixel_noise, 0.5) * px;
  options["keyframe_stride"] = cfg.keyframe_stride;
  options["threads"] = cfg.threads;
  options["max_iterations"] = cfg.max_iterations;
  options.erase("warm_start");

  scene.problem = {{"format_version", kFormatVersion},
                   {"options", options},
                   {"tracks", {{"file", "tracks.bin"}}},
                   {"trails", jtrails},
                   {"objects", objects},
                   {"features", features},
                   {"factors", factors}};

  json truth_frames = json::array();
  for (int t = 0; t < cfg.trails; ++t)
    for (const FrameTruth& f : trails[t])
      truth_frames.push_back({{"id", f.id}, {"index", f.index}, {"trail", "t" + std::to_string(t)},
                              {"T_world_frame", poseToJson(f.T_world_frame)}});
  json camera = {{"model", cam.model}, {"width", cam.width}, {"height", cam.height}};
  camera["params"] = pinhole ? json{{"cx", cam.cx}, {"cy", cam.cy}, {"f", cam.f}} : json::object();
  scene.truth = {{"description", "ground truth of a synthetic scene (pandora-synth)"},
                 {"seed", cfg.seed},
                 {"camera", camera},
                 {"motion_type", cfg.motion},
                 {"compare",
                  {{"gauge", cfg.compare_gauge},
                   {"rms_position_m", cfg.tolerance_rms_position},
                   {"rms_rotation_rad", cfg.tolerance_rms_rotation}}},
                 {"frames", truth_frames},
                 {"objects", truth_objects},
                 {"features", truth_features}};
  return scene;
}

void writeScene(const Scene& scene, const std::string& dir) {
  std::filesystem::create_directories(dir);
  TracksFile::write(dir + "/tracks.bin", scene.tracks.data(), scene.tracks.size());
  std::ofstream(dir + "/problem.json") << scene.problem.dump(1) << "\n";
  std::ofstream(dir + "/truth.json") << scene.truth.dump(1) << "\n";
}

PoseErrors comparePoses(const json& solution, const json& truth, Gauge gauge) {
  std::map<std::string, Pose> est;
  for (const json& f : solution.at("frames")) est[f.at("id").get<std::string>()] = poseFromJson(f.at("T_world_frame"), "T_world_frame");
  std::vector<Pose> E, T;
  for (const json& f : truth.at("frames")) {
    auto it = est.find(f.at("id").get<std::string>());
    if (it == est.end()) continue;
    E.push_back(it->second);
    T.push_back(poseFromJson(f.at("T_world_frame"), "T_world_frame"));
  }
  PoseErrors out;
  out.frames = int(E.size());
  if (E.empty()) return out;
  Sim3 G;
  if (gauge != Gauge::kNone) {
    std::vector<Vec3> src, dst;
    for (size_t i = 0; i < E.size(); ++i) {
      src.push_back(E[i].t);
      dst.push_back(T[i].t);
    }
    if (!umeyama(src, dst, gauge == Gauge::kSimilarity, G)) G = Sim3();
  }
  out.scale = G.s;
  double sp = 0, sr = 0;
  for (size_t i = 0; i < E.size(); ++i) {
    const double dp = (G * E[i].t - T[i].t).norm();
    const double dr = Eigen::AngleAxisd((G.R * E[i].R).transpose() * T[i].R).angle();
    out.max_position = std::max(out.max_position, dp);
    out.max_rotation = std::max(out.max_rotation, dr);
    sp += dp * dp;
    sr += dr * dr;
  }
  out.rms_position = std::sqrt(sp / E.size());
  out.rms_rotation = std::sqrt(sr / E.size());
  return out;
}

}  // namespace pandora::synth
