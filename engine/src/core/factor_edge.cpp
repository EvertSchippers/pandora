#include "core/factor_edge.h"

#include <algorithm>

namespace pandora {

namespace {
using RowMat = Eigen::Matrix<double, Eigen::Dynamic, Eigen::Dynamic, Eigen::RowMajor>;

struct Scratch {
  std::vector<double> ambient;
  std::vector<const double*> x;
  std::vector<double> jac_store;
  std::vector<double*> jac;
};

void gather(const Factor& f, Scratch& s, bool with_jacobian) {
  const auto& slots = f.slots();
  int total = 0;
  for (auto* p : slots) total += p->ambientDim();
  s.ambient.resize(total);
  s.x.resize(slots.size());
  int off = 0;
  for (size_t i = 0; i < slots.size(); ++i) {
    slots[i]->getAmbient(s.ambient.data() + off);
    s.x[i] = s.ambient.data() + off;
    off += slots[i]->ambientDim();
  }
  if (with_jacobian) {
    s.jac_store.assign(size_t(total) * f.residualDim(), 0.0);
    s.jac.resize(slots.size());
    off = 0;
    for (size_t i = 0; i < slots.size(); ++i) {
      s.jac[i] = s.jac_store.data() + size_t(off) * f.residualDim();
      off += slots[i]->ambientDim();
    }
  }
}
}  // namespace

FactorEdge::FactorEdge(const Factor* factor) : factor_(factor) {
  setDimension(factor->residualDim());
  const auto& slots = factor->slots();
  std::vector<ParamBlock*> unique;
  for (auto* p : slots) {
    auto it = std::find(unique.begin(), unique.end(), p);
    slot_vertex_.push_back(int(it - unique.begin()));
    if (it == unique.end()) unique.push_back(p);
    slot_offset_.push_back(ambient_total_);
    ambient_total_ += p->ambientDim();
  }
  resize(unique.size());
  for (size_t i = 0; i < unique.size(); ++i) setVertex(i, unique[i]->g2oVertex());
  _error = Eigen::VectorXd::Zero(factor->residualDim());
  _information = Eigen::MatrixXd::Identity(factor->residualDim(), factor->residualDim());
}

void FactorEdge::computeError() {
  Scratch s;
  gather(*factor_, s, false);
  factor_->evaluate(s.x.data(), _error.data(), nullptr);
}

void FactorEdge::linearizeOplus() {
  Scratch s;
  gather(*factor_, s, true);
  const int m = factor_->residualDim();
  Eigen::VectorXd r(m);
  factor_->evaluate(s.x.data(), r.data(), s.jac.data());
  for (auto& J : _jacobianOplus) J.setZero();
  const auto& slots = factor_->slots();
  double plus[16 * 16];
  for (size_t i = 0; i < slots.size(); ++i) {
    const int a = slots[i]->ambientDim(), d = slots[i]->tangentDim();
    if (slots[i]->g2oVertex()->fixed()) continue;
    slots[i]->plusJacobian(plus);
    Eigen::Map<const RowMat> Ja(s.jac[i], m, a);
    Eigen::Map<const RowMat> P(plus, a, d);
    _jacobianOplus[slot_vertex_[i]].noalias() += Ja * P;
  }
}

FactorLinearization linearize(const Factor& factor) {
  FactorLinearization out;
  Scratch s;
  gather(factor, s, true);
  const int m = factor.residualDim();
  out.residual.resize(m);
  factor.evaluate(s.x.data(), out.residual.data(), s.jac.data());
  const auto& slots = factor.slots();
  double plus[16 * 16];
  for (size_t i = 0; i < slots.size(); ++i) {
    auto it = std::find(out.vertices.begin(), out.vertices.end(), slots[i]);
    size_t k = size_t(it - out.vertices.begin());
    const int a = slots[i]->ambientDim(), d = slots[i]->tangentDim();
    if (it == out.vertices.end()) {
      out.vertices.push_back(slots[i]);
      out.jacobians.emplace_back(Eigen::MatrixXd::Zero(m, d));
    }
    slots[i]->plusJacobian(plus);
    Eigen::Map<const RowMat> Ja(s.jac[i], m, a);
    Eigen::Map<const RowMat> P(plus, a, d);
    out.jacobians[k].noalias() += Ja * P;
  }
  return out;
}

}  // namespace pandora
