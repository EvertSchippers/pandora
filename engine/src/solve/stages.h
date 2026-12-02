// The solve stages (ARCHITECTURE §7): init -> local -> align -> global (+ gauge) -> report.
#pragma once
#include <functional>
#include <memory>
#include <string>
#include <vector>

#include "solve/model.h"

namespace pandora {

// fraction in [0,1] within the stage, message
using StageProgress = std::function<void(double, const std::string&)>;

struct BAStats {
  int iterations = 0;
  double initial_chi2 = 0, final_chi2 = 0;
  bool converged = false;
  bool ran = false;
  double build_s = 0, solve_s = 0;  // graph construction / optimisation wall time
  size_t vertices = 0, edges = 0;
  size_t covariances = 0;  // frames whose covariance was computed
  std::string describe() const;
};

// ---- init -----------------------------------------------------------------------------------
// Frame-in-trail poses from the supplied frame-to-frame poses (rotation chaining, translation
// scale propagated through triangulated tracks), central frame = identity, mean consecutive
// baseline = 1. Frames that already have poses are kept (re-gauged so the central frame is
// identity). Then triangulates the trail's landmarks.
void initTrail(Model& m, int trail);
// Linear (midpoint) triangulation from the current frame poses. Returns the number of valid
// landmarks of the trail.
// keyframes_only: use only keyframe poses (after a keyframe-only bundle adjustment the other
// frames are stale).
int triangulateTrail(Model& m, int trail, bool only_invalid, bool keyframes_only = false);

// Gauss-Newton refinement of each valid landmark with the frame poses held fixed (independent
// 3x3 problems). Cheap; makes linear triangulations (and warm starts) consistent with the poses.
void refineLandmarks(Model& m, int trail, bool keyframes_only = false, int iterations = 5);

// ---- local ----------------------------------------------------------------------------------
BAStats localBA(Model& m, int trail, int max_iterations);

// ---- align ----------------------------------------------------------------------------------
// Closed-form initial S_world_trail / T_world_object from the factors' AlignHints.
void alignWorld(Model& m, std::vector<std::string>& diagnostics);

// ---- gauge ----------------------------------------------------------------------------------
struct GaugeFix {
  std::vector<std::string> notes;
  std::vector<std::unique_ptr<Factor>> priors;  // pin unobserved directions
  std::vector<g2o::OptimizableGraph::Vertex*> fixed;  // vertices fixed entirely (to be released afterwards)
};
GaugeFix analyseGauge(Model& m);

// ---- global ---------------------------------------------------------------------------------
BAStats globalBA(Model& m, GaugeFix& gauge, int max_iterations, const StageProgress& progress);
// Pose-only refinement of the non-keyframes (keyframe_stride > 1): everything else is fixed.
BAStats refineNonKeyframes(Model& m, int max_iterations);

// Internal (non-registered) factors used to fix gauge freedom.
std::unique_ptr<Factor> makeTrailScaleGauge(FrameVertex* anchor, double distance, double sigma);
std::unique_ptr<Factor> makeGaugePrior(ParamBlock* vertex, const Eigen::MatrixXd& directions, double sigma);

// Thread count actually used for `options.threads`.
int resolveThreads(int requested);

}  // namespace pandora
