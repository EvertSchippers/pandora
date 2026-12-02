#include "solve/model.h"

#include <algorithm>
#include <numeric>

#include "core/errors.h"

namespace pandora {

class Model::Context final : public BuildContext {
 public:
  explicit Context(Model& m) : m_(m) {
    for (size_t i = 0; i < m.objects.size(); ++i) object_by_id_[m.objects[i].id] = int(i);
    for (size_t i = 0; i < m.features.size(); ++i) feature_by_id_[m.features[i].id] = int(i);
  }
  FrameRef frame(const std::string& id) override {
    const int i = m_.frameById(id);
    if (i < 0) throw ProblemError("unknown frame '" + id + "'");
    FrameEntry& f = m_.frames[i];
    touched_frames.push_back(i);
    return {m_.trails[f.trail].S.get(), f.v.get()};
  }
  FeatureRef feature(const std::string& id, const std::string& required_type) override {
    auto it = feature_by_id_.find(id);
    if (it == feature_by_id_.end()) throw ProblemError("unknown feature '" + id + "'");
    FeatureEntry& f = m_.features[it->second];
    if (!required_type.empty() && f.type != required_type)
      throw ProblemError("feature '" + id + "' has type '" + f.type + "', expected '" + required_type + "'");
    return {m_.objects[f.object].v.get(), f.g.get()};
  }
  ObjectVertex* object(const std::string& id) override {
    auto it = object_by_id_.find(id);
    if (it == object_by_id_.end()) throw ProblemError("unknown object '" + id + "'");
    return m_.objects[it->second].v.get();
  }
  std::vector<int> touched_frames;

 private:
  Model& m_;
  std::unordered_map<std::string, int> object_by_id_, feature_by_id_;
};

Model::Model(const Problem& problem, bool build_factors) : options(problem.options) {
  // ---- trails and frames
  for (const TrailIn& tin : problem.trails) {
    TrailEntry t;
    t.id = tin.id;
    t.S = std::make_unique<TrailVertex>();
    t.S->setId(next_vertex_id_++);
    t.S->label = "trail " + tin.id;
    t.S->setToOriginImpl();
    // An exact identity is what a caller echoes before anything was solved (the API reports
    // unsolved trails with an identity S_world_trail): not a warm start.
    const bool identity_S = tin.S_world_trail && tin.S_world_trail->R.isIdentity(0.0) &&
                            tin.S_world_trail->t.isZero(0.0) && tin.S_world_trail->s == 1.0;
    const bool use_S = tin.S_world_trail && options.warm_start && !identity_S;
    if (use_S) t.S->setSim3(*tin.S_world_trail);
    t.has_S = use_S;
    t.relative_poses = tin.relative_poses;
    bool all_poses = true;
    for (const FrameIn& fin : tin.frames) {
      FrameEntry f;
      f.id = fin.id;
      f.index = fin.index;
      f.trail = int(trails.size());
      f.v = std::make_unique<FrameVertex>();
      f.v->setId(next_vertex_id_++);
      f.v->label = "frame " + fin.id;
      if (fin.T_trail_frame) f.v->setPose(*fin.T_trail_frame);
      f.has_pose = bool(fin.T_trail_frame);
      all_poses = all_poses && f.has_pose;
      frame_by_index_[f.index] = int(frames.size());
      frame_by_id_[f.id] = int(frames.size());
      t.frames.push_back(int(frames.size()));
      frames.push_back(std::move(f));
    }
    t.central = int(t.frames.size() / 2);
    if (!all_poses)  // partial poses live in an unknown gauge: re-initialise the whole trail
      for (int fi : t.frames) frames[fi].has_pose = false;
    t.warm = use_S && all_poses;
    trails.push_back(std::move(t));
  }

  // ---- tracks
  if (!problem.tracks_path.empty()) {
    tracks = TracksFile(problem.tracks_path);
    const size_t n = tracks.size();
    record_landmark.assign(n, -1);
    std::unordered_map<uint32_t, int> lm_by_track;
    std::vector<uint32_t> counts;
    size_t i = 0;
    while (i < n) {
      size_t j = i;
      const uint32_t fidx = tracks[i].frame_index;
      while (j < n && tracks[j].frame_index == fidx) ++j;
      const int fi = frameByIndex(fidx);
      if (fi < 0) {
        ignored_records += j - i;
      } else {
        frames[fi].obs_begin = i;
        frames[fi].obs_end = j;
        const int trail = frames[fi].trail;
        for (size_t k = i; k < j; ++k) {
          auto [it, inserted] = lm_by_track.try_emplace(tracks[k].track_id, int(landmarks.size()));
          if (inserted) {
            LandmarkEntry lm;
            lm.track_id = tracks[k].track_id;
            lm.trail = trail;
            landmarks.push_back(std::move(lm));
            counts.push_back(0);
          } else if (landmarks[it->second].trail != trail) {
            throw ProblemError("track " + std::to_string(tracks[k].track_id) + " spans trails '" +
                               trails[landmarks[it->second].trail].id + "' and '" + trails[trail].id + "'");
          }
          record_landmark[k] = it->second;
          ++counts[it->second];
        }
      }
      i = j;
    }
    uint32_t off = 0;
    for (size_t l = 0; l < landmarks.size(); ++l) {
      landmarks[l].obs_begin = landmarks[l].obs_end = off;
      off += counts[l];
    }
    landmark_obs.resize(off);
    for (size_t k = 0; k < n; ++k) {
      const int l = record_landmark[k];
      if (l >= 0) landmark_obs[landmarks[l].obs_end++] = uint32_t(k);
    }
    for (size_t l = 0; l < landmarks.size(); ++l) {
      LandmarkEntry& lm = landmarks[l];
      lm.v = std::make_unique<LandmarkVertex>();
      lm.v->setId(next_vertex_id_++);
      lm.v->setToOriginImpl();
      lm.v->setMarginalized(true);
      trails[lm.trail].landmarks.push_back(int(l));
    }
  }

  // ---- objects and features
  std::unordered_map<std::string, int> object_by_id;
  for (const ObjectIn& oin : problem.objects) {
    ObjectEntry o;
    o.id = oin.id;
    o.fixed = oin.fixed;
    o.v = std::make_unique<ObjectVertex>();
    o.v->setId(next_vertex_id_++);
    o.v->label = "object " + oin.id;
    o.v->setToOriginImpl();
    const bool identity_pose =
        oin.T_world_object && oin.T_world_object->R.isIdentity(0.0) && oin.T_world_object->t.isZero(0.0);
    const bool use_pose = oin.T_world_object && (oin.fixed || (options.warm_start && !identity_pose));
    if (use_pose) o.v->setPose(*oin.T_world_object);
    o.has_pose = use_pose;
    o.v->setFixed(o.fixed);
    object_by_id[o.id] = int(objects.size());
    objects.push_back(std::move(o));
  }
  for (const FeatureIn& fin : problem.features) {
    FeatureEntry f;
    f.id = fin.id;
    f.type = fin.type;
    f.object = object_by_id.at(fin.object);
    f.free = fin.free;
    f.g = VertexRegistry::instance().findGeometry(fin.type)->create();
    f.g->block()->label = "feature " + fin.id;
    f.g->block()->g2oVertex()->setId(next_vertex_id_++);
    try {
      if (fin.geometry.is_null())
        f.g->setDefault();
      else
        f.g->fromJson(fin.geometry);
    } catch (const ProblemError& e) {
      throw ProblemError("feature '" + fin.id + "' geometry: " + e.what());
    }
    f.g->block()->g2oVertex()->setFixed(!f.free);
    features.push_back(std::move(f));
  }

  // ---- explicit factors, created through the registry
  if (build_factors) {
    Context ctx(*this);
    for (const nlohmann::json& fj : problem.factors) {
      FactorEntry e;
      e.id = fj.at("id").get<std::string>();
      e.type = fj.at("type").get<std::string>();
      const FactorRegistry::Entry& reg = FactorRegistry::instance().get(e.type);
      e.info = &reg.info;
      ctx.touched_frames.clear();
      try {
        e.factor = reg.create(fj, ctx);
      } catch (const ProblemError& ex) {
        throw ProblemError("factor '" + e.id + "' (" + e.type + "): " + ex.what());
      }
      if (!e.info->dense_prior)
        for (int fi : ctx.touched_frames) frames[fi].anchored = true;
      factors.push_back(std::move(e));
    }
  }

  // ---- keyframes
  const int stride = options.keyframe_stride;
  for (TrailEntry& t : trails) {
    const int n = int(t.frames.size());
    for (int k = 0; k < n; ++k) {
      FrameEntry& f = frames[t.frames[k]];
      f.keyframe = stride <= 1 || f.anchored || k == 0 || k == n - 1 || k == t.central ||
                   (std::abs(k - t.central) % stride) == 0;
    }
  }
}

}  // namespace pandora
