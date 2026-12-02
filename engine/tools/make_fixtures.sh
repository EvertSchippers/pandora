#!/usr/bin/env bash
# Regenerates the golden problems under contracts/fixtures/problems/.
#
#   engine/tools/make_fixtures.sh [build-dir]        (default: engine/build)
#
# Each fixture directory holds
#   problem.json            input of `pandora-engine init|solve` (references tracks.bin)
#   tracks.bin              binary track sidecar
#   truth.json              ground truth of the synthetic scene; "compare" says in which gauge
#                           (none | rigid | similarity) and within which rms tolerance a solution
#                           is expected to match it
#   expected_solution.json  output of `pandora-engine solve` (single-threaded) when generated
#
# The scenes are deterministic functions of the pandora-synth arguments below, so re-running this
# script only changes the fixtures when the generator or the engine changed.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
build="${1:-$here/../build}"
out="$here/../../contracts/fixtures/problems"
synth="$build/pandora-synth"
engine="$build/pandora-engine"

make_fixture() {
  local name="$1"; shift
  local dir="$out/$name"
  rm -rf "$dir"
  "$synth" --out "$dir" --threads 1 "$@"
  "$engine" solve --problem "$dir/problem.json" --out "$dir/expected_solution.json" > /dev/null
  "$synth" compare --solution "$dir/expected_solution.json" --truth "$dir/truth.json" \
    --gauge "$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['compare']['gauge'])" "$dir/truth.json")"
}

# 360° video, levelled; world frame from four camera positions; server-style motion priors
make_fixture equirect_stable_level_positions \
  --camera equirect_360 --motion stable_level --trails 1 --frames 30 --tracks 80 --seed 101 \
  --positions 4 --priors --gauge none --tol-position 0.15 --tol-rotation 0.04

# three trails tied together by annotations of six points only; scale/position/orientation free
make_fixture equirect_three_trails_annotations \
  --camera equirect_360 --motion stable_level --trails 3 --frames 24 --tracks 80 --seed 102 \
  --gauge similarity --tol-position 0.12 --tol-rotation 0.02

# pinhole, handheld; scale from a box of known size and one scale observation; tilt + yaw
make_fixture pinhole_handheld_box_scale \
  --camera pinhole --motion handheld --trails 2 --frames 24 --tracks 80 --seed 103 \
  --box --scale --tilts 2 --yaws 1 --gauge rigid --tol-position 0.15 --tol-rotation 0.02

# stabilised yaw with all prior types; edge line, cylinder silhouette and box annotations
make_fixture equirect_stable_yaw_line_cylinder \
  --camera equirect_360 --motion stable_yaw --trails 2 --frames 24 --tracks 80 --seed 104 \
  --priors --line --cylinder --box --positions 3 --annotations 4 \
  --gauge none --tol-position 0.15 --tol-rotation 0.04

# tracks only: no annotations or observations, every world freedom is reported in gauge_notes
make_fixture pinhole_tracks_only \
  --camera pinhole --motion handheld --trails 1 --frames 30 --tracks 80 --seed 105 \
  --point-objects 0 --gauge similarity --tol-position 0.05 --tol-rotation 0.01
