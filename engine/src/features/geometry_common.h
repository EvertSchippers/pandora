#pragma once
#include "core/errors.h"
#include "core/factor.h"
#include "core/vertices.h"

namespace pandora {

inline nlohmann::json vec3Schema() {
  return {{"type", "array"}, {"items", {{"type", "number"}}}, {"minItems", 3}, {"maxItems", 3}};
}
inline nlohmann::json vecJson(const Vec3& v) { return nlohmann::json::array({v.x(), v.y(), v.z()}); }

inline Vec3 unitField(const nlohmann::json& j, const char* name) {
  Vec3 d = fieldVec3(j, name);
  if (!(d.norm() > 1e-9) || !std::isfinite(d.norm()))
    throw ProblemError(std::string("geometry field '") + name + "' must be a non-zero vector");
  return d.normalized();
}

}  // namespace pandora
