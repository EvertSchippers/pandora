# Tests (Catch2). One executable; factor tests live next to each other, one file per concern.
set(PANDORA_CONTRACTS_DIR "${CMAKE_CURRENT_SOURCE_DIR}/../../contracts")

add_executable(pandora-tests
  test_vertices.cpp
  test_factors.cpp
  test_plane_point.cpp
  test_io.cpp
  test_stages.cpp
  test_solve.cpp
  test_contracts.cpp
)
target_link_libraries(pandora-tests PRIVATE pandora_core pandora_synth Catch2::Catch2WithMain)
target_compile_definitions(pandora-tests PRIVATE PANDORA_CONTRACTS_DIR="${PANDORA_CONTRACTS_DIR}")

add_test(NAME unit COMMAND pandora-tests "~[solve]" "~[golden]")
add_test(NAME solve COMMAND pandora-tests "[solve]")
add_test(NAME golden COMMAND pandora-tests "[golden]")

# CLI behaviour: exit codes, NDJSON on stdout, {"error":...} as the last stderr line.
add_test(NAME cli
  COMMAND ${CMAKE_COMMAND}
    -DENGINE=$<TARGET_FILE:pandora-engine> -DSYNTH=$<TARGET_FILE:pandora-synth>
    -DWORK=${CMAKE_CURRENT_BINARY_DIR}/cli -DCONTRACTS=${PANDORA_CONTRACTS_DIR}
    -P ${CMAKE_CURRENT_SOURCE_DIR}/cli_test.cmake)

# JSON Schema validation of the golden problems and of freshly emitted solutions.
# Needs python3 with the `jsonschema` package; reported as skipped otherwise.
set(PANDORA_PYTHON "python3" CACHE STRING "Python interpreter (with jsonschema) for schema validation tests")
add_test(NAME schema_validation
  COMMAND ${PANDORA_PYTHON} ${CMAKE_CURRENT_SOURCE_DIR}/validate_schemas.py
    --engine $<TARGET_FILE:pandora-engine> --contracts ${PANDORA_CONTRACTS_DIR}
    --work ${CMAKE_CURRENT_BINARY_DIR}/schema)
set_tests_properties(schema_validation PROPERTIES SKIP_RETURN_CODE 77)

# Small benchmark as a smoke test (the full-size run is `pandora-bench` without arguments).
add_test(NAME bench_smoke COMMAND pandora-bench --frames 120 --tracks 150 --dir ${CMAKE_CURRENT_BINARY_DIR}/bench)
