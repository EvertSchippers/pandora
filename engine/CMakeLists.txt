# pandora-engine: native estimation engine (C++20, g2o, Eigen, nlohmann/json).
#
#   cmake --preset release && cmake --build --preset release -j3 && ctest --preset release
#
# Presets: release (LTO, tests, benchmark), asan (ASan + UBSan). See CMakePresets.json.
cmake_minimum_required(VERSION 3.24)
project(pandora_engine VERSION 0.1.0 LANGUAGES C CXX)

option(PANDORA_BUILD_TESTS "Build tests, the synthetic scene generator CLI and the benchmark" ON)
option(PANDORA_LTO "Link-time optimisation for the engine targets" ON)
option(PANDORA_STATIC "Link fully statically: one self-contained binary for a slim runtime image" ON)
option(PANDORA_SANITIZE "Build everything with ASan + UBSan" OFF)

if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
  set(CMAKE_BUILD_TYPE Release CACHE STRING "" FORCE)
endif()
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)

if(PANDORA_SANITIZE)
  add_compile_options(-fsanitize=address,undefined -fno-omit-frame-pointer -fno-sanitize-recover=undefined)
  add_link_options(-fsanitize=address,undefined)
endif()

include(cmake/deps.cmake)
find_package(OpenMP REQUIRED)

# ---- the factor build list ---------------------------------------------------------------------
# Adding a factor = one new .cpp here (plus its test). Nothing else is edited.
set(PANDORA_FACTOR_SOURCES
  src/factors/track_bearing.cpp
  src/factors/point_feature.cpp
  src/factors/edge_line.cpp
  src/factors/cylinder_silhouette.cpp
  src/factors/camera_position.cpp
  src/factors/camera_tilt.cpp
  src/factors/camera_yaw.cpp
  src/factors/scale_distance.cpp
  src/factors/level_prior.cpp
  src/factors/yaw_walk_prior.cpp
  src/factors/motion_smoothness_prior.cpp
  src/factors/plane_point.cpp
)
set(PANDORA_FEATURE_SOURCES
  src/features/point_geometry.cpp
  src/features/line_geometry.cpp
  src/features/cylinder_geometry.cpp
)

# Factors and feature geometries register themselves from static initialisers, so they are
# linked as objects (a static archive would drop the unreferenced translation units).
add_library(pandora_core OBJECT
  src/core/geometry.cpp
  src/core/vertices.cpp
  src/core/factor.cpp
  src/core/factor_edge.cpp
  src/io/tracks.cpp
  src/io/problem.cpp
  src/solve/model.cpp
  src/solve/init.cpp
  src/solve/optimize.cpp
  src/solve/align.cpp
  src/solve/gauge.cpp
  src/solve/pipeline.cpp
  ${PANDORA_FACTOR_SOURCES}
  ${PANDORA_FEATURE_SOURCES}
)
# Version stamp reported by `pandora-engine capabilities` ("git_sha"). Only one translation unit
# sees it, so changing the stamp recompiles one file and relinks.
set(PANDORA_GIT_SHA "unknown" CACHE STRING "Git commit the engine is built from")
set_source_files_properties(src/solve/pipeline.cpp PROPERTIES
  COMPILE_DEFINITIONS "PANDORA_GIT_SHA=\"${PANDORA_GIT_SHA}\"")
target_include_directories(pandora_core PUBLIC src)
target_link_libraries(pandora_core PUBLIC core Eigen3::Eigen nlohmann_json::nlohmann_json)
# OpenMP through the compiler driver flag (not the imported target, which names libgomp.so by
# path and would defeat -static).
target_compile_options(pandora_core PUBLIC ${OpenMP_CXX_FLAGS})
target_link_options(pandora_core PUBLIC ${OpenMP_CXX_FLAGS})
target_compile_options(pandora_core PRIVATE -Wall -Wextra -Wno-unused-parameter
  $<$<CXX_COMPILER_ID:GNU>:-Wno-dangling-reference>)

function(pandora_executable name)
  add_executable(${name} ${ARGN})
  target_link_libraries(${name} PRIVATE pandora_core)
  if(PANDORA_STATIC AND NOT PANDORA_SANITIZE)
    target_link_options(${name} PRIVATE -static)
  endif()
endfunction()

pandora_executable(pandora-engine src/app/main.cpp)

if(PANDORA_LTO AND NOT PANDORA_SANITIZE AND CMAKE_BUILD_TYPE STREQUAL "Release")
  include(CheckIPOSupported)
  check_ipo_supported(RESULT pandora_ipo OUTPUT pandora_ipo_msg)
  if(pandora_ipo)
    set_property(TARGET pandora_core pandora-engine PROPERTY INTERPROCEDURAL_OPTIMIZATION ON)
  endif()
endif()

install(TARGETS pandora-engine RUNTIME DESTINATION bin)

if(PANDORA_BUILD_TESTS)
  add_library(pandora_synth STATIC src/synth/synth.cpp)
  target_link_libraries(pandora_synth PUBLIC pandora_core)
  pandora_executable(pandora-synth src/app/synth_main.cpp)
  target_link_libraries(pandora-synth PRIVATE pandora_synth)
  pandora_executable(pandora-bench bench/bench_main.cpp)
  target_link_libraries(pandora-bench PRIVATE pandora_synth)
  enable_testing()
  add_subdirectory(tests)
endif()
