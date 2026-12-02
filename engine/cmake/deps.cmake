# Third-party dependencies, pinned for reproducible builds (FetchContent).
#
#   Eigen          3.4.0          MPL2
#   g2o            20241228_git   BSD (core + stuff only; Eigen sparse backend, no CHOLMOD/CSparse)
#   nlohmann/json  3.11.3         MIT
#   Catch2         3.5.4          BSL-1.0 (tests only)
include(FetchContent)
set(FETCHCONTENT_QUIET ON)

# --- Eigen: headers only. We do not run Eigen's own (slow) CMake project; we just expose the
# imported target and let find_package(Eigen3) inside g2o resolve to it.
FetchContent_Declare(Eigen3
  URL https://gitlab.com/libeigen/eigen/-/archive/3.4.0/eigen-3.4.0.tar.gz
  URL_HASH SHA256=8586084f71f9bde545ee7fa6d00288b264a2b7ac3607b974e54d13e7162c1c72
  SOURCE_SUBDIR pandora-no-cmake          # non-existent: populate only
  OVERRIDE_FIND_PACKAGE)
FetchContent_MakeAvailable(Eigen3)
if(NOT TARGET Eigen3::Eigen)
  add_library(Eigen3::Eigen INTERFACE IMPORTED GLOBAL)
  set_target_properties(Eigen3::Eigen PROPERTIES
    INTERFACE_INCLUDE_DIRECTORIES "${eigen3_SOURCE_DIR}"
    INTERFACE_COMPILE_DEFINITIONS "EIGEN_MPL2_ONLY")
endif()
set(EIGEN3_INCLUDE_DIR "${eigen3_SOURCE_DIR}" CACHE PATH "" FORCE)
set(EIGEN3_VERSION_STRING "3.4.0" CACHE STRING "" FORCE)
set(Eigen3_VERSION "3.4.0" CACHE STRING "" FORCE)

# --- g2o: only the optimiser core. No apps, examples, viewer, type libraries or GPL solvers.
set(BUILD_SHARED_LIBS OFF CACHE BOOL "" FORCE)
set(G2O_BUILD_APPS OFF CACHE BOOL "" FORCE)
set(G2O_BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
set(G2O_USE_OPENGL OFF CACHE BOOL "" FORCE)
set(G2O_USE_CHOLMOD OFF CACHE BOOL "" FORCE)
set(G2O_USE_CSPARSE OFF CACHE BOOL "" FORCE)
set(G2O_USE_LOGGING OFF CACHE BOOL "" FORCE)
set(G2O_USE_VENDORED_CERES ON CACHE BOOL "" FORCE)
set(G2O_USE_OPENMP ON CACHE BOOL "" FORCE)
set(G2O_FAST_MATH OFF CACHE BOOL "" FORCE)
# The engine owns vertices, edges and kernels itself (vertices outlive the per-stage optimisers).
set(G2O_NO_IMPLICIT_OWNERSHIP_OF_OBJECTS ON CACHE BOOL "" FORCE)
set(BUILD_WITH_MARCH_NATIVE OFF CACHE BOOL "" FORCE)
foreach(t SLAM2D_TYPES SLAM2D_ADDON_TYPES DATA_TYPES SCLAM2D_TYPES SLAM3D_TYPES SLAM3D_ADDON_TYPES
          SBA_TYPES ICP_TYPES SIM3_TYPES)
  set(G2O_BUILD_${t} OFF CACHE BOOL "" FORCE)
endforeach()
FetchContent_Declare(g2o
  GIT_REPOSITORY https://github.com/RainerKuemmerle/g2o.git
  GIT_TAG eec325a1da1273e87bc97887d49e70570f28570c   # tag 20241228_git
  GIT_SHALLOW FALSE
  EXCLUDE_FROM_ALL)
FetchContent_MakeAvailable(g2o)

FetchContent_Declare(nlohmann_json
  URL https://github.com/nlohmann/json/releases/download/v3.11.3/json.tar.xz
  URL_HASH SHA256=d6c65aca6b1ed68e7a182f4757257b107ae403032760ed6ef121c9d55e81757d
  EXCLUDE_FROM_ALL)
FetchContent_MakeAvailable(nlohmann_json)

if(PANDORA_BUILD_TESTS)
  FetchContent_Declare(Catch2
    GIT_REPOSITORY https://github.com/catchorg/Catch2.git
    GIT_TAG b5373dadca40b7edc8570cf9470b9b1cb1934d40   # v3.5.4
    EXCLUDE_FROM_ALL)
  FetchContent_MakeAvailable(Catch2)
endif()
