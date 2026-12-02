#include "core/factor.h"

#include <cmath>

namespace pandora {

using nlohmann::json;

static const json& need(const json& j, const char* name) {
  if (!j.is_object() || !j.contains(name))
    throw ProblemError(std::string("missing field '") + name + "'");
  return j.at(name);
}

std::string fieldString(const json& j, const char* name) {
  const json& v = need(j, name);
  if (!v.is_string()) throw ProblemError(std::string("field '") + name + "' must be a string");
  return v.get<std::string>();
}

double fieldNumber(const json& j, const char* name) {
  const json& v = need(j, name);
  if (!v.is_number()) throw ProblemError(std::string("field '") + name + "' must be a number");
  const double d = v.get<double>();
  if (!std::isfinite(d)) throw ProblemError(std::string("field '") + name + "' must be finite");
  return d;
}

double fieldPositive(const json& j, const char* name) {
  const double d = fieldNumber(j, name);
  if (!(d > 0)) throw ProblemError(std::string("field '") + name + "' must be > 0");
  return d;
}

Vec3 fieldVec3(const json& j, const char* name) {
  const json& v = need(j, name);
  if (!v.is_array() || v.size() != 3)
    throw ProblemError(std::string("field '") + name + "' must be an array of 3 numbers");
  Vec3 out;
  for (int i = 0; i < 3; ++i) {
    if (!v[i].is_number())
      throw ProblemError(std::string("field '") + name + "' must be an array of 3 numbers");
    out(i) = v[i].get<double>();
    if (!std::isfinite(out(i)))
      throw ProblemError(std::string("field '") + name + "' must be finite");
  }
  return out;
}

Vec3 fieldBearing(const json& j, const char* name) {
  Vec3 b = fieldVec3(j, name);
  const double n = b.norm();
  if (!(n > 1e-9) || !std::isfinite(n))
    throw ProblemError(std::string("field '") + name + "' must be a non-zero vector of finite length");
  return b / n;
}

Eigen::VectorXd Factor::residualNow() const {
  std::vector<std::vector<double>> store(slots_.size());
  std::vector<const double*> x(slots_.size());
  for (size_t i = 0; i < slots_.size(); ++i) {
    store[i].resize(slots_[i]->ambientDim());
    slots_[i]->getAmbient(store[i].data());
    x[i] = store[i].data();
  }
  Eigen::VectorXd r(residualDim());
  evaluate(x.data(), r.data(), nullptr);
  return r;
}

FactorRegistry& FactorRegistry::instance() {
  static FactorRegistry r;
  return r;
}

void FactorRegistry::add(const std::string& type, FactorInfo info, Creator create) {
  entries_[type] = Entry{std::move(info), std::move(create)};
}

const FactorRegistry::Entry* FactorRegistry::find(const std::string& type) const {
  auto it = entries_.find(type);
  return it == entries_.end() ? nullptr : &it->second;
}

const FactorRegistry::Entry& FactorRegistry::get(const std::string& type) const {
  const Entry* e = find(type);
  if (e && e->create) return *e;
  std::string msg = e ? "factor type '" + type + "' is implicit and cannot be listed in 'factors'"
                      : "unknown factor type '" + type + "'";
  msg += "; supported types:";
  for (const auto& t : types(false)) msg += " " + t;
  throw ProblemError(msg);
}

std::vector<std::string> FactorRegistry::types(bool include_implicit) const {
  std::vector<std::string> out;
  for (const auto& [k, v] : entries_)
    if (include_implicit || v.create) out.push_back(k);
  return out;
}

}  // namespace pandora
