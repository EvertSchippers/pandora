// problem -> solution. Pure functions: no global state, no I/O besides the tracks file named by
// the problem and the progress callback.
#pragma once
#include <functional>
#include <nlohmann/json.hpp>
#include <string>

#include "io/problem.h"

namespace pandora {

constexpr const char* kEngineVersion = "0.1.0";

// stage: init | local | align | global | report; fraction: overall progress in [0,1].
using ProgressSink = std::function<void(const std::string& stage, double fraction, const std::string& message)>;
using DiagnosticSink = std::function<void(const std::string&)>;

struct RunHooks {
  ProgressSink progress;
  DiagnosticSink diagnostic;
};

nlohmann::json runInit(const Problem& problem, const RunHooks& hooks = {});
nlohmann::json runSolve(const Problem& problem, const RunHooks& hooks = {});
nlohmann::json capabilities();

}  // namespace pandora
