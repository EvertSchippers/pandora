#!/usr/bin/env bash
# What the CI job `engine` runs (see docs/issues/3-engine.md): Release build + tests,
# sanitizer build + tests, benchmark with budgets.
#
#   engine/tools/ci.sh [jobs]            (default: 3 parallel compile jobs)
#
# Environment:
#   PANDORA_PYTHON         python with `jsonschema` for the schema_validation test (default python3;
#                          the test is reported as skipped when the package is missing)
#   PANDORA_BENCH_ARGS     arguments of the budgeted benchmark run
#                          (default: the full-size run, see below)
#   PANDORA_SKIP_ASAN=1    skip the sanitizer build
#   PANDORA_SKIP_BENCH=1   skip the benchmark
#
# The release binary to publish is engine/build/pandora-engine (statically linked).
set -euo pipefail
cd "$(dirname "$0")/.."
jobs="${1:-3}"
python="${PANDORA_PYTHON:-python3}"

cmake --preset release -DPANDORA_PYTHON="$python"
cmake --build --preset release -j"$jobs"
ctest --preset release

if [ "${PANDORA_SKIP_ASAN:-0}" != 1 ]; then
  cmake --preset asan -DPANDORA_PYTHON="$python"
  cmake --build --preset asan -j"$jobs"
  ctest --preset asan
fi

if [ "${PANDORA_SKIP_BENCH:-0}" != 1 ]; then
  # 3000 frames x 500 live tracks, 2 threads, keyframe stride 4. Measured numbers are recorded
  # in the header of bench/bench_main.cpp; pandora-bench exits 3 when a budget is exceeded.
  # shellcheck disable=SC2086
  build/pandora-bench ${PANDORA_BENCH_ARGS:---frames 3000 --tracks 500 --threads 2 --keyframe-stride 4 --budget-cold 60 --budget-warm 5}
fi
