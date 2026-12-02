// pandora-engine CLI (contract §3).
//
//   pandora-engine capabilities
//   pandora-engine init  --problem problem.json --out solution.json
//   pandora-engine solve --problem problem.json --out solution.json
//   pandora-engine schema problem|solution          (prints the generated JSON Schema)
//
// stdout: NDJSON progress. stderr: diagnostics; on failure the last line is {"error":"..."}.
// Exit codes: 0 success, 1 solve failure, 2 usage error or invalid problem.
#include <cstdio>
#include <fstream>
#include <iostream>
#include <mutex>
#include <string>

#include "core/errors.h"
#include "solve/pipeline.h"

using nlohmann::json;

namespace {

int fail(int code, const std::string& message) {
  std::cout.flush();
  std::cerr << json{{"error", message}}.dump(-1, ' ', false, json::error_handler_t::replace) << std::endl;
  return code;
}

const char* kUsage =
    "usage: pandora-engine capabilities | init --problem FILE --out FILE | "
    "solve --problem FILE --out FILE | schema problem|solution";

int run(int argc, char** argv) {
  if (argc < 2) return fail(2, kUsage);
  const std::string cmd = argv[1];
  if (cmd == "capabilities") {
    std::cout << pandora::capabilities().dump(1) << std::endl;
    return 0;
  }
  if (cmd == "schema") {
    const std::string which = argc > 2 ? argv[2] : "";
    if (which == "problem")
      std::cout << pandora::problemSchema().dump(2) << std::endl;
    else if (which == "solution")
      std::cout << pandora::solutionSchema().dump(2) << std::endl;
    else
      return fail(2, kUsage);
    return 0;
  }
  if (cmd != "init" && cmd != "solve") return fail(2, "unknown command '" + cmd + "'; " + kUsage);

  std::string problem_path, out_path;
  for (int i = 2; i < argc; ++i) {
    const std::string a = argv[i];
    if (a == "--problem" && i + 1 < argc)
      problem_path = argv[++i];
    else if (a == "--out" && i + 1 < argc)
      out_path = argv[++i];
    else
      return fail(2, "unexpected argument '" + a + "'; " + kUsage);
  }
  if (problem_path.empty() || out_path.empty()) return fail(2, std::string("missing --problem or --out; ") + kUsage);

  std::mutex io;
  pandora::RunHooks hooks;
  hooks.progress = [&](const std::string& stage, double fraction, const std::string& message) {
    std::lock_guard<std::mutex> lock(io);
    std::cout << json{{"stage", stage}, {"fraction", fraction}, {"message", message}}.dump(
                     -1, ' ', false, json::error_handler_t::replace)
              << std::endl;
  };
  hooks.diagnostic = [&](const std::string& s) {
    std::lock_guard<std::mutex> lock(io);
    std::cerr << s << std::endl;
  };

  const pandora::Problem problem = pandora::loadProblem(problem_path);
  const json solution = cmd == "init" ? pandora::runInit(problem, hooks) : pandora::runSolve(problem, hooks);

  const std::string tmp = out_path + ".tmp";
  {
    std::ofstream f(tmp, std::ios::trunc);
    if (!f) return fail(1, "cannot write '" + out_path + "'");
    f << solution.dump(-1, ' ', false, json::error_handler_t::replace) << "\n";
    f.flush();
    if (!f) return fail(1, "cannot write '" + out_path + "'");
  }
  if (std::rename(tmp.c_str(), out_path.c_str()) != 0) return fail(1, "cannot write '" + out_path + "'");
  if (solution.at("status") == "failed")
    return fail(1, solution.at("summary").at("message").get<std::string>());
  return 0;
}

}  // namespace

int main(int argc, char** argv) {
  try {
    return run(argc, argv);
  } catch (const pandora::ProblemError& e) {
    return fail(2, e.what());
  } catch (const std::bad_alloc&) {
    return fail(1, "out of memory");
  } catch (const std::exception& e) {
    return fail(1, e.what());
  } catch (...) {
    return fail(1, "unknown error");
  }
}
