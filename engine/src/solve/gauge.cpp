// Gauge analysis: find the freedom the observations do not fix, fix it explicitly and say so.
//
// 1. Per vertex (trail similarity, object pose, free feature geometry): the null space of the
//    vertex' own Gauss-Newton block J^T J over all explicit factors. A direction the factors do
//    not see at all is pinned with a prior on exactly that direction.
// 2. Per connected component of {trails, objects} (connected through explicit factors): the
//    7 world-similarity directions (rotation, translation, scale) applied to the whole
//    component. Unobserved combinations are pinned on one trail of the component, whose
//    tangent is exactly the world-side similarity.
//
// Track factors never see S_world_trail, so only explicit factors matter here.
#include <Eigen/Eigenvalues>
#include <Eigen/SVD>
#include <map>
#include <numeric>
#include <set>

#include "core/factor_edge.h"
#include "solve/stages.h"

namespace pandora {

namespace {

constexpr double kPriorSigma = 1e-3;

Eigen::MatrixXd nullDirections(const Eigen::MatrixXd& H, double abs_tol, double rel_tol) {
  Eigen::SelfAdjointEigenSolver<Eigen::MatrixXd> es(H);
  const double lmax = std::max(es.eigenvalues().maxCoeff(), 0.0);
  std::vector<int> idx;
  for (int i = 0; i < H.rows(); ++i)
    if (es.eigenvalues()(i) <= std::max(abs_tol, rel_tol * lmax)) idx.push_back(i);
  Eigen::MatrixXd V(idx.size(), H.rows());
  for (size_t k = 0; k < idx.size(); ++k) V.row(k) = es.eigenvectors().col(idx[k]).transpose();
  return V;
}

// Rank of a matrix whose rows are unit vectors, with an absolute tolerance.
int rankOf(const Eigen::MatrixXd& A) {
  if (A.rows() == 0 || A.cols() == 0) return 0;
  Eigen::JacobiSVD<Eigen::MatrixXd> svd(A);
  int r = 0;
  for (int i = 0; i < svd.singularValues().size(); ++i)
    if (svd.singularValues()(i) > 1e-4) ++r;
  return r;
}

struct UnionFind {
  std::vector<int> p;
  explicit UnionFind(int n) : p(n) { std::iota(p.begin(), p.end(), 0); }
  int find(int x) { return p[x] == x ? x : p[x] = find(p[x]); }
  void unite(int a, int b) { p[find(a)] = find(b); }
};

Sim3 worldGenerator(int k, double eps) {
  Sim3 G;
  if (k < 3) {
    Vec3 w = Vec3::Zero();
    w(k) = eps;
    G.R = expSO3(w);
  } else if (k < 6) {
    G.t(k - 3) = eps;
  } else {
    G.s = std::exp(eps);
  }
  return G;
}

std::string joinIds(const std::vector<std::string>& ids) {
  std::string s;
  for (size_t i = 0; i < ids.size(); ++i) s += (i ? ", " : "") + ids[i];
  return s;
}

}  // namespace

GaugeFix analyseGauge(Model& m) {
  GaugeFix out;

  // ---- 1. per-vertex null spaces --------------------------------------------------------------
  std::map<ParamBlock*, Eigen::MatrixXd> H;
  auto track = [&](ParamBlock* p) {
    if (!p->g2oVertex()->fixed() && !H.count(p)) H[p] = Eigen::MatrixXd::Zero(p->tangentDim(), p->tangentDim());
  };
  for (TrailEntry& t : m.trails) track(t.S.get());
  for (ObjectEntry& o : m.objects) track(o.v.get());
  for (FeatureEntry& f : m.features) track(f.g->block());

  std::vector<FactorLinearization> lin;
  lin.reserve(m.factors.size());
  for (FactorEntry& e : m.factors) {
    lin.push_back(linearize(*e.factor));
    const FactorLinearization& l = lin.back();
    for (size_t i = 0; i < l.vertices.size(); ++i) {
      auto it = H.find(l.vertices[i]);
      if (it != H.end()) it->second.noalias() += l.jacobians[i].transpose() * l.jacobians[i];
    }
  }

  std::set<ParamBlock*> fully_free;
  for (TrailEntry& t : m.trails) {
    ParamBlock* p = t.S.get();
    if (!H.count(p)) continue;
    const Eigen::MatrixXd V = nullDirections(H[p], 1e-6, 1e-12);
    if (V.rows() == 0) continue;
    if (V.rows() == p->tangentDim()) {
      out.fixed.push_back(p->g2oVertex());
      fully_free.insert(p);
    } else {
      out.priors.push_back(makeGaugePrior(p, V, kPriorSigma));
    }
  }
  std::vector<std::string> unobserved, loose_orientation, loose_pose;
  for (ObjectEntry& o : m.objects) {
    ParamBlock* p = o.v.get();
    if (!H.count(p)) continue;
    const Eigen::MatrixXd V = nullDirections(H[p], 1e-6, 1e-12);
    if (V.rows() == 0) continue;
    if (V.rows() == p->tangentDim()) {
      out.fixed.push_back(p->g2oVertex());
      unobserved.push_back(o.id);
      continue;
    }
    out.priors.push_back(makeGaugePrior(p, V, kPriorSigma));
    const int rot = rankOf(V.leftCols(3));
    (rot == int(V.rows()) ? loose_orientation : loose_pose).push_back(o.id);
  }
  if (!unobserved.empty())
    out.notes.push_back("objects without any observation keep their initial pose: " + joinIds(unobserved));
  if (!loose_orientation.empty())
    out.notes.push_back("orientation of these objects is not (fully) determined by their annotations and is kept "
                        "at its initial value: " + joinIds(loose_orientation));
  if (!loose_pose.empty())
    out.notes.push_back("pose of these objects is only partly determined by their annotations; the undetermined "
                        "part is kept at its initial value: " + joinIds(loose_pose));
  for (FeatureEntry& f : m.features) {
    ParamBlock* p = f.g->block();
    if (!H.count(p)) continue;
    const Eigen::MatrixXd V = nullDirections(H[p], 1e-6, 1e-12);
    if (V.rows() == 0) continue;
    if (V.rows() == p->tangentDim())
      out.fixed.push_back(p->g2oVertex());
    else
      out.priors.push_back(makeGaugePrior(p, V, kPriorSigma));
    out.notes.push_back("free feature '" + f.id + "': geometry is not fully determined by its annotations (" +
                        std::to_string(V.rows()) + " of " + std::to_string(p->tangentDim()) +
                        " degrees of freedom kept at the initial value)");
  }

  // ---- 2. world similarity per connected component -------------------------------------------
  // nodes: trails, then objects
  const int nt = int(m.trails.size()), no = int(m.objects.size());
  std::map<const ParamBlock*, int> node;
  for (int i = 0; i < nt; ++i) node[m.trails[i].S.get()] = i;
  for (int i = 0; i < no; ++i) node[m.objects[i].v.get()] = nt + i;
  UnionFind uf(nt + no);
  for (FactorEntry& e : m.factors) {
    int first = -1;
    for (ParamBlock* p : e.factor->slots()) {
      auto it = node.find(p);
      if (it == node.end()) continue;
      if (first < 0) first = it->second; else uf.unite(first, it->second);
    }
  }
  std::map<int, std::vector<int>> components;
  for (int i = 0; i < nt + no; ++i) components[uf.find(i)].push_back(i);

  int trail_components = 0;
  for (auto& [root, members] : components)
    for (int i : members)
      if (i < nt) { ++trail_components; break; }

  for (auto& [root, members] : components) {
    std::vector<int> comp_trails;
    std::vector<ParamBlock*> movable;
    std::set<const ParamBlock*> in_component;
    for (int i : members) {
      ParamBlock* p = i < nt ? static_cast<ParamBlock*>(m.trails[i].S.get())
                             : static_cast<ParamBlock*>(m.objects[i - nt].v.get());
      in_component.insert(p);
      if (i < nt) comp_trails.push_back(i);
      if (i >= nt && m.objects[i - nt].fixed) continue;  // fixed objects define the world
      movable.push_back(p);
    }
    if (comp_trails.empty()) continue;
    std::vector<std::string> ids;
    for (int i : comp_trails) ids.push_back(m.trails[i].id);
    const std::string prefix =
        trail_components > 1 ? "trail" + std::string(ids.size() > 1 ? "s " : " ") + joinIds(ids) + ": " : "";

    std::vector<const Factor*> touching;
    for (FactorEntry& e : m.factors)
      for (ParamBlock* p : e.factor->slots())
        if (in_component.count(p)) { touching.push_back(e.factor.get()); break; }
    std::vector<const Factor*> pins;
    for (auto& pr : out.priors)
      if (in_component.count(pr->slots()[0])) pins.push_back(pr.get());

    auto stacked = [&](const std::vector<const Factor*>& fs) {
      std::vector<double> r;
      for (const Factor* f : fs) {
        const Eigen::VectorXd v = f->residualNow();
        r.insert(r.end(), v.data(), v.data() + v.size());
      }
      return Eigen::Map<Eigen::VectorXd>(r.data(), r.size()).eval();
    };
    auto jacobianOf = [&](const std::vector<const Factor*>& fs) {
      const double eps = 1e-5;
      Eigen::MatrixXd J;
      for (int k = 0; k < 7; ++k) {
        Eigen::VectorXd r[2];
        for (int s = 0; s < 2; ++s) {
          const Sim3 G = worldGenerator(k, s == 0 ? eps : -eps);
          for (ParamBlock* p : movable) {
            p->g2oVertex()->push();
            p->applyWorldTransform(G);
          }
          r[s] = stacked(fs);
          for (ParamBlock* p : movable) p->g2oVertex()->pop();
        }
        if (k == 0) J.resize(r[0].size(), 7);
        J.col(k) = (r[0] - r[1]) / (2 * eps);
      }
      return J;
    };

    const Eigen::MatrixXd J0 = jacobianOf(touching);
    const Eigen::MatrixXd M0 = J0.transpose() * J0;
    const Eigen::MatrixXd N = nullDirections(M0, 1e-4, 1e-9);  // rows: [omega(3) upsilon(3) sigma]
    if (N.rows() > 0) {
      const int rot = rankOf(N.leftCols(3));
      const bool scale = N.col(6).norm() > 1e-4;
      Eigen::MatrixXd RS(N.rows(), 4);
      RS << N.leftCols(3), N.col(6);
      const int trans = int(N.rows()) - rankOf(RS);
      {
        if (touching.empty() && trail_components > 1)
          out.notes.push_back(prefix + "no annotations or observations: placement relative to the other trails is arbitrary");
        // (one camera position fixes neither scale nor heading: the scene can still be scaled and
        // turned about that point)
        if (scale)
          out.notes.push_back(prefix + "scale is arbitrary: fixing it needs a scale observation, features of known "
                                       "size or two camera positions");
        if (rot >= 3) {
          out.notes.push_back(prefix + "orientation is arbitrary: fixing it needs tilt and yaw observations (or a "
                                       "levelled motion type) or three camera positions that are not in line");
        } else if (rot > 0) {
          // is the free rotation about the vertical?
          Eigen::JacobiSVD<Eigen::MatrixXd> svd(N.leftCols(3), Eigen::ComputeFullV);
          const Vec3 axis = svd.matrixV().col(0);
          if (rot == 1 && std::abs(axis.z()) > 0.99)
            out.notes.push_back(prefix + "yaw (heading) is arbitrary: fixing it needs a yaw observation or two camera "
                                         "positions that differ horizontally");
          else
            out.notes.push_back(prefix + "orientation is only partly determined (" + std::to_string(rot) +
                                " rotational degree(s) of freedom are arbitrary)");
        }
        if (trans > 0)
          out.notes.push_back(prefix + "position is arbitrary" +
                              (trans < 3 ? " along " + std::to_string(trans) + " direction(s)" : "") +
                              ": no position observation or fixed object");
      }
    }

    // pin what the per-vertex priors have not already pinned
    ParamBlock* ref = nullptr;
    for (int i : comp_trails)
      if (!fully_free.count(m.trails[i].S.get())) { ref = m.trails[i].S.get(); break; }
    if (!ref) continue;  // every trail of the component is fixed outright
    std::vector<const Factor*> all = touching;
    all.insert(all.end(), pins.begin(), pins.end());
    const Eigen::MatrixXd J1 = jacobianOf(all);
    const Eigen::MatrixXd N1 = nullDirections(J1.transpose() * J1, 1e-4, 1e-9);
    if (N1.rows() > 0) out.priors.push_back(makeGaugePrior(ref, N1, kPriorSigma));
  }
  return out;
}

}  // namespace pandora
