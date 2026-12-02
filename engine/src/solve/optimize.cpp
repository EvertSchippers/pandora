#include <g2o/core/batch_stats.h>
#include <g2o/core/block_solver.h>
#include <g2o/core/hyper_graph_action.h>
#include <g2o/core/optimization_algorithm_levenberg.h>
#include <g2o/core/robust_kernel_impl.h>
#include <g2o/core/sparse_optimizer.h>
#include <g2o/solvers/eigen/linear_solver_eigen.h>
#include <omp.h>

#include <chrono>
#include <deque>
#include <thread>

#include "core/factor_edge.h"
#include "factors/common.h"
#include "factors/track_bearing.h"
#include "solve/stages.h"

namespace pandora {

namespace {
double wallTime() {
  return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
}
}  // namespace

std::string BAStats::describe() const {
  if (!ran) return "nothing to optimise";
  char buf[256];
  std::snprintf(buf, sizeof buf, "%zu vertices, %zu edges, %d iterations, chi2 %.6g -> %.6g, build %.2f s, solve %.2f s%s",
                vertices, edges, iterations, initial_chi2, final_chi2, build_s, solve_s,
                converged ? "" : " (iteration limit)");
  return buf;
}

int resolveThreads(int requested) {
  if (requested > 0) return requested;
  const unsigned hw = std::thread::hardware_concurrency();
  return hw == 0 ? 1 : int(hw);
}

// ---- internal gauge factors -----------------------------------------------------------------
namespace {

// Keeps the trail-internal scale where init put it: |t_trail_anchor| = distance. The scale of a
// trail lives in S_world_trail; without this the two would be redundant.
class TrailScaleGaugeFactor final : public AutoDiffFactor<TrailScaleGaugeFactor, 1, 7> {
 public:
  TrailScaleGaugeFactor(FrameVertex* anchor, double distance, double sigma)
      : distance_(distance), sigma_(sigma) {
    addSlot(anchor);
  }
  template <class T>
  void residual(const T* const* x, T* r) const {
    r[0] = (safeNorm<T>(vec3(x[0] + 4)) - T(distance_)) / T(sigma_);
  }

 private:
  double distance_, sigma_;
};

// Pins tangent directions of one vertex at its current value: r = V * delta / sigma, with delta
// the tangent displacement from the linearisation point (first order).
class GaugePriorFactor final : public Factor {
 public:
  GaugePriorFactor(ParamBlock* v, const Eigen::MatrixXd& directions, double sigma) {
    addSlot(v);
    const int a = v->ambientDim(), d = v->tangentDim();
    x0_.resize(a);
    v->getAmbient(x0_.data());
    Eigen::Matrix<double, Eigen::Dynamic, Eigen::Dynamic, Eigen::RowMajor> P(a, d);
    v->plusJacobian(P.data());
    const Eigen::MatrixXd Pd = P;
    const Eigen::MatrixXd pinv = (Pd.transpose() * Pd).ldlt().solve(Pd.transpose());  // d x a
    M_ = directions * pinv / sigma;                                                  // k x a
  }
  int residualDim() const override { return int(M_.rows()); }
  void evaluate(const double* const* x, double* r, double** jac) const override {
    const int a = int(x0_.size());
    Eigen::Map<const Eigen::VectorXd> xv(x[0], a);
    Eigen::Map<Eigen::VectorXd>(r, M_.rows()) = M_ * (xv - x0_);
    if (jac && jac[0])
      Eigen::Map<Eigen::Matrix<double, Eigen::Dynamic, Eigen::Dynamic, Eigen::RowMajor>>(
          jac[0], M_.rows(), a) = M_;
  }

 private:
  Eigen::VectorXd x0_;
  Eigen::MatrixXd M_;
};

}  // namespace

std::unique_ptr<Factor> makeTrailScaleGauge(FrameVertex* anchor, double distance, double sigma) {
  return std::make_unique<TrailScaleGaugeFactor>(anchor, distance, sigma);
}

std::unique_ptr<Factor> makeGaugePrior(ParamBlock* vertex, const Eigen::MatrixXd& directions, double sigma) {
  return std::make_unique<GaugePriorFactor>(vertex, directions, sigma);
}

// ---- one optimisation run -------------------------------------------------------------------
namespace {

// BlockSolverX that can also return marginal covariances of pose vertices with the landmarks
// marginalised out (g2o's own computeMarginals inverts H_pp only, i.e. it treats the landmarks
// as known).
class MarginalBlockSolverX final : public g2o::BlockSolverX {
 public:
  using g2o::BlockSolverX::BlockSolverX;
  bool poseMarginals(g2o::SparseBlockMatrix<g2o::MatrixX>& spinv, const std::vector<std::pair<int, int>>& blocks) {
    // rebuild the (undamped) normal equations and their Schur complement at the current estimate
    buildSystem();  // (its return value carries no information in g2o)
    if (!solve()) return false;
    return _linearSolver->solvePattern(spinv, blocks, _doSchur ? *_Hschur : *_Hpp);
  }
};

class IterationAction final : public g2o::HyperGraphAction {
 public:
  IterationAction(int max_iterations, const StageProgress* progress, double gain_tolerance)
      : max_iterations_(max_iterations), progress_(progress), gain_tolerance_(gain_tolerance) {}
  g2o::HyperGraphAction* operator()(const g2o::HyperGraph* graph, Parameters* parameters) override {
    auto* opt = const_cast<g2o::SparseOptimizer*>(static_cast<const g2o::SparseOptimizer*>(graph));
    auto* it = dynamic_cast<ParametersIteration*>(parameters);
    if (!it || it->iteration < 0) return this;
    opt->computeActiveErrors();
    const double chi2 = opt->activeRobustChi2();
    if (last_chi2 >= 0) {
      const double gain = (last_chi2 - chi2) / std::max(chi2, 1e-12);
      if (gain >= 0 && gain < gain_tolerance_) {
        stop = true;
        converged = true;
      }
    }
    last_chi2 = chi2;
    iterations = it->iteration + 1;
    if (progress_ && *progress_)
      (*progress_)(double(iterations) / std::max(1, max_iterations_),
                   "iteration " + std::to_string(iterations) + ", chi2 " + std::to_string(chi2));
    return this;
  }
  bool stop = false;
  bool converged = false;
  double last_chi2 = -1;
  int iterations = 0;

 private:
  int max_iterations_;
  const StageProgress* progress_;
  double gain_tolerance_;
};

class Stage {
 public:
  enum class Blocks { k6x3, kDynamic };

  explicit Stage(Blocks blocks, double initial_lambda = 0) : t_created_(wallTime()) {
    std::unique_ptr<g2o::Solver> solver;
    if (blocks == Blocks::k6x3) {
      auto linear = std::make_unique<g2o::LinearSolverEigen<g2o::BlockSolver_6_3::PoseMatrixType>>();
      solver = std::make_unique<g2o::BlockSolver_6_3>(std::move(linear));
    } else {
      auto linear = std::make_unique<g2o::LinearSolverEigen<g2o::BlockSolverX::PoseMatrixType>>();
      auto dynamic = std::make_unique<MarginalBlockSolverX>(std::move(linear));
      marginal_solver_ = dynamic.get();
      solver = std::move(dynamic);
    }
    auto lm = std::make_unique<g2o::OptimizationAlgorithmLevenberg>(std::move(solver));
    if (initial_lambda > 0) lm->setUserLambdaInit(initial_lambda);
    algorithm_ = std::move(lm);
    optimizer_.setAlgorithm(algorithm_.get());
    optimizer_.setVerbose(false);
  }

  ~Stage() {
    // Vertices outlive the stage: drop their links to the edges that die here.
    for (ParamBlock* p : blocks_) p->detachFromGraph();
    for (auto it = fixed_backup_.rbegin(); it != fixed_backup_.rend(); ++it) it->first->setFixed(it->second);
    optimizer_.clear();
    optimizer_.setAlgorithm(nullptr);
  }

  void addVertex(ParamBlock* p) {
    g2o::OptimizableGraph::Vertex* v = p->g2oVertex();
    if (optimizer_.vertex(v->id()) != nullptr) return;
    if (!optimizer_.addVertex(v)) throw SolveError("internal: vertex could not be added to the optimiser");
    blocks_.push_back(p);
  }
  bool has(const g2o::OptimizableGraph::Vertex* v) const { return optimizer_.vertex(v->id()) != nullptr; }

  // Temporarily (for the lifetime of the stage) fix / release a vertex.
  void setFixed(g2o::OptimizableGraph::Vertex* v, bool fixed) {
    fixed_backup_.emplace_back(v, v->fixed());
    v->setFixed(fixed);
  }

  void addTrack(FrameVertex* f, LandmarkVertex* l, const Vec3& bearing, double sigma, double huber) {
    TrackBearingEdge& e = tracks_.emplace_back(f, l, bearing, sigma);
    if (huber > 0) {
      g2o::RobustKernelHuber& k = kernels_.emplace_back();
      k.setDelta(huber);
      e.setRobustKernel(&k);
    }
    if (!optimizer_.addEdge(&e)) throw SolveError("internal: track edge could not be added");
  }

  void addFactor(const Factor* factor, double huber) {
    for (ParamBlock* p : factor->slots()) addVertex(p);
    FactorEdge& e = factors_.emplace_back(factor);
    if (huber > 0) {
      g2o::RobustKernelHuber& k = kernels_.emplace_back();
      k.setDelta(huber);
      e.setRobustKernel(&k);
    }
    if (!optimizer_.addEdge(&e)) throw SolveError("internal: factor edge could not be added");
  }

  size_t edgeCount() const { return tracks_.size() + factors_.size(); }

  // gain_tolerance: stop when the relative chi2 decrease of an iteration falls below it.
  BAStats run(int max_iterations, const StageProgress* progress = nullptr, double gain_tolerance = 1e-6) {
    BAStats st;
    if (edgeCount() == 0) return st;
    st.edges = edgeCount();
    st.vertices = blocks_.size();
    bool any_free = false;
    for (auto& [id, v] : optimizer_.vertices())
      if (!static_cast<g2o::OptimizableGraph::Vertex*>(v)->fixed()) any_free = true;
    if (!optimizer_.initializeOptimization()) return st;
    optimizer_.computeActiveErrors();
    st.initial_chi2 = st.final_chi2 = optimizer_.activeRobustChi2();
    st.ran = true;
    st.build_s = wallTime() - t_created_;
    const double t_solve = wallTime();
    if (!any_free || max_iterations <= 0) {
      st.converged = !any_free;
      return st;
    }
    IterationAction action(max_iterations, progress, gain_tolerance);
    optimizer_.setForceStopFlag(&action.stop);
    optimizer_.addPostIterationAction(&action);
    if (std::getenv("PANDORA_PROFILE")) optimizer_.setComputeBatchStatistics(true);
    const int done = optimizer_.optimize(max_iterations);
    if (std::getenv("PANDORA_PROFILE")) {
      double lin = 0, quad = 0, schur = 0, solve = 0, upd = 0, res = 0;
      for (const auto& b : optimizer_.batchStatistics()) {
        lin += b.timeLinearize; quad += b.timeQuadraticForm; schur += b.timeSchurComplement;
        solve += b.timeLinearSolver + b.timeNumericDecomposition + b.timeSymbolicDecomposition;
        upd += b.timeUpdate; res += b.timeResiduals;
      }
      std::fprintf(stderr, "profile: residuals %.2f linearize %.2f quadform %.2f schur %.2f linsolve %.2f update %.2f\n",
                   res, lin, quad, schur, solve, upd);
    }
    optimizer_.removePostIterationAction(&action);
    optimizer_.setForceStopFlag(nullptr);
    optimizer_.computeActiveErrors();
    st.final_chi2 = optimizer_.activeRobustChi2();
    st.iterations = std::max(done, 0);
    // LM also stops by itself when it cannot find a better step
    st.converged = action.converged || (done >= 0 && done < max_iterations);
    if (!std::isfinite(st.final_chi2)) st.converged = false;
    st.solve_s = wallTime() - t_solve;
    return st;
  }

  // 6x6 marginal covariance of T_trail_frame (tangent [rotation, translation]) for every frame
  // that took part in the last run. Returns the number of frames filled in.
  size_t computeFrameCovariances(Model& m) {
    if (!marginal_solver_) return 0;
    std::vector<std::pair<int, int>> blocks;
    std::vector<FrameEntry*> owners;
    for (FrameEntry& f : m.frames) {
      if (!has(f.v.get()) || f.v->fixed() || f.v->hessianIndex() < 0) continue;
      blocks.emplace_back(f.v->hessianIndex(), f.v->hessianIndex());
      owners.push_back(&f);
    }
    if (blocks.empty()) return 0;
    g2o::SparseBlockMatrix<g2o::MatrixX> spinv;
    if (!marginal_solver_->poseMarginals(spinv, blocks)) return 0;
    size_t filled = 0;
    for (size_t i = 0; i < owners.size(); ++i) {
      const g2o::MatrixX* b = spinv.block(blocks[i].first, blocks[i].second);
      if (!b || b->rows() != 6 || b->cols() != 6 || !b->allFinite()) continue;
      owners[i]->covariance.resize(36);
      for (int r = 0; r < 6; ++r)
        for (int c = 0; c < 6; ++c) owners[i]->covariance[r * 6 + c] = (*b)(r, c);
      ++filled;
    }
    return filled;
  }

  g2o::SparseOptimizer& optimizer() { return optimizer_; }

 private:
  g2o::SparseOptimizer optimizer_;
  std::unique_ptr<g2o::OptimizationAlgorithm> algorithm_;
  std::deque<TrackBearingEdge> tracks_;
  std::deque<FactorEdge> factors_;
  std::deque<g2o::RobustKernelHuber> kernels_;
  std::vector<std::pair<g2o::OptimizableGraph::Vertex*, bool>> fixed_backup_;
  std::vector<ParamBlock*> blocks_;
  double t_created_;
  MarginalBlockSolverX* marginal_solver_ = nullptr;
};

// Initial Levenberg-Marquardt damping. g2o's default (1e-5 * largest Hessian diagonal) is far
// above the curvature of the long-wavelength modes of a long trail (drift) and costs ~10 extra
// iterations while it decays; LM still raises the damping by itself when a step is rejected.
constexpr double kLocalInitialLambda = 0.1;    // from the init stage: rough start
constexpr double kGlobalInitialLambda = 0.01;  // after local BA / warm start: close to the optimum
constexpr double kLocalGainTolerance = 1e-4;   // relative chi2 decrease per iteration (global: 1e-6)

// Adds the keyframes (or all frames), valid landmarks and track edges of one trail.
// Returns the number of track edges.
size_t addTrailTracks(Stage& stage, Model& m, int trail, bool keyframes_only) {
  TrailEntry& t = m.trails[trail];
  auto included = [&](const FrameEntry& f) { return f.has_pose && (!keyframes_only || f.keyframe); };
  size_t edges = 0;
  for (int fi : t.frames)
    if (included(m.frames[fi])) stage.addVertex(m.frames[fi].v.get());
  for (int li : t.landmarks) {
    LandmarkEntry& lm = m.landmarks[li];
    if (!lm.valid) continue;
    int count = 0;
    for (uint32_t k = lm.obs_begin; k < lm.obs_end; ++k)
      if (included(m.frames[m.frameByIndex(m.tracks[m.landmark_obs[k]].frame_index)])) ++count;
    if (count < 2) continue;
    stage.addVertex(lm.v.get());
    for (uint32_t k = lm.obs_begin; k < lm.obs_end; ++k) {
      const size_t rec = m.landmark_obs[k];
      FrameEntry& f = m.frames[m.frameByIndex(m.tracks[rec].frame_index)];
      if (!included(f)) continue;
      stage.addTrack(f.v.get(), lm.v.get(), m.bearing(rec), m.options.track_sigma_rad, m.options.huber_delta);
      ++edges;
    }
  }
  return edges;
}

// The frame farthest from the trail origin carries the internal scale constraint.
std::unique_ptr<Factor> trailScaleGauge(Model& m, int trail, bool keyframes_only) {
  TrailEntry& t = m.trails[trail];
  FrameVertex* anchor = nullptr;
  double best = 0;
  for (int fi : t.frames) {
    FrameEntry& f = m.frames[fi];
    if (!f.has_pose || (keyframes_only && !f.keyframe)) continue;
    const double d = f.v->estimate().t.norm();
    if (d > best) {
      best = d;
      anchor = f.v.get();
    }
  }
  if (!anchor || best < 1e-9) return nullptr;
  return makeTrailScaleGauge(anchor, best, 1e-4 * best);
}

}  // namespace

BAStats localBA(Model& m, int trail, int max_iterations) {
  TrailEntry& t = m.trails[trail];
  const bool kf_only = m.options.keyframe_stride > 1;
  Stage stage(Stage::Blocks::k6x3, kLocalInitialLambda);
  if (addTrailTracks(stage, m, trail, kf_only) == 0) return {};
  stage.setFixed(m.frames[t.frames[t.central]].v.get(), true);
  auto gauge = trailScaleGauge(m, trail, kf_only);
  if (gauge) stage.addFactor(gauge.get(), 0.0);
  // The joint optimisation follows and polishes: stop the per-trail adjustment a little earlier.
  return stage.run(max_iterations, nullptr, kLocalGainTolerance);
}

BAStats globalBA(Model& m, GaugeFix& gauge, int max_iterations, const StageProgress& progress) {
  const bool kf_only = m.options.keyframe_stride > 1;
  Stage stage(Stage::Blocks::kDynamic, kGlobalInitialLambda);
  std::vector<std::unique_ptr<Factor>> scale_gauges;
  for (size_t ti = 0; ti < m.trails.size(); ++ti) {
    TrailEntry& t = m.trails[ti];
    addTrailTracks(stage, m, int(ti), kf_only);
    stage.setFixed(m.frames[t.frames[t.central]].v.get(), true);
    if (auto g = trailScaleGauge(m, int(ti), kf_only)) {
      stage.addFactor(g.get(), 0.0);
      scale_gauges.push_back(std::move(g));
    }
  }
  for (FactorEntry& e : m.factors) {
    bool ok = true;
    for (ParamBlock* p : e.factor->slots())
      if (auto* fv = dynamic_cast<FrameVertex*>(p))
        if (kf_only && !stage.has(fv)) ok = false;
    if (!ok) continue;
    stage.addFactor(e.factor.get(), e.info->robust_default ? m.options.huber_delta : 0.0);
  }
  for (auto& p : gauge.priors) stage.addFactor(p.get(), 0.0);
  for (auto* v : gauge.fixed) stage.setFixed(v, true);
  BAStats st = stage.run(max_iterations, &progress);
  if (m.options.compute_covariance && st.ran) st.covariances = stage.computeFrameCovariances(m);
  return st;
}

BAStats refineNonKeyframes(Model& m, int max_iterations) {
  Stage stage(Stage::Blocks::k6x3);
  // Only landmarks that took part in the keyframe bundle adjustment (>= 2 keyframe sightings)
  // are trustworthy; the others still sit where the init stage triangulated them.
  std::vector<char> adjusted(m.landmarks.size(), 0);
  for (size_t l = 0; l < m.landmarks.size(); ++l) {
    const LandmarkEntry& lm = m.landmarks[l];
    int count = 0;
    for (uint32_t k = lm.obs_begin; k < lm.obs_end && count < 2; ++k)
      if (m.frames[m.frameByIndex(m.tracks[m.landmark_obs[k]].frame_index)].keyframe) ++count;
    adjusted[l] = lm.valid && count >= 2;
  }
  size_t free_frames = 0;
  for (FrameEntry& f : m.frames) {
    if (f.keyframe || !f.has_pose) continue;
    ++free_frames;
    stage.addVertex(f.v.get());
    for (size_t rec = f.obs_begin; rec < f.obs_end; ++rec) {
      const int l = m.record_landmark[rec];
      if (l < 0 || !adjusted[l]) continue;
      LandmarkVertex* lv = m.landmarks[l].v.get();
      if (!stage.has(lv)) {
        stage.addVertex(lv);
        stage.setFixed(lv, true);
      }
      stage.addTrack(f.v.get(), lv, m.bearing(rec), m.options.track_sigma_rad, m.options.huber_delta);
    }
  }
  if (free_frames == 0) return {};
  for (FactorEntry& e : m.factors) {
    bool touches = false;
    for (ParamBlock* p : e.factor->slots())
      if (auto* fv = dynamic_cast<FrameVertex*>(p))
        if (stage.has(fv) && !fv->fixed()) touches = true;
    if (!touches) continue;
    for (ParamBlock* p : e.factor->slots()) {
      g2o::OptimizableGraph::Vertex* v = p->g2oVertex();
      if (!stage.has(v)) {
        stage.addVertex(p);
        stage.setFixed(v, true);
      }
    }
    stage.addFactor(e.factor.get(), e.info->robust_default ? m.options.huber_delta : 0.0);
  }
  return stage.run(max_iterations);
}

}  // namespace pandora
