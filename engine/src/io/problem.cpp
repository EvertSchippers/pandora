#include "io/problem.h"

#include <cmath>
#include <filesystem>
#include <fstream>
#include <set>

#include "core/errors.h"
#include "core/factor.h"
#include "core/vertices.h"

namespace pandora {

using nlohmann::json;

namespace {

[[noreturn]] void bad(const std::string& what, const std::string& msg) {
  throw ProblemError(what + ": " + msg);
}

const json& member(const json& j, const char* key, std::string what) {
  if (!j.is_object()) bad(what, "must be an object");
  auto it = j.find(key);
  if (it == j.end()) bad(what, std::string("missing '") + key + "'");
  return *it;
}

double number(const json& v, const std::string& what) {
  if (!v.is_number()) bad(what, "must be a number");
  const double d = v.get<double>();
  if (!std::isfinite(d)) bad(what, "must be finite");
  return d;
}

std::string str(const json& v, const std::string& what) {
  if (!v.is_string()) bad(what, "must be a string");
  return v.get<std::string>();
}

bool boolean(const json& v, const std::string& what) {
  if (!v.is_boolean()) bad(what, "must be a boolean");
  return v.get<bool>();
}

uint32_t index32(const json& v, const std::string& what) {
  if (!v.is_number_integer() || v.get<int64_t>() < 0 || v.get<int64_t>() > 0xFFFFFFFFll)
    bad(what, "must be an integer in [0, 2^32)");
  return uint32_t(v.get<int64_t>());
}

Vec3 vec3From(const json& v, const std::string& what) {
  if (!v.is_array() || v.size() != 3) bad(what, "must be an array of 3 numbers");
  return Vec3(number(v[0], what), number(v[1], what), number(v[2], what));
}

Mat3 rotationFrom(const json& v, const std::string& what) {
  if (!v.is_array() || v.size() != 4) bad(what, "must be a quaternion [w,x,y,z]");
  Quat q(number(v[0], what), number(v[1], what), number(v[2], what), number(v[3], what));
  if (!(q.norm() > 1e-6) || !std::isfinite(q.norm())) bad(what, "quaternion must be non-zero and of finite norm");
  return q.normalized().toRotationMatrix();
}

const json& arrayOrEmpty(const json& j, const char* key) {
  static const json empty = json::array();
  auto it = j.find(key);
  if (it == j.end() || it->is_null()) return empty;
  if (!it->is_array()) bad(key, "must be an array");
  return *it;
}

}  // namespace

json Options::defaults() {
  Options o;
  return {{"max_iterations", o.max_iterations},
          {"threads", o.threads},
          {"track_sigma_rad", o.track_sigma_rad},
          {"huber_delta", o.huber_delta},
          {"compute_covariance", o.compute_covariance},
          {"keyframe_stride", o.keyframe_stride},
          {"warm_start", o.warm_start}};
}

json poseToJson(const Pose& p) {
  Quat q(p.R);
  q.normalize();
  if (q.w() < 0) q.coeffs() *= -1.0;
  return {{"t", {p.t.x(), p.t.y(), p.t.z()}}, {"q", {q.w(), q.x(), q.y(), q.z()}}};
}

json sim3ToJson(const Sim3& s) {
  json j = poseToJson(Pose{s.R, s.t});
  j["s"] = s.s;
  return j;
}

Pose poseFromJson(const json& j, const std::string& what) {
  Pose p;
  p.t = vec3From(member(j, "t", what), what + ".t");
  p.R = rotationFrom(member(j, "q", what), what + ".q");
  return p;
}

Sim3 sim3FromJson(const json& j, const std::string& what) {
  const Pose p = poseFromJson(j, what);
  Sim3 s;
  s.R = p.R;
  s.t = p.t;
  s.s = j.contains("s") ? number(j.at("s"), what + ".s") : 1.0;
  if (!(s.s > 0)) bad(what + ".s", "must be > 0");
  return s;
}

Problem parseProblem(const json& j, const std::string& base_dir) {
  if (!j.is_object()) throw ProblemError("problem: must be a JSON object");
  const json& fv = member(j, "format_version", "problem");
  if (!fv.is_number_integer() || fv.get<int64_t>() != kFormatVersion)
    throw ProblemError("problem: unsupported format_version (this engine reads version " +
                       std::to_string(kFormatVersion) + ")");

  Problem p;
  if (auto it = j.find("options"); it != j.end() && !it->is_null()) {
    const json& o = *it;
    if (!o.is_object()) bad("options", "must be an object");
    Options& op = p.options;
    auto intOpt = [&](const char* k, int& dst, int lo, int hi) {
      if (!o.contains(k)) return;
      const json& v = o.at(k);
      if (!v.is_number_integer() || v.get<int64_t>() < lo || v.get<int64_t>() > hi)
        bad(std::string("options.") + k, "must be an integer in [" + std::to_string(lo) + ", " +
                                             std::to_string(hi) + "]");
      dst = int(v.get<int64_t>());
    };
    intOpt("max_iterations", op.max_iterations, 0, 100000);
    intOpt("threads", op.threads, 0, 1024);
    intOpt("keyframe_stride", op.keyframe_stride, 0, 1000000);
    if (o.contains("track_sigma_rad")) {
      op.track_sigma_rad = number(o.at("track_sigma_rad"), "options.track_sigma_rad");
      if (!(op.track_sigma_rad > 0)) bad("options.track_sigma_rad", "must be > 0");
    }
    if (o.contains("huber_delta")) op.huber_delta = number(o.at("huber_delta"), "options.huber_delta");
    if (o.contains("compute_covariance"))
      op.compute_covariance = boolean(o.at("compute_covariance"), "options.compute_covariance");
    if (o.contains("warm_start")) op.warm_start = boolean(o.at("warm_start"), "options.warm_start");
  }

  if (auto it = j.find("tracks"); it != j.end() && !it->is_null()) {
    const std::string file = str(member(*it, "file", "tracks"), "tracks.file");
    std::filesystem::path path(file);
    if (path.is_relative()) path = std::filesystem::path(base_dir) / path;
    p.tracks_path = path.string();
  }

  std::set<std::string> frame_ids, trail_ids, object_ids, feature_ids;
  std::set<uint32_t> frame_indices;
  const json& trails = member(j, "trails", "problem");
  if (!trails.is_array()) bad("trails", "must be an array");
  for (const json& tj : trails) {
    TrailIn t;
    t.id = str(member(tj, "id", "trail"), "trail.id");
    const std::string what = "trail '" + t.id + "'";
    if (!trail_ids.insert(t.id).second) bad(what, "duplicate trail id");
    if (tj.contains("S_world_trail") && !tj.at("S_world_trail").is_null())
      t.S_world_trail = sim3FromJson(tj.at("S_world_trail"), what + " S_world_trail");
    const json& frames = member(tj, "frames", what);
    if (!frames.is_array() || frames.empty()) bad(what, "'frames' must be a non-empty array");
    std::set<uint32_t> own;
    for (const json& fj : frames) {
      FrameIn f;
      f.id = str(member(fj, "id", what + " frame"), what + " frame.id");
      f.index = index32(member(fj, "index", what + " frame '" + f.id + "'"), "frame '" + f.id + "' index");
      if (!frame_ids.insert(f.id).second) bad("frame '" + f.id + "'", "duplicate frame id");
      if (!frame_indices.insert(f.index).second)
        bad("frame '" + f.id + "'", "duplicate frame index " + std::to_string(f.index));
      own.insert(f.index);
      if (fj.contains("T_trail_frame") && !fj.at("T_trail_frame").is_null())
        f.T_trail_frame = poseFromJson(fj.at("T_trail_frame"), "frame '" + f.id + "' T_trail_frame");
      t.frames.push_back(std::move(f));
    }
    for (const json& rj : arrayOrEmpty(tj, "relative_poses")) {
      RelativePoseIn r;
      const std::string rw = what + " relative_pose";
      r.from = index32(member(rj, "from", rw), rw + ".from");
      r.to = index32(member(rj, "to", rw), rw + ".to");
      if (r.from == r.to || !own.count(r.from) || !own.count(r.to))
        bad(rw, "'from' and 'to' must be two different frame indices of this trail (got " +
                    std::to_string(r.from) + " -> " + std::to_string(r.to) + ")");
      r.R = rotationFrom(member(rj, "q", rw), rw + ".q");
      r.t_dir = vec3From(member(rj, "t_dir", rw), rw + ".t_dir");
      const double n = r.t_dir.norm();
      if (!std::isfinite(n)) bad(rw + ".t_dir", "must have a finite norm");
      r.t_dir = n > 1e-6 ? Vec3(r.t_dir / n) : Vec3(Vec3::Zero());
      t.relative_poses.push_back(r);
    }
    p.trails.push_back(std::move(t));
  }

  for (const json& oj : arrayOrEmpty(j, "objects")) {
    ObjectIn o;
    o.id = str(member(oj, "id", "object"), "object.id");
    const std::string what = "object '" + o.id + "'";
    if (!object_ids.insert(o.id).second) bad(what, "duplicate object id");
    if (oj.contains("T_world_object") && !oj.at("T_world_object").is_null())
      o.T_world_object = poseFromJson(oj.at("T_world_object"), what + " T_world_object");
    if (oj.contains("fixed")) o.fixed = boolean(oj.at("fixed"), what + " fixed");
    if (o.fixed && !o.T_world_object) bad(what, "a fixed object needs T_world_object");
    p.objects.push_back(std::move(o));
  }

  for (const json& fj : arrayOrEmpty(j, "features")) {
    FeatureIn f;
    f.id = str(member(fj, "id", "feature"), "feature.id");
    const std::string what = "feature '" + f.id + "'";
    if (!feature_ids.insert(f.id).second) bad(what, "duplicate feature id");
    f.object = str(member(fj, "object", what), what + " object");
    if (!object_ids.count(f.object)) bad(what, "unknown object '" + f.object + "'");
    f.type = str(member(fj, "type", what), what + " type");
    if (!VertexRegistry::instance().findGeometry(f.type)) {
      std::string msg = "unknown feature type '" + f.type + "'; supported types:";
      for (const auto& t : VertexRegistry::instance().geometryTypes()) msg += " " + t;
      bad(what, msg);
    }
    if (fj.contains("free")) f.free = boolean(fj.at("free"), what + " free");
    if (fj.contains("geometry")) f.geometry = fj.at("geometry");
    if (f.geometry.is_null() && !f.free) bad(what, "geometry is required unless the feature is free");
    p.features.push_back(std::move(f));
  }

  std::set<std::string> factor_ids;
  for (const json& fj : arrayOrEmpty(j, "factors")) {
    const std::string id = str(member(fj, "id", "factor"), "factor.id");
    if (!factor_ids.insert(id).second) bad("factor '" + id + "'", "duplicate factor id");
    const std::string type = str(member(fj, "type", "factor '" + id + "'"), "factor '" + id + "' type");
    try {
      FactorRegistry::instance().get(type);  // unknown types fail here, listing what exists
    } catch (const ProblemError& e) {
      bad("factor '" + id + "'", e.what());
    }
    p.factors.push_back(fj);
  }
  return p;
}

Problem loadProblem(const std::string& path) {
  std::ifstream f(path);
  if (!f) throw ProblemError("cannot open problem file '" + path + "'");
  json j;
  try {
    j = json::parse(f);
  } catch (const json::exception& e) {
    throw ProblemError("problem file '" + path + "' is not valid JSON: " + e.what());
  }
  std::string base = std::filesystem::path(path).parent_path().string();
  if (base.empty()) base = ".";
  try {
    return parseProblem(j, base);
  } catch (const json::exception& e) {
    throw ProblemError(std::string("malformed problem: ") + e.what());
  }
}

// ---- schemas --------------------------------------------------------------------------------
namespace {

json numArray(int n) {
  return {{"type", "array"}, {"items", {{"type", "number"}}}, {"minItems", n}, {"maxItems", n}};
}

json commonDefs() {
  json defs;
  defs["vec3"] = numArray(3);
  defs["quat"] = numArray(4);
  defs["quat"]["description"] = "unit quaternion [w,x,y,z]";
  defs["pose"] = {{"type", "object"},
                  {"description", "rigid T_a_b (maps b to a)"},
                  {"properties", {{"t", {{"$ref", "#/$defs/vec3"}}}, {"q", {{"$ref", "#/$defs/quat"}}}}},
                  {"required", {"t", "q"}},
                  {"additionalProperties", false}};
  defs["sim3"] = {{"type", "object"},
                  {"description", "similarity: p_a = s R p_b + t"},
                  {"properties",
                   {{"t", {{"$ref", "#/$defs/vec3"}}},
                    {"q", {{"$ref", "#/$defs/quat"}}},
                    {"s", {{"type", "number"}, {"exclusiveMinimum", 0}}}}},
                  {"required", {"t", "q", "s"}},
                  {"additionalProperties", false}};
  for (const auto& [type, info] : VertexRegistry::instance().geometry())
    defs["geometry_" + type] = info.schema;
  return defs;
}

json fieldSchema(const FieldSpec& f) {
  json s;
  if (f.kind == "frame" || f.kind == "feature" || f.kind == "object") {
    s = {{"type", "string"}};
  } else if (f.kind == "vec3" || f.kind == "bearing") {
    s = {{"$ref", "#/$defs/vec3"}};
  } else if (f.kind == "positive") {
    s = {{"type", "number"}, {"exclusiveMinimum", 0}};
  } else {
    s = {{"type", "number"}};
  }
  s["description"] = f.description;
  return s;
}

json featureVariants(bool solution) {
  json variants = json::array();
  for (const auto& [type, info] : VertexRegistry::instance().geometry()) {
    json props = {{"id", {{"type", "string"}}},
                  {"object", {{"type", "string"}}},
                  {"type", {{"const", type}}},
                  {"geometry", {{"$ref", "#/$defs/geometry_" + type}}}};
    json v = {{"type", "object"}, {"properties", props}};
    if (solution) {
      v["required"] = {"id", "object", "type", "geometry"};
    } else {
      v["properties"]["free"] = {{"type", "boolean"}, {"default", false}};
      v["required"] = {"id", "object", "type"};
    }
    variants.push_back(v);
  }
  return variants;
}

}  // namespace

json problemSchema() {
  json defs = commonDefs();
  json factor_refs = json::array();
  for (const auto& [type, e] : FactorRegistry::instance().entries()) {
    if (!e.create) continue;
    json props = {{"id", {{"type", "string"}, {"description", "echoed in the solution"}}},
                  {"type", {{"const", type}}}};
    json required = {"id", "type"};
    for (const auto& f : e.info.fields) {
      props[f.name] = fieldSchema(f);
      required.push_back(f.name);
    }
    defs["factor_" + type] = {{"type", "object"},
                              {"description", e.info.description},
                              {"properties", props},
                              {"required", required}};
    factor_refs.push_back({{"$ref", "#/$defs/factor_" + type}});
  }
  defs["factor"] = {{"oneOf", factor_refs}};
  defs["feature"] = {{"oneOf", featureVariants(false)}};

  json options = {
      {"type", "object"},
      {"properties",
       {{"max_iterations", {{"type", "integer"}, {"minimum", 0}, {"default", 50}}},
        {"threads", {{"type", "integer"}, {"minimum", 0}, {"default", 0}, {"description", "0 = all hardware threads"}}},
        {"track_sigma_rad", {{"type", "number"}, {"exclusiveMinimum", 0}, {"default", 0.003}}},
        {"huber_delta", {{"type", "number"}, {"default", 2.0}, {"description", "<= 0 disables robust kernels"}}},
        {"compute_covariance", {{"type", "boolean"}, {"default", false}}},
        {"keyframe_stride", {{"type", "integer"}, {"minimum", 0}, {"default", 0}}},
        {"warm_start",
         {{"type", "boolean"},
          {"default", true},
          {"description", "use supplied S_world_trail / T_world_object as the starting point"}}}}}};

  json frame = {{"type", "object"},
                {"properties",
                 {{"id", {{"type", "string"}}},
                  {"index", {{"type", "integer"}, {"minimum", 0}, {"maximum", 4294967295u}}},
                  {"T_trail_frame", {{"$ref", "#/$defs/pose"}}}}},
                {"required", {"id", "index"}}};
  json rel = {{"type", "object"},
              {"description", "p_to = R(q) p_from + lambda t_dir, lambda >= 0 unknown; from/to are frame index values"},
              {"properties",
               {{"from", {{"type", "integer"}, {"minimum", 0}}},
                {"to", {{"type", "integer"}, {"minimum", 0}}},
                {"q", {{"$ref", "#/$defs/quat"}}},
                {"t_dir", {{"$ref", "#/$defs/vec3"}}}}},
              {"required", {"from", "to", "q", "t_dir"}}};
  json trail = {{"type", "object"},
                {"properties",
                 {{"id", {{"type", "string"}}},
                  {"S_world_trail", {{"$ref", "#/$defs/sim3"}}},
                  {"frames", {{"type", "array"}, {"items", frame}, {"minItems", 1}}},
                  {"relative_poses", {{"type", "array"}, {"items", rel}}}}},
                {"required", {"id", "frames"}}};
  json object = {{"type", "object"},
                 {"properties",
                  {{"id", {{"type", "string"}}},
                   {"T_world_object", {{"$ref", "#/$defs/pose"}}},
                   {"fixed", {{"type", "boolean"}, {"default", false}}}}},
                 {"required", {"id"}}};

  return {{"$schema", "https://json-schema.org/draft/2020-12/schema"},
          {"$id", "https://pandora-toolbox.dev/contracts/problem.schema.json"},
          {"title", "pandora-engine problem.json"},
          {"description", "Generated by `pandora-engine schema problem` from the factor and vertex registries; see contracts/README.md §3."},
          {"type", "object"},
          {"properties",
           {{"format_version", {{"const", kFormatVersion}}},
            {"options", options},
            {"tracks",
             {{"oneOf",
               {json{{"type", "null"}},
                json{{"type", "object"},
                     {"properties", {{"file", {{"type", "string"}, {"description", "path relative to problem.json"}}}}},
                     {"required", {"file"}}}}}}},
            {"cameras", {{"description", "reserved for pixel-space factors with estimated intrinsics; ignored by format version 1"}}},
            {"trails", {{"type", "array"}, {"items", trail}}},
            {"objects", {{"type", "array"}, {"items", object}}},
            {"features", {{"type", "array"}, {"items", {{"$ref", "#/$defs/feature"}}}}},
            {"factors", {{"type", "array"}, {"items", {{"$ref", "#/$defs/factor"}}}}}}},
          {"required", {"format_version", "trails"}},
          {"$defs", defs}};
}

json solutionSchema() {
  json defs = commonDefs();
  defs["feature"] = {{"oneOf", featureVariants(true)}};
  json frame = {{"type", "object"},
                {"properties",
                 {{"id", {{"type", "string"}}},
                  {"index", {{"type", "integer"}, {"minimum", 0}}},
                  {"trail", {{"type", "string"}}},
                  {"T_trail_frame", {{"$ref", "#/$defs/pose"}}},
                  {"T_world_frame", {{"$ref", "#/$defs/pose"}}},
                  {"covariance",
                   {{"type", "array"},
                    {"items", {{"type", "number"}}},
                    {"minItems", 36},
                    {"maxItems", 36},
                    {"description", "row-major 6x6 covariance of T_trail_frame in the tangent [rotation(3) rad, translation(3) trail units], perturbation R <- Exp(w) R, t <- t + v"}}}}},
                {"required", {"id", "index", "trail", "T_trail_frame", "T_world_frame"}},
                {"additionalProperties", false}};
  json factor = {{"type", "object"},
                 {"properties",
                  {{"id", {{"type", "string"}}},
                   {"type", {{"type", "string"}}},
                   {"chi2", {{"type", "number"}, {"minimum", 0}}},
                   {"residual", {{"type", "array"}, {"items", {{"type", "number"}}}, {"description", "whitened residual (divided by sigma)"}}}}},
                 {"required", {"id", "type", "chi2", "residual"}},
                 {"additionalProperties", false}};
  json summary = {{"type", "object"},
                  {"properties",
                   {{"iterations", {{"type", "integer"}, {"minimum", 0}}},
                    {"initial_chi2", {{"type", "number"}}},
                    {"final_chi2", {{"type", "number"}}},
                    {"time_s", {{"type", "number"}, {"minimum", 0}}},
                    {"message", {{"type", "string"}}}}},
                  {"required", {"iterations", "initial_chi2", "final_chi2", "time_s", "message"}}};
  return {{"$schema", "https://json-schema.org/draft/2020-12/schema"},
          {"$id", "https://pandora-toolbox.dev/contracts/solution.schema.json"},
          {"title", "pandora-engine solution.json"},
          {"description", "Generated by `pandora-engine schema solution`; see contracts/README.md §3."},
          {"type", "object"},
          {"properties",
           {{"format_version", {{"const", kFormatVersion}}},
            {"status", {{"enum", {"converged", "max_iterations", "failed"}}}},
            {"summary", summary},
            {"gauge_notes", {{"type", "array"}, {"items", {{"type", "string"}}}}},
            {"trails",
             {{"type", "array"},
              {"items",
               {{"type", "object"},
                {"properties", {{"id", {{"type", "string"}}}, {"S_world_trail", {{"$ref", "#/$defs/sim3"}}}}},
                {"required", {"id", "S_world_trail"}},
                {"additionalProperties", false}}}}},
            {"frames", {{"type", "array"}, {"items", frame}}},
            {"objects",
             {{"type", "array"},
              {"items",
               {{"type", "object"},
                {"properties", {{"id", {{"type", "string"}}}, {"T_world_object", {{"$ref", "#/$defs/pose"}}}}},
                {"required", {"id", "T_world_object"}},
                {"additionalProperties", false}}}}},
            {"features", {{"type", "array"}, {"items", {{"$ref", "#/$defs/feature"}}}}},
            {"factors", {{"type", "array"}, {"items", factor}}}}},
          {"required", {"format_version", "status", "summary", "gauge_notes", "trails", "frames", "objects", "features", "factors"}},
          {"$defs", defs}};
}

}  // namespace pandora
