// The one g2o edge type that carries any registered Factor.
#pragma once
#include <g2o/core/base_variable_sized_edge.h>

#include "core/factor.h"

namespace pandora {

class FactorEdge final : public g2o::BaseVariableSizedEdge<Eigen::Dynamic, Eigen::VectorXd> {
 public:
  explicit FactorEdge(const Factor* factor);
  void computeError() override;
  void linearizeOplus() override;
  bool read(std::istream&) override { return false; }
  bool write(std::ostream&) const override { return false; }
  const Factor* factor() const { return factor_; }

 private:
  const Factor* factor_;
  std::vector<int> slot_vertex_;  // slot -> index into the edge's (unique) vertices
  std::vector<int> slot_offset_;  // slot -> offset into the ambient buffer
  int ambient_total_ = 0;
};

// Whitened Jacobian of a factor with respect to the tangent of each unique vertex it touches
// (same computation as FactorEdge::linearizeOplus, without a graph).
struct FactorLinearization {
  Eigen::VectorXd residual;
  std::vector<ParamBlock*> vertices;       // unique
  std::vector<Eigen::MatrixXd> jacobians;  // residual x tangentDim per vertex
};
FactorLinearization linearize(const Factor& factor);

}  // namespace pandora
