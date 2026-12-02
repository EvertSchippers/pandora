// The estimation state: long-lived vertices and factors built from a Problem. Optimisation
// stages borrow these vertices into short-lived g2o optimisers.
#pragma once
#include <memory>
#include <string>
#include <unordered_map>
#include <vector>

#include "core/factor.h"
#include "core/vertices.h"
#include "io/problem.h"
#include "io/tracks.h"

namespace pandora {

struct FrameEntry {
  std::string id;
  uint32_t index = 0;
  int trail = -1;
  std::unique_ptr<FrameVertex> v;
  bool has_pose = false;      // supplied or initialised
  bool keyframe = true;
  bool anchored = false;      // referenced by a non-dense explicit factor
  size_t obs_begin = 0, obs_end = 0;  // records of this frame in the tracks file
  std::vector<double> covariance;     // 36 numbers when computed
};

struct LandmarkEntry {
  uint32_t track_id = 0;
  int trail = -1;
  std::unique_ptr<LandmarkVertex> v;
  bool valid = false;         // triangulated with enough parallax
  uint32_t obs_begin = 0, obs_end = 0;  // range in Model::landmark_obs
};

struct TrailEntry {
  std::string id;
  std::unique_ptr<TrailVertex> S;
  bool has_S = false;         // supplied (warm start) or aligned
  bool warm = false;          // S and every frame pose were supplied
  std::vector<int> frames;    // indices into Model::frames, in trail order
  std::vector<RelativePoseIn> relative_poses;
  int central = 0;            // position in `frames`
  std::vector<int> landmarks; // indices into Model::landmarks
  std::string init_message;
};

struct ObjectEntry {
  std::string id;
  std::unique_ptr<ObjectVertex> v;
  bool has_pose = false;
  bool fixed = false;
};

struct FeatureEntry {
  std::string id, type;
  int object = -1;
  std::unique_ptr<GeometryVertex> g;
  bool free = false;
};

struct FactorEntry {
  std::string id, type;
  const FactorInfo* info = nullptr;
  std::unique_ptr<Factor> factor;
};

class Model {
 public:
  // Builds vertices and factors; loads and indexes the tracks file. Throws ProblemError.
  explicit Model(const Problem& problem, bool build_factors);

  Options options;
  TracksFile tracks;
  std::vector<TrailEntry> trails;
  std::vector<FrameEntry> frames;
  std::vector<LandmarkEntry> landmarks;
  std::vector<uint32_t> landmark_obs;  // record indices grouped by landmark
  std::vector<int> record_landmark;    // record index -> landmark index (-1: ignored record)
  std::vector<ObjectEntry> objects;
  std::vector<FeatureEntry> features;
  std::vector<FactorEntry> factors;
  size_t ignored_records = 0;          // records whose frame_index is in no trail

  Vec3 bearing(size_t record) const {
    const TrackRecord& r = tracks[record];
    return Vec3(r.bx, r.by, r.bz).normalized();
  }
  int frameOfRecord(size_t record) const { return frame_by_index_.at(tracks[record].frame_index); }
  int frameByIndex(uint32_t index) const {
    auto it = frame_by_index_.find(index);
    return it == frame_by_index_.end() ? -1 : it->second;
  }
  int frameById(const std::string& id) const {
    auto it = frame_by_id_.find(id);
    return it == frame_by_id_.end() ? -1 : it->second;
  }
  Pose worldPose(const FrameEntry& f) const {
    return trails[f.trail].S->sim3().compose(f.v->pose());
  }

 private:
  class Context;
  std::unordered_map<uint32_t, int> frame_by_index_;
  std::unordered_map<std::string, int> frame_by_id_;
  int next_vertex_id_ = 0;
};

}  // namespace pandora
