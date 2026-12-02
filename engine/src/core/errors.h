#pragma once
#include <stdexcept>
#include <string>

namespace pandora {

// The problem (JSON or tracks file) is malformed or inconsistent. Exit code 2.
struct ProblemError : std::runtime_error {
  using std::runtime_error::runtime_error;
};

// The engine failed while solving a well-formed problem. Exit code 1.
struct SolveError : std::runtime_error {
  using std::runtime_error::runtime_error;
};

}  // namespace pandora
