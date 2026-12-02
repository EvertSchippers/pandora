#include "solve/pipeline.h"

#include <omp.h>

#include <chrono>
#include <cmath>

#include "core/errors.h"
#include "solve/stages.h"

#ifndef PANDORA_GIT_SHA
#define PANDORA_GIT_SHA "unknown"  // set by CMake (-DPANDORA_GIT_SHA=...), see CMakeLists.txt
#endif

namespace pandora {

using nlohmann::json;

namespace {

struct Clock {
  std::chrono::steady_clock::time_point t0 = std::chrono::steady_clock::now();
  double seconds() const {
    return std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
  }
};

struct Reporter {
  const RunHooks& hooks;
  void progress(const char* stage, double fraction, const std::string& message) const {
    if (hooks.progress) hooks.progress(stage, std::round(std::clamp(fraction, 0.0, 1.0) * 1e4) / 1e4, message);
  }
  void diag(const std::string& s) const {
    if (hooks.diagnostic) hooks.diagnostic(s);
  }
};

// overall progress windows
constexpr double kInit0 = 0.0, kLocal0 = 0.10, kAlign0 = 0.35, kGlobal0 = 0.40, kReport0 = 0.95;

std::vector<Pose> snapshotPoses(const Model& m) {
  std::vector<Pose> out(m.frames.size());
  for (size_t i = 0; i < m.frames.size(); ++i) out[i] = m.frames[i].v->pose();
  return out;
}

// Carry each non-keyframe along with its nearest keyframe: T_new = T_kf_new * T_kf_old^-1 * T_old.
void reseedNonKeyframes(Model& m, const std::vector<Pose>& before) {
  for (TrailEntry& t : m.trails) {
    const int n = int(t.frames.size());
    for (int k = 0; k < n; ++k) {
      FrameEntry& f = m.frames[t.frames[k]];
      if (f.keyframe) continue;
      int kf = -1;
      for (int d = 1; d < n && kf < 0; ++d) {
        if (k - d >= 0 && m.frames[t.frames[k - d]].keyframe) kf = t.frames[k - d];
        else if (k + d < n && m.frames[t.frames[k + d]].keyframe) kf = t.frames[k + d];
      }
      if (kf < 0) continue;
      f.v->setPose(m.frames[kf].v->pose() * before[kf].inverse() * before[t.frames[k]]);
    }
  }
}

void stageInit(Model& m, const Reporter& rep) {
  const int nt = int(m.trails.size());
  rep.progress("init", kInit0, "initialising " + std::to_string(nt) + " trail(s)");
  std::exception_ptr error;
  int done = 0;
#pragma omp parallel for schedule(dynamic) if (nt > 1)
  for (int t = 0; t < nt; ++t) {
    try {
      initTrail(m, t);
    } catch (...) {
#pragma omp critical(pandora_error)
      if (!error) error = std::current_exception();
    }
#pragma omp critical(pandora_progress)
    {
      ++done;
      rep.progress("init", kInit0 + (kLocal0 - kInit0) * done / std::max(nt, 1),
                   "trail " + m.trails[t].id + ": " + m.trails[t].init_message);
    }
  }
  if (error) std::rethrow_exception(error);
  if (m.ignored_records > 0)
    rep.diag(std::to_string(m.ignored_records) + " track records reference frames that are in no trail (ignored)");
}

// Returns false if any trail failed to converge.
bool stageLocal(Model& m, const Reporter& rep, bool skip_warm, std::vector<BAStats>& stats) {
  const int nt = int(m.trails.size());
  stats.assign(nt, BAStats());
  rep.progress("local", kLocal0, "per-trail bundle adjustment");
  const std::vector<Pose> before = snapshotPoses(m);
  std::exception_ptr error;
  int done = 0;
  // several trails: one trail per thread; a single trail: g2o's own parallel loops
#pragma omp parallel for schedule(dynamic) if (nt > 1)
  for (int t = 0; t < nt; ++t) {
    try {
      if (!(skip_warm && m.trails[t].warm)) {
        stats[t] = localBA(m, t, m.options.max_iterations);
        triangulateTrail(m, t, true, m.options.keyframe_stride > 1);
      }
    } catch (...) {
#pragma omp critical(pandora_error)
      if (!error) error = std::current_exception();
    }
#pragma omp critical(pandora_progress)
    {
      ++done;
      std::string msg = "trail " + m.trails[t].id + ": ";
      if (!stats[t].ran)
        msg += skip_warm && m.trails[t].warm ? "warm start, skipped" : "nothing to optimise";
      else
        msg += stats[t].describe();
      rep.progress("local", kLocal0 + (kAlign0 - kLocal0) * done / std::max(nt, 1), msg);
    }
  }
  if (error) std::rethrow_exception(error);
  if (m.options.keyframe_stride > 1) reseedNonKeyframes(m, before);
  bool all = true;
  for (const BAStats& s : stats)
    if (s.ran && !s.converged) all = false;
  return all;
}

json framesJson(const Model& m) {
  json frames = json::array();
  for (const TrailEntry& t : m.trails)
    for (int fi : t.frames) {
      const FrameEntry& f = m.frames[fi];
      if (!f.has_pose) continue;
      json j = {{"id", f.id},
                {"index", f.index},
                {"trail", t.id},
                {"T_trail_frame", poseToJson(f.v->pose())},
                {"T_world_frame", poseToJson(m.worldPose(f))}};
      if (!f.covariance.empty()) j["covariance"] = f.covariance;
      frames.push_back(std::move(j));
    }
  return frames;
}

json trailsJson(const Model& m) {
  json trails = json::array();
  for (const TrailEntry& t : m.trails) trails.push_back({{"id", t.id}, {"S_world_trail", sim3ToJson(t.S->sim3())}});
  return trails;
}

void checkFinite(const Model& m) {
  for (const FrameEntry& f : m.frames)
    if (!f.v->estimate().t.allFinite() || !f.v->estimate().R.allFinite())
      throw SolveError("non-finite pose for frame '" + f.id + "'");
  for (const TrailEntry& t : m.trails)
    if (!t.S->estimate().allFinite()) throw SolveError("non-finite S_world_trail for trail '" + t.id + "'");
}

}  // namespace

json capabilities() {
  json details = json::array();
  for (const auto& [type, e] : FactorRegistry::instance().entries()) {
    json fields = json::array();
    for (const auto& f : e.info.fields)
      fields.push_back({{"name", f.name}, {"kind", f.kind}, {"description", f.description}});
    details.push_back({{"type", type},
                       {"description", e.info.description},
                       {"fields", fields},
                       {"residual_dim", e.info.residual_dim},
                       {"robust_default", e.info.robust_default},
                       {"implicit", e.info.implicit},
                       {"dense_prior", e.info.dense_prior}});
  }
  return {{"version", kEngineVersion},
          {"git_sha", PANDORA_GIT_SHA},
          {"format_version", kFormatVersion},
          {"factors", FactorRegistry::instance().types(true)},
          {"feature_types", VertexRegistry::instance().geometryTypes()},
          {"commands", {"capabilities", "init", "solve", "schema"}},
          {"options", Options::defaults()},
          {"factor_details", details},
          {"vertex_types", VertexRegistry::instance().describe()},
          {"linear_solver", "g2o LinearSolverEigen (Eigen SimplicialLLT, BSD/MPL2)"}};
}

json runInit(const Problem& problem, const RunHooks& hooks) {
  const Clock clock;
  const Reporter rep{hooks};
  Model m(problem, false);
  omp_set_num_threads(resolveThreads(m.options.threads));

  stageInit(m, rep);
  std::vector<BAStats> stats;
  const bool converged = stageLocal(m, rep, false, stats);
  if (m.options.keyframe_stride > 1) refineNonKeyframes(m, m.options.max_iterations);
  checkFinite(m);

  rep.progress("report", kReport0, "writing solution");
  int iterations = 0;
  double chi0 = 0, chi1 = 0;
  for (const BAStats& s : stats) {
    iterations = std::max(iterations, s.iterations);
    chi0 += s.initial_chi2;
    chi1 += s.final_chi2;
  }
  json out = {{"format_version", kFormatVersion},
              {"status", converged ? "converged" : "max_iterations"},
              {"summary",
               {{"iterations", iterations},
                {"initial_chi2", chi0},
                {"final_chi2", chi1},
                {"time_s", clock.seconds()},
                {"message", "trail-local initialisation: per trail, central frame = identity and mean consecutive "
                            "baseline = 1 after init, then per-trail bundle adjustment; S_world_trail is not estimated"}}},
              {"gauge_notes", json::array()},
              {"trails", trailsJson(m)},
              {"frames", framesJson(m)},
              {"objects", json::array()},
              {"features", json::array()},
              {"factors", json::array()}};
  rep.progress("report", 1.0, "done");
  return out;
}

namespace {

// Cost of the explicit factors at the current estimate, each factor capped so that a few gross
// residuals cannot hide a good fit of the rest (the optimiser's kernels do the same).
double explicitCost(const Model& m) {
  constexpr double kCap = 25.0;
  double cost = 0;
  for (const FactorEntry& e : m.factors) {
    const double chi2 = e.factor->residualNow().squaredNorm();
    cost += std::isfinite(chi2) ? std::min(chi2, kCap) : kCap;
  }
  return cost;
}

// Closed-form alignment, with a sanity check of warm-started world placements.
//
// A supplied S_world_trail / T_world_object is the result of an earlier solve. It is the best
// start as long as the observations have changed little, but it can be far off: the earlier
// solve may have had an arbitrary world frame (no position or yaw observation yet), or an
// observation was corrected. Iterating from such a start can end in a local minimum. So both
// starts are built — warm values kept, and everything aligned from scratch — and the one that
// fits the explicit factors better is used.
void alignWithWarmStartCheck(Model& m, std::vector<std::string>& diag) {
  bool any_warm = false;
  for (const TrailEntry& t : m.trails) any_warm = any_warm || t.has_S;
  for (const ObjectEntry& o : m.objects) any_warm = any_warm || (o.has_pose && !o.fixed);

  alignWorld(m, diag);
  if (!any_warm || m.factors.empty()) return;

  const double warm_cost = explicitCost(m);
  std::vector<Sim3> trail_S;
  std::vector<Pose> object_T;
  for (const TrailEntry& t : m.trails) trail_S.push_back(t.S->sim3());
  for (const ObjectEntry& o : m.objects) object_T.push_back(o.v->pose());

  for (TrailEntry& t : m.trails) {
    t.S->setToOriginImpl();
    t.has_S = false;
  }
  for (ObjectEntry& o : m.objects) {
    if (o.fixed) continue;
    o.v->setToOriginImpl();
    o.has_pose = false;
  }
  std::vector<std::string> cold_diag;
  alignWorld(m, cold_diag);
  const double cold_cost = explicitCost(m);
  if (cold_cost < warm_cost) {
    cold_diag.push_back("warm start discarded: the supplied world placement fits the observations worse than a "
                        "fresh alignment (cost " + std::to_string(warm_cost) + " vs " + std::to_string(cold_cost) + ")");
    diag = std::move(cold_diag);
    return;
  }
  for (size_t i = 0; i < m.trails.size(); ++i) {
    m.trails[i].S->setSim3(trail_S[i]);
    m.trails[i].has_S = true;
  }
  for (size_t i = 0; i < m.objects.size(); ++i) {
    m.objects[i].v->setPose(object_T[i]);
    m.objects[i].has_pose = true;
  }
}

}  // namespace

json runSolve(const Problem& problem, const RunHooks& hooks) {
  const Clock clock;
  const Reporter rep{hooks};
  Model m(problem, true);
  omp_set_num_threads(resolveThreads(m.options.threads));
  const bool stride = m.options.keyframe_stride > 1;

  stageInit(m, rep);
  std::vector<BAStats> local;
  stageLocal(m, rep, true, local);
  const std::vector<Pose> after_local = snapshotPoses(m);

  rep.progress("align", kAlign0, "aligning trails and objects");
  std::vector<std::string> diag;
  alignWithWarmStartCheck(m, diag);
  for (const auto& d : diag) rep.diag(d);

  GaugeFix gauge = analyseGauge(m);
  for (const auto& n : gauge.notes) rep.diag("gauge: " + n);

  rep.progress("global", kGlobal0, "joint optimisation");
  const StageProgress on_iter = [&](double f, const std::string& msg) {
    rep.progress("global", kGlobal0 + (kReport0 - kGlobal0) * (stride ? 0.8 : 1.0) * f, msg);
  };
  BAStats global = globalBA(m, gauge, m.options.max_iterations, on_iter);
  rep.diag("global: " + global.describe());
  if (m.options.compute_covariance)
    rep.diag("covariance computed for " + std::to_string(global.covariances) + " of " +
             std::to_string(m.frames.size()) + " frames");
  if (stride) {
    reseedNonKeyframes(m, after_local);
    rep.progress("global", kGlobal0 + (kReport0 - kGlobal0) * 0.8, "pose-only refinement of non-keyframes");
    const BAStats refine = refineNonKeyframes(m, m.options.max_iterations);
    rep.diag("non-keyframe refinement: " + refine.describe());
  }

  rep.progress("report", kReport0, "computing residuals");
  bool finite = std::isfinite(global.final_chi2);
  try {
    checkFinite(m);
  } catch (const SolveError&) {
    finite = false;
  }

  json factors = json::array();
  for (const FactorEntry& e : m.factors) {
    const Eigen::VectorXd r = e.factor->residualNow();
    json res = json::array();
    for (int i = 0; i < r.size(); ++i) res.push_back(std::isfinite(r(i)) ? r(i) : 0.0);
    const double chi2 = r.squaredNorm();
    factors.push_back({{"id", e.id}, {"type", e.type}, {"chi2", std::isfinite(chi2) ? chi2 : 0.0}, {"residual", res}});
  }
  json objects = json::array();
  for (const ObjectEntry& o : m.objects) objects.push_back({{"id", o.id}, {"T_world_object", poseToJson(o.v->pose())}});
  json features = json::array();
  for (const FeatureEntry& f : m.features)
    features.push_back({{"id", f.id}, {"object", m.objects[f.object].id}, {"type", f.type}, {"geometry", f.g->toJson()}});

  std::string status = !finite ? "failed" : (global.converged || !global.ran) ? "converged" : "max_iterations";
  std::string message;
  if (!finite)
    message = "optimisation produced non-finite values";
  else if (!global.ran)
    message = "nothing to optimise";
  else
    message = std::string(global.converged ? "converged" : "iteration limit reached") + " after " +
              std::to_string(global.iterations) + " iterations";
  size_t kf = 0;
  for (const FrameEntry& f : m.frames) kf += f.keyframe;
  if (stride) message += "; " + std::to_string(kf) + " of " + std::to_string(m.frames.size()) + " frames are keyframes";

  json out = {{"format_version", kFormatVersion},
              {"status", status},
              {"summary",
               {{"iterations", global.iterations},
                {"initial_chi2", finite ? global.initial_chi2 : 0.0},
                {"final_chi2", finite ? global.final_chi2 : 0.0},
                {"time_s", clock.seconds()},
                {"message", message}}},
              {"gauge_notes", gauge.notes},
              {"trails", finite ? trailsJson(m) : json::array()},
              {"frames", finite ? framesJson(m) : json::array()},
              {"objects", finite ? objects : json::array()},
              {"features", features},
              {"factors", finite ? factors : json::array()}};
  rep.progress("report", 1.0, status);
  return out;
}

}  // namespace pandora
