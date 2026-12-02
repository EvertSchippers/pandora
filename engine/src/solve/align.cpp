// Align stage: closed-form initial S_world_trail per trail and T_world_object per object.
//
// Everything is derived from the factors' AlignHints, never from concrete factor types.
//
// World, every trail and every object are "nodes", each with its own coordinate frame and a set
// of keyed 3D points known in that frame:
//   * object point keys (object, offset): the offset in the object node, triangulated from the
//     trail's rays in a trail node, T_world_object * offset in the world node for objects whose
//     pose is given;
//   * camera keys (frame): the camera centre in its trail node, the observed position in the
//     world node.
// Nodes sharing >= 3 non-collinear keys are merged with a least-squares similarity (Umeyama);
// world and objects are metric, trails are not. Whatever cannot be merged that way is anchored
// with the partial information available (gravity from tilt/level hints, yaw hints, distances,
// one or two shared points) and the rest is left to the gauge stage.
#include <algorithm>
#include <map>
#include <set>

#include "solve/rays.h"
#include "solve/stages.h"

namespace pandora {

namespace {

using KeyCoords = std::map<int, Vec3>;

struct Component {
  KeyCoords coords;
  std::vector<std::pair<int, Sim3>> members;  // node, node -> component
  bool metric = false;
  bool has_world = false;
  bool alive = true;
};

double median(std::vector<double> v) {
  const size_t k = v.size() / 2;
  std::nth_element(v.begin(), v.begin() + k, v.end());
  return v[k];
}

Mat3 rotationBetween(const Vec3& from, const Vec3& to) {
  return Quat::FromTwoVectors(from, to).toRotationMatrix();
}

}  // namespace

void alignWorld(Model& m, std::vector<std::string>& diag) {
  AlignHints hints;
  for (FactorEntry& e : m.factors) e.factor->alignHints(hints);

  const int nt = int(m.trails.size()), no = int(m.objects.size());
  std::map<const TrailVertex*, int> trail_of;
  std::map<const ObjectVertex*, int> object_of;
  for (int i = 0; i < nt; ++i) trail_of[m.trails[i].S.get()] = i;
  for (int i = 0; i < no; ++i) object_of[m.objects[i].v.get()] = i;
  const int kWorld = 0;
  auto trailNode = [](int t) { return 1 + t; };
  auto objectNode = [&](int o) { return 1 + nt + o; };

  // ---- keys
  struct PointKey {
    int object;
    Vec3 offset;
  };
  std::vector<PointKey> point_keys;
  std::map<std::tuple<int, long long, long long, long long>, int> point_key_index;
  auto pointKey = [&](const ObjectVertex* ov, const Vec3& offset, bool create) {
    const int o = object_of.at(ov);
    const auto id = std::make_tuple(o, std::llround(offset.x() * 1e6), std::llround(offset.y() * 1e6),
                                    std::llround(offset.z() * 1e6));
    auto it = point_key_index.find(id);
    if (it != point_key_index.end()) return it->second;
    if (!create) return -1;
    point_keys.push_back({o, offset});
    return point_key_index[id] = int(point_keys.size()) - 1;
  };
  for (const auto& r : hints.point_rays) pointKey(r.object, r.offset, true);
  const int n_point_keys = int(point_keys.size());
  std::map<const FrameVertex*, int> camera_key, camera_trail;
  for (const auto& c : hints.camera_positions)
    if (!camera_key.count(c.frame.frame)) {
      const int k = n_point_keys + int(camera_key.size());
      camera_key[c.frame.frame] = k;
      camera_trail[c.frame.frame] = trail_of.at(c.frame.trail);
    }

  // ---- nodes -> initial components
  std::vector<Component> comps(1 + nt + no);
  std::vector<int> comp_of(1 + nt + no);
  for (int i = 0; i < 1 + nt + no; ++i) comp_of[i] = i;
  Component& world = comps[kWorld];
  world.metric = world.has_world = true;
  world.members.push_back({kWorld, Sim3()});
  for (const auto& c : hints.camera_positions) world.coords[camera_key.at(c.frame.frame)] = c.position;

  // trails: triangulate point keys in the trail frame
  for (int t = 0; t < nt; ++t) {
    Component& c = comps[trailNode(t)];
    c.members.push_back({trailNode(t), Sim3()});
    std::map<int, RayAccumulator> acc;
    for (const auto& r : hints.point_rays) {
      if (trail_of.at(r.frame.trail) != t) continue;
      const FrameState& s = r.frame.frame->estimate();
      acc[pointKey(r.object, r.offset, false)].add(s.t, s.R * r.bearing);
    }
    for (auto& [key, a] : acc) {
      Vec3 X;
      if (a.solve(X)) c.coords[key] = X;
    }
    for (const auto& [fv, key] : camera_key)
      if (camera_trail.at(fv) == t) c.coords[key] = fv->estimate().t;
  }
  // objects
  for (int o = 0; o < no; ++o) {
    Component& c = comps[objectNode(o)];
    c.metric = true;
    c.members.push_back({objectNode(o), Sim3()});
    for (int k = 0; k < n_point_keys; ++k)
      if (point_keys[k].object == o) c.coords[k] = point_keys[k].offset;
  }

  auto mergeInto = [&](int a, int b, const Sim3& X) {  // a <- X * b
    Component &A = comps[a], &B = comps[b];
    for (auto& [node, T] : B.members) {
      A.members.push_back({node, X * T});
      comp_of[node] = a;
    }
    for (auto& [key, p] : B.coords)
      if (!A.coords.count(key)) A.coords[key] = X * p;
    A.metric = A.metric || B.metric;
    B.alive = false;
    B.coords.clear();
    B.members.clear();
  };

  // nodes whose world placement is given
  for (int o = 0; o < no; ++o)
    if (m.objects[o].has_pose) {
      const Pose p = m.objects[o].v->pose();
      mergeInto(kWorld, objectNode(o), Sim3{p.R, p.t, 1.0});
    }
  for (int t = 0; t < nt; ++t)
    if (m.trails[t].has_S) mergeInto(kWorld, trailNode(t), m.trails[t].S->sim3());

  // ---- greedy merging by shared keys
  auto priority = [&](const Component& c) {
    return std::make_tuple(c.has_world, c.metric, c.coords.size());
  };
  std::set<std::pair<int, int>> rejected;
  for (;;) {
    int best_a = -1, best_b = -1;
    size_t best_common = 2;
    for (size_t a = 0; a < comps.size(); ++a) {
      if (!comps[a].alive || comps[a].coords.size() < 3) continue;
      for (size_t b = a + 1; b < comps.size(); ++b) {
        if (!comps[b].alive || comps[b].coords.size() < 3 || rejected.count({int(a), int(b)})) continue;
        size_t common = 0;
        for (auto& [key, p] : comps[a].coords) common += comps[b].coords.count(key);
        if (common > best_common) {
          best_common = common;
          best_a = int(a);
          best_b = int(b);
        }
      }
    }
    if (best_a < 0) break;
    int a = best_a, b = best_b;
    if (priority(comps[a]) < priority(comps[b])) std::swap(a, b);
    std::vector<Vec3> src, dst;
    for (auto& [key, p] : comps[b].coords) {
      auto it = comps[a].coords.find(key);
      if (it == comps[a].coords.end()) continue;
      src.push_back(p);
      dst.push_back(it->second);
    }
    Sim3 X;
    bool ok = umeyama(src, dst, !(comps[a].metric && comps[b].metric), X);
    if (ok) {
      double err = 0, spread = 0;
      Vec3 mean = Vec3::Zero();
      for (const Vec3& d : dst) mean += d / double(dst.size());
      for (size_t i = 0; i < src.size(); ++i) {
        err += (X * src[i] - dst[i]).squaredNorm();
        spread += (dst[i] - mean).squaredNorm();
      }
      ok = err <= 0.25 * spread;  // a grossly inconsistent fit is worse than no fit
    }
    if (ok)
      mergeInto(a, b, X);
    else
      rejected.insert({std::min(best_a, best_b), std::max(best_a, best_b)});
  }

  // ---- anchor the remaining trail components
  auto nodeIsTrail = [&](int node) { return node >= 1 && node <= nt; };
  for (size_t ci = 1; ci < comps.size(); ++ci) {
    Component& C = comps[ci];
    if (!C.alive) continue;
    bool has_trail = false;
    std::map<int, Sim3> trail_T;  // trail -> (trail -> component)
    for (auto& [node, T] : C.members)
      if (nodeIsTrail(node)) {
        has_trail = true;
        trail_T[node - 1] = T;
      }
    if (!has_trail) continue;  // lone objects are placed below

    std::vector<std::pair<Vec3, Vec3>> common;  // (in C, in world)
    for (auto& [key, p] : C.coords) {
      auto it = world.coords.find(key);
      if (it != world.coords.end()) common.push_back({p, it->second});
    }

    // scale
    double s = 1.0;
    if (!C.metric) {
      std::vector<double> cand;
      for (size_t i = 0; i < common.size(); ++i)
        for (size_t j = i + 1; j < common.size(); ++j) {
          const double dc = (common[i].first - common[j].first).norm();
          if (dc > 1e-9) cand.push_back((common[i].second - common[j].second).norm() / dc);
        }
      if (cand.empty()) {
        for (const auto& d : hints.distances) {
          const int ka = pointKey(d.a, d.offset_a, false), kb = pointKey(d.b, d.offset_b, false);
          if (ka < 0 || kb < 0 || !C.coords.count(ka) || !C.coords.count(kb)) continue;
          const double dc = (C.coords[ka] - C.coords[kb]).norm();
          if (dc > 1e-9) cand.push_back(d.distance / dc);
        }
        for (int i = 0; i < n_point_keys; ++i)
          for (int j = i + 1; j < n_point_keys; ++j) {
            if (point_keys[i].object != point_keys[j].object) continue;
            if (!C.coords.count(i) || !C.coords.count(j)) continue;
            const double dc = (C.coords[i] - C.coords[j]).norm();
            const double dm = (point_keys[i].offset - point_keys[j].offset).norm();
            if (dc > 1e-9 && dm > 1e-9) cand.push_back(dm / dc);
          }
      }
      if (!cand.empty()) s = median(cand);
    }

    // rotation: gravity, then heading
    auto rotInC = [&](const FrameRef& f, Mat3& R) {
      auto it = trail_T.find(trail_of.at(f.trail));
      if (it == trail_T.end()) return false;
      R = it->second.R * f.frame->estimate().R;
      return true;
    };
    Mat3 R = Mat3::Identity();
    Vec3 up = Vec3::Zero();
    for (const auto& h : hints.camera_ups) {
      Mat3 Rc;
      if (rotInC(h.frame, Rc)) up += Rc * h.up;
    }
    const bool have_up = up.norm() > 1e-9;
    if (have_up) {
      R = rotationBetween(up.normalized(), Vec3::UnitZ());
    } else if (common.size() >= 2) {
      const Vec3 dc = common[1].first - common[0].first, dw = common[1].second - common[0].second;
      if (dc.norm() > 1e-9 && dw.norm() > 1e-9) R = rotationBetween(dc.normalized(), dw.normalized());
    }
    if (have_up) {
      double sn = 0, cs = 0;
      for (const auto& h : hints.camera_yaws) {
        Mat3 Rc;
        if (!rotInC(h.frame, Rc)) continue;
        const double d = h.yaw - yawOf<double>(R * Rc);
        sn += std::sin(d);
        cs += std::cos(d);
      }
      if (sn == 0 && cs == 0 && common.size() >= 2) {
        const Vec3 dc = R * (common[1].first - common[0].first), dw = common[1].second - common[0].second;
        if (dc.head<2>().norm() > 1e-9 && dw.head<2>().norm() > 1e-9) {
          const double d = std::atan2(dw.y(), dw.x()) - std::atan2(dc.y(), dc.x());
          sn = std::sin(d);
          cs = std::cos(d);
        }
      }
      if (sn != 0 || cs != 0)
        R = Eigen::AngleAxisd(std::atan2(sn, cs), Vec3::UnitZ()).toRotationMatrix() * R;
    }

    // translation
    Vec3 t = Vec3::Zero();
    for (const auto& [pc, pw] : common) t += (pw - s * (R * pc)) / double(common.size());

    mergeInto(kWorld, int(ci), Sim3{R, t, s});
  }

  // ---- write back trails and merged objects
  for (auto& [node, T] : world.members) {
    if (nodeIsTrail(node)) {
      TrailEntry& t = m.trails[node - 1];
      if (!t.has_S) {
        t.S->setSim3(T);
        t.has_S = true;
      }
    } else if (node > nt) {
      ObjectEntry& o = m.objects[node - 1 - nt];
      if (!o.has_pose) {
        o.v->setPose(Pose{T.R, T.t});
        o.has_pose = true;
      }
    }
  }

  // ---- remaining objects: place from whatever is known in world now
  double typical = 0;  // typical camera spacing in world units, for last-resort placement
  {
    int count = 0;
    for (const TrailEntry& t : m.trails)
      for (size_t k = 1; k < t.frames.size(); ++k) {
        typical += t.S->sim3().s *
                   (m.frames[t.frames[k]].v->estimate().t - m.frames[t.frames[k - 1]].v->estimate().t).norm();
        ++count;
      }
    typical = count > 0 && typical > 0 ? typical / count : 1.0;
  }
  auto worldPoseOf = [&](const FrameRef& f) { return f.trail->sim3().compose(f.frame->pose()); };
  int placed_weak = 0, unplaced = 0;
  for (int o = 0; o < no; ++o) {
    ObjectEntry& obj = m.objects[o];
    if (obj.has_pose) continue;
    std::vector<Vec3> local, in_world;
    for (int k = 0; k < n_point_keys; ++k) {
      if (point_keys[k].object != o) continue;
      RayAccumulator acc;
      for (const auto& r : hints.point_rays) {
        if (r.object != obj.v.get() || pointKey(r.object, r.offset, false) != k) continue;
        const Pose T = worldPoseOf(r.frame);
        acc.add(T.t, T.R * r.bearing);
      }
      Vec3 X;
      if (acc.solve(X)) {
        local.push_back(point_keys[k].offset);
        in_world.push_back(X);
      }
    }
    Pose T;
    bool placed = true;
    Sim3 X;
    if (local.size() >= 3 && umeyama(local, in_world, false, X)) {
      T = Pose{X.R, X.t};
    } else if (local.size() >= 2 && (local[1] - local[0]).norm() > 1e-9 &&
               (in_world[1] - in_world[0]).norm() > 1e-9) {
      T.R = rotationBetween((local[1] - local[0]).normalized(), (in_world[1] - in_world[0]).normalized());
      T.t = 0.5 * (in_world[0] + in_world[1]) - T.R * (0.5 * (local[0] + local[1]));
    } else if (!local.empty()) {
      T.t = in_world[0] - local[0];
    } else {
      // no triangulated point: use viewing planes of line-like features, else a single ray
      std::vector<const AlignHints::PlaneRay*> planes;
      for (const auto& p : hints.plane_rays)
        if (p.object == obj.v.get()) planes.push_back(&p);
      const AlignHints::PointRay* single = nullptr;
      for (const auto& r : hints.point_rays)
        if (r.object == obj.v.get()) { single = &r; break; }
      if (!planes.empty()) {
        // planes of the first feature (same axis) only
        const Vec3 P = planes[0]->point, D = planes[0]->direction.normalized();
        Mat3 NN = Mat3::Zero();
        Vec3 cbar = Vec3::Zero();
        std::vector<std::pair<Vec3, Vec3>> pl;  // (normal, camera centre) in world
        for (const auto* p : planes) {
          if ((p->point - P).norm() > 1e-6 || p->direction.normalized().cross(D).norm() > 1e-6) continue;
          const Pose Tw = worldPoseOf(p->frame);
          pl.push_back({Tw.R * p->normal, Tw.t});
          NN += pl.back().first * pl.back().first.transpose();
          cbar += Tw.t;
        }
        cbar /= double(pl.size());
        Eigen::SelfAdjointEigenSolver<Mat3> es(NN);
        if (pl.size() >= 2 && es.eigenvalues()(1) > 1e-3 * pl.size()) {
          const Vec3 dir = es.eigenvectors().col(0);
          Vec3 rhs = Vec3::Zero();
          for (auto& [n, c] : pl) rhs += n * n.dot(c - cbar);
          Vec3 inv = Vec3::Zero();
          for (int i = 1; i < 3; ++i) inv(i) = 1.0 / es.eigenvalues()(i);
          const Vec3 Xp = cbar + es.eigenvectors() * (inv.asDiagonal() * (es.eigenvectors().transpose() * rhs));
          T.R = rotationBetween(D, dir);
          T.t = Xp - T.R * P;
        } else {
          const Pose Tw = worldPoseOf(planes[0]->frame);
          T.t = Tw.t + 5.0 * typical * (Tw.R * planes[0]->mid_bearing);
        }
      } else if (single) {
        const Pose Tw = worldPoseOf(single->frame);
        T.t = Tw.t + 5.0 * typical * (Tw.R * single->bearing) - single->offset;
      } else {
        placed = false;
      }
    }
    if (placed) {
      obj.v->setPose(T);
      ++placed_weak;
    } else {
      ++unplaced;
    }
    obj.has_pose = true;
  }
  diag.push_back("align: " + std::to_string(world.members.size() - 1) + " trail/object frames tied to world, " +
                 std::to_string(placed_weak) + " objects placed from partial observations, " +
                 std::to_string(unplaced) + " objects without observations");
}

}  // namespace pandora
