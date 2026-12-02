# CLI contract test (run by ctest): exit codes, NDJSON progress on stdout, diagnostics on
# stderr with a machine-readable {"error": "..."} last line on failure.
file(MAKE_DIRECTORY ${WORK})

# expect("message" <condition...>): the condition is evaluated by if() in the caller's scope
macro(expect msg)
  if(NOT (${ARGN}))
    message(FATAL_ERROR "cli test failed: ${msg}")
  endif()
endmacro()

# last non-empty line of a text
function(last_line text out)
  string(REGEX REPLACE "\n+$" "" text "${text}")
  string(REGEX REPLACE ".*\n" "" line "${text}")
  set(${out} "${line}" PARENT_SCOPE)
endfunction()

# --- capabilities
execute_process(COMMAND ${ENGINE} capabilities RESULT_VARIABLE rc OUTPUT_VARIABLE out ERROR_VARIABLE err)
expect("capabilities exit code ${rc}" rc EQUAL 0)
string(JSON fv GET "${out}" format_version)
expect("capabilities.format_version" fv EQUAL 1)
string(JSON nfactors LENGTH "${out}" factors)
expect("capabilities.factors has ${nfactors} entries" nfactors GREATER 11)

# --- solve on a generated problem
execute_process(COMMAND ${SYNTH} --out ${WORK}/scene --frames 12 --tracks 40 --positions 3 --threads 1 RESULT_VARIABLE rc)
expect("pandora-synth failed" rc EQUAL 0)
foreach(cmd init solve)
  file(REMOVE ${WORK}/scene/${cmd}.json)
  execute_process(COMMAND ${ENGINE} ${cmd} --problem ${WORK}/scene/problem.json --out ${WORK}/scene/${cmd}.json
    RESULT_VARIABLE rc OUTPUT_VARIABLE out ERROR_VARIABLE err)
  expect("${cmd} exit code ${rc}: ${err}" rc EQUAL 0)
  expect("${cmd} wrote no solution" EXISTS ${WORK}/scene/${cmd}.json)
  # every stdout line is a JSON object with stage / fraction / message
  string(REGEX REPLACE "\n+$" "" out "${out}")
  string(REPLACE "\n" ";" lines "${out}")
  set(n 0)
  foreach(line IN LISTS lines)
    string(JSON stage GET "${line}" stage)
    string(JSON fraction GET "${line}" fraction)
    string(JSON message GET "${line}" message)
    expect("unexpected stage '${stage}'" stage MATCHES "^(init|local|align|global|report)$")
    expect("fraction ${fraction} out of range" fraction GREATER_EQUAL 0 AND fraction LESS_EQUAL 1)
    math(EXPR n "${n} + 1")
  endforeach()
  expect("${cmd}: only ${n} progress lines" n GREATER 3)
  expect("${cmd}: last progress line is ${stage} ${fraction}" stage STREQUAL report AND fraction EQUAL 1)
  file(READ ${WORK}/scene/${cmd}.json sol)
  string(JSON status GET "${sol}" status)
  expect("${cmd} status ${status}" status STREQUAL converged)
  string(JSON nframes LENGTH "${sol}" frames)
  expect("${cmd}: ${nframes} frames" nframes EQUAL 12)
endforeach()

# --- failures: non-zero exit code, last stderr line is {"error": ...}, no solution written
function(expect_failure name expected_rc pattern)
  file(REMOVE ${WORK}/fail.json)
  execute_process(COMMAND ${ENGINE} ${ARGN} RESULT_VARIABLE rc OUTPUT_VARIABLE out ERROR_VARIABLE err)
  expect("${name}: exit code ${rc}, expected ${expected_rc}" rc EQUAL ${expected_rc})
  last_line("${err}" line)
  string(JSON msg ERROR_VARIABLE jerr GET "${line}" error)
  expect("${name}: last stderr line is not {\"error\":...}: ${line}" NOT jerr)
  if(NOT msg MATCHES "${pattern}")
    message(FATAL_ERROR "cli test failed: ${name}: error '${msg}' does not match '${pattern}'")
  endif()
  expect("${name}: a solution was written" NOT EXISTS ${WORK}/fail.json)
endfunction()

expect_failure(no_command 2 "usage")
expect_failure(bad_command 2 "unknown command" frobnicate)
expect_failure(missing_args 2 "missing --problem" solve --problem ${WORK}/scene/problem.json)
expect_failure(missing_file 2 "cannot open problem file" solve --problem ${WORK}/nope.json --out ${WORK}/fail.json)

file(WRITE ${WORK}/garbage.json "{\"format_version\": 1, \"trails\": [")
expect_failure(invalid_json 2 "not valid JSON" solve --problem ${WORK}/garbage.json --out ${WORK}/fail.json)

file(READ ${WORK}/scene/problem.json problem)
string(REPLACE "\"type\": \"camera_position\"" "\"type\": \"crystal_ball\"" unknown "${problem}")
file(WRITE ${WORK}/scene/unknown.json "${unknown}")
expect_failure(unknown_factor 2 "unknown factor type 'crystal_ball'; supported types:.*point_feature"
  solve --problem ${WORK}/scene/unknown.json --out ${WORK}/fail.json)

string(REPLACE "tracks.bin" "missing.bin" notracks "${problem}")
file(WRITE ${WORK}/scene/notracks.json "${notracks}")
expect_failure(missing_tracks 2 "cannot open tracks file" init --problem ${WORK}/scene/notracks.json --out ${WORK}/fail.json)

message(STATUS "cli test passed")
