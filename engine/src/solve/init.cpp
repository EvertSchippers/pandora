#include <Eigen/Eigenvalues>
#include <algorithm>
#include <cmath>
#include <unordered_map>

#include "solve/rays.h"
#include "solve/stages.h"

namespace pandora {

namespace {

double median(std::vector<double>& v) {
  const size_t k = v.size() / 2;
  std::nth_element(v.begin(), v.begin() + k, v.end());
  return v[k];
}

struct Link {
  int other;     // position (in trail order) of the neighbouring frame
  Mat3 R_to_from;
  Vec3 t_dir;
  bool self_is_from;
};

}  // namespace

namespace {

struct Ray {
  Vec3 origin, direction;
};

// angle between a ray and the direction from its origin to X
double rayError(const Ray& r, const Vec3& X) {
  const Vec3 d = X - r.origin;
  return std::atan2(r.direction.cross(d).norm(), r.direction.dot(d));
}

// Midpoint triangulation with trimming: rays further than `gate` (rad) from the solution are
// dropped and the point is re-solved. Outlier track observations must not poison a landmark.
bool robustTriangulate(std::vector<Ray>& rays, double gate, Vec3& X) {
  for (int it = 0; it < 5; ++it) {
    RayAccumulator acc;
    for (const Ray& r : rays) acc.add(r.origin, r.direction);
    if (!acc.solve(X)) return false;
    double worst = 0;
    for (const Ray& r : rays) worst = std::max(worst, rayError(r, X));
    if (worst <= gate) return true;
    // drop the worst rays (everything beyond half of the worst error, but never all)
    const double cut = std::max(gate, 0.5 * worst);
    std::vector<Ray> kept;
    for (const Ray& r : rays)
      if (rayError(r, X) <= cut) kept.push_back(r);
    if (kept.size() < 2 || kept.size() == rays.size()) return false;
    rays.swap(kept);
  }
  return false;
}

}  // namespace

int triangulateTrail(Model& m, int trail, bool only_invalid, bool keyframes_only) {
  TrailEntry& t = m.trails[trail];
  const double gate = std::max(0.03, 10.0 * m.options.track_sigma_rad);
  int valid = 0;
  std::vector<Ray> rays;
  for (int li : t.landmarks) {
    LandmarkEntry& lm = m.landmarks[li];
    if (only_invalid && lm.valid) {
      ++valid;
      continue;
    }
    rays.clear();
    for (uint32_t k = lm.obs_begin; k < lm.obs_end; ++k) {
      const size_t rec = m.landmark_obs[k];
      const FrameEntry& f = m.frames[m.frameByIndex(m.tracks[rec].frame_index)];
      if (!f.has_pose || (keyframes_only && !f.keyframe)) continue;
      const FrameState& s = f.v->estimate();
      rays.push_back({s.t, s.R * m.bearing(rec)});
    }
    Vec3 X;
    lm.valid = robustTriangulate(rays, gate, X);  // survivors are all in front (error < gate)
    if (lm.valid) {
      lm.v->setEstimate(X);
      ++valid;
    }
  }
  return valid;
}

void refineLandmarks(Model& m, int trail, bool keyframes_only, int iterations) {
  TrailEntry& t = m.trails[trail];
  const double sigma = m.options.track_sigma_rad, huber = m.options.huber_delta;
  for (int li : t.landmarks) {
    LandmarkEntry& lm = m.landmarks[li];
    if (!lm.valid) continue;
    Vec3 X = lm.v->estimate();
    for (int it = 0; it < iterations; ++it) {
      Mat3 H = Mat3::Zero();
      Vec3 g = Vec3::Zero();
      for (uint32_t k = lm.obs_begin; k < lm.obs_end; ++k) {
        const size_t rec = m.landmark_obs[k];
        const FrameEntry& f = m.frames[m.frameByIndex(m.tracks[rec].frame_index)];
        if (!f.has_pose || (keyframes_only && !f.keyframe)) continue;
        const FrameState& s = f.v->estimate();
        const Vec3 p = s.R.transpose() * (X - s.t);
        const double n = std::max(p.norm(), 1e-12);
        const Vec3 d = p / n;
        const Vec3 e = d - m.bearing(rec);
        const Mat3 A = ((Mat3::Identity() - d * d.transpose()) / n) * s.R.transpose();
        const double z = e.norm() / sigma;
        const double w = (huber > 0 && z > huber) ? huber / z : 1.0;
        H.noalias() += w * A.transpose() * A;
        g.noalias() += w * A.transpose() * e;
      }
      H.diagonal().array() += 1e-9 * (H.trace() + 1e-30);
      const Vec3 dx = -H.ldlt().solve(g);
      if (!dx.allFinite()) break;
      X += dx;
      if (dx.norm() < 1e-9 * (1.0 + X.norm())) break;
    }
    if (X.allFinite()) lm.v->setEstimate(X);
  }
}

void initTrail(Model& m, int trail) {
  TrailEntry& t = m.trails[trail];
  const int n = int(t.frames.size());
  const int c = t.central;
  auto frame = [&](int pos) -> FrameEntry& { return m.frames[t.frames[pos]]; };

  if (frame(c).has_pose) {
    // Supplied poses: keep them, but make the central frame the trail origin.
    const Pose G = frame(c).v->pose();
    if (!G.R.isIdentity(1e-12) || G.t.norm() > 1e-12) {
      const Pose Ginv = G.inverse();
      for (int k = 0; k < n; ++k) frame(k).v->setPose(Ginv * frame(k).v->pose());
      if (t.has_S) {
        Sim3 Gs;
        Gs.R = G.R;
        Gs.t = G.t;
        t.S->setSim3(t.S->sim3() * Gs);
      }
    }
    frame(c).v->setPose(Pose());
    // With keyframes, landmarks are what the keyframe bundle adjustment would make of them.
    const bool kf_only = m.options.keyframe_stride > 1;
    const int valid = triangulateTrail(m, trail, false, kf_only);
    refineLandmarks(m, trail, kf_only);
    t.init_message = "poses supplied, " + std::to_string(valid) + "/" + std::to_string(t.landmarks.size()) +
                     " landmarks triangulated";
    return;
  }

  // adjacency from the relative poses
  std::unordered_map<uint32_t, int> pos_of_index;
  for (int k = 0; k < n; ++k) pos_of_index[frame(k).index] = k;
  std::vector<std::vector<Link>> links(n);
  for (const RelativePoseIn& r : t.relative_poses) {
    const int a = pos_of_index.at(r.from), b = pos_of_index.at(r.to);
    links[a].push_back({b, r.R, r.t_dir, true});
    links[b].push_back({a, r.R, r.t_dir, false});
  }

  std::vector<char> done(n, 0);
  std::vector<Mat3> R(n, Mat3::Identity());
  std::vector<Vec3> C(n, Vec3::Zero());
  std::unordered_map<int, RayAccumulator> acc;  // landmark -> rays so far
  acc.reserve(t.landmarks.size());

  auto addObservations = [&](int pos) {
    const FrameEntry& f = frame(pos);
    for (size_t rec = f.obs_begin; rec < f.obs_end; ++rec) {
      const int l = m.record_landmark[rec];
      if (l < 0) continue;
      RayAccumulator& a = acc[l];
      const Vec3 w = R[pos] * m.bearing(rec);
      // once a landmark is established, a ray that misses it by far is an outlier observation
      Vec3 X;
      if (a.n >= 3 && a.solve(X) && rayError(Ray{C[pos], w}, X) > 0.08) continue;
      a.add(C[pos], w);
    }
  };

  done[c] = 1;
  addObservations(c);
  bool scale_set = false;
  int unreachable = 0;
  std::vector<double> lambdas;

  auto place = [&](int pos, double& last_lambda) -> bool {
    // nearest already-placed neighbour
    const Link* best = nullptr;
    for (const Link& l : links[pos])
      if (done[l.other] && (!best || std::abs(l.other - pos) < std::abs(best->other - pos))) best = &l;
    if (!best) return false;
    const int j = best->other;
    Vec3 u;
    if (best->self_is_from) {  // pos = from, j = to
      R[pos] = R[j] * best->R_to_from;
      u = R[j] * best->t_dir;
    } else {                   // pos = to, j = from
      R[pos] = R[j] * best->R_to_from.transpose();
      u = -(R[pos] * best->t_dir);
    }
    double lambda = 0.0;
    if (u.squaredNorm() > 0.25) {
      lambdas.clear();
      const FrameEntry& f = frame(pos);
      for (size_t rec = f.obs_begin; rec < f.obs_end; ++rec) {
        const int l = m.record_landmark[rec];
        if (l < 0) continue;
        auto it = acc.find(l);
        Vec3 X;
        if (it == acc.end() || !it->second.solve(X)) continue;
        const Vec3 w = R[pos] * m.bearing(rec);
        const Vec3 wu = w.cross(u);
        const double den = wu.squaredNorm();
        if (den < 1e-4) continue;  // landmark along the direction of motion
        lambdas.push_back(wu.dot(w.cross(X - C[j])) / den);
      }
      if (lambdas.size() >= 5) {
        lambda = std::max(0.0, median(lambdas));
        scale_set = true;
      } else if (scale_set) {
        lambda = last_lambda;
      } else {
        lambda = 1.0;  // first translating step defines the provisional scale
        scale_set = true;
      }
      last_lambda = lambda;
    }
    C[pos] = C[j] + lambda * u;
    done[pos] = 1;
    addObservations(pos);
    return true;
  };

  double lam_fwd = 1.0, lam_bwd = 1.0;
  // Alternate forward / backward so both directions share the scale defined near the centre.
  for (int step = 1; step < n; ++step) {
    if (c + step < n && !place(c + step, lam_fwd)) ++unreachable;
    if (c - step >= 0 && !place(c - step, lam_bwd)) ++unreachable;
  }
  if (unreachable > 0) {
    // Frames without a usable relative pose: a second pass (links may point "inwards"), then
    // copy the nearest placed frame.
    for (int pass = 0; pass < 2; ++pass)
      for (int k = 0; k < n; ++k)
        if (!done[k]) {
          double l = 1.0;
          place(k, l);
        }
    unreachable = 0;
    for (int k = 0; k < n; ++k) {
      if (done[k]) continue;
      ++unreachable;
      int best = c;
      for (int d = 1; d < n; ++d) {
        if (k - d >= 0 && done[k - d]) { best = k - d; break; }
        if (k + d < n && done[k + d]) { best = k + d; break; }
      }
      R[k] = R[best];
      C[k] = C[best];
    }
  }

  // unit mean consecutive baseline
  double path = 0;
  for (int k = 1; k < n; ++k) path += (C[k] - C[k - 1]).norm();
  const double scale = path > 1e-12 ? double(n - 1) / path : 1.0;
  for (int k = 0; k < n; ++k) {
    FrameEntry& f = frame(k);
    f.v->setPose(Pose{R[k], C[k] * scale});
    f.has_pose = true;
  }
  const int valid = triangulateTrail(m, trail, false);
  refineLandmarks(m, trail);
  t.init_message = std::to_string(n) + " frames, " + std::to_string(valid) + "/" +
                   std::to_string(t.landmarks.size()) + " landmarks triangulated";
  if (unreachable > 0)
    t.init_message += ", " + std::to_string(unreachable) + " frames had no usable relative pose";
}

}  // namespace pandora
