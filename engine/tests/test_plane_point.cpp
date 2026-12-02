// Test of the demonstration factor `plane_point` (see engine/docs/adding-a-factor.md).
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_floating_point.hpp>

#include "mini_world.h"
#include "solve/pipeline.h"

using namespace pandora;
using namespace pandora::test;
using Catch::Matchers::WithinAbs;

TEST_CASE("plane_point: zero on the plane, signed distance off it, Jacobian", "[factors][plane_point]") {
  MiniWorld w(11);
  const Vec3 n = Vec3(0.2, -0.1, 1.0).normalized();
  const double offset = 0.4, sigma = 0.02;
  // a point of o1 that lies on the plane n·x = offset of o0
  const Vec3 on_plane_in_o0 = offset * n + 0.7 * n.cross(Vec3::UnitX());
  const Vec3 in_o1 = w.objects[1].pose().inverse() * (w.objects[0].pose() * on_plane_in_o0);
  auto f = w.make("plane_point", {{"object", "o0"}, {"normal", jv(2.0 * n)}, {"offset", offset},
                                  {"point_object", "o1"}, {"point_offset", jv(in_o1)}, {"sigma", sigma}});
  REQUIRE(std::abs(f->residualNow()(0)) < 1e-9);

  // 3 cm above the plane -> r = 0.03 / sigma
  const Vec3 above = w.objects[1].pose().inverse() * (w.objects[0].pose() * (on_plane_in_o0 + 0.03 * n));
  auto g = w.make("plane_point", {{"object", "o0"}, {"normal", jv(n)}, {"offset", offset},
                                  {"point_object", "o1"}, {"point_offset", jv(above)}, {"sigma", sigma}});
  REQUIRE_THAT(g->residualNow()(0), WithinAbs(0.03 / sigma, 1e-9));

  const FactorLinearization lin = linearize(*g);
  const auto num = numericJacobians(*g, lin);
  for (size_t i = 0; i < lin.vertices.size(); ++i)
    REQUIRE((lin.jacobians[i] - num[i]).norm() < 1e-5 * std::max(1.0, num[i].norm()));
}

TEST_CASE("plane_point appears in capabilities and in the problem schema", "[plane_point]") {
  const auto caps = capabilities();
  const auto factors = caps.at("factors").get<std::vector<std::string>>();
  REQUIRE(std::count(factors.begin(), factors.end(), "plane_point") == 1);
  REQUIRE(problemSchema().at("$defs").contains("factor_plane_point"));
}
