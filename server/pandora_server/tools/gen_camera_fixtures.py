"""Generate ``contracts/fixtures/camera_models/*.json`` from the formulas in contracts/README.md §1.

    python -m pandora_server.tools.gen_camera_fixtures [directory]

The bearings are computed here with plain ``math`` — deliberately not with the camera model classes,
so the fixtures are an independent reference for both the Python and the TypeScript implementation.
Every case is exact for ``unproject(pixel) -> bearing``. For ``project(bearing) -> pixel`` note the
cases in the ``*_edge_cases`` files: at the poles the longitude (u) is undefined, and u = 0 and u = W
are the same bearing (the seam), so compare projections there via ``unproject(project(b)) == b``
(tolerance ~1e-7: asin loses precision next to the poles).
"""

from __future__ import annotations

import json
import math
import random
import sys
from pathlib import Path
from typing import Any


def equirect(u: float, v: float, w: int, h: int) -> list[float]:
    lon = (u / w - 0.5) * 2.0 * math.pi
    lat = (0.5 - v / h) * math.pi
    return [math.cos(lat) * math.sin(lon), -math.sin(lat), math.cos(lat) * math.cos(lon)]


def pinhole(u: float, v: float, cx: float, cy: float, f: float) -> list[float]:
    x, y, z = (u - cx) / f, (v - cy) / f, 1.0
    n = math.sqrt(x * x + y * y + z * z)
    return [x / n, y / n, z / n]


def _fixture(model: str, params: dict[str, float], w: int, h: int, pixels: list[list[float]]) -> dict[str, Any]:
    cases = []
    for u, v in pixels:
        b = equirect(u, v, w, h) if model == "equirect_360" else pinhole(u, v, params["cx"], params["cy"], params["f"])
        cases.append({"pixel": [u, v], "bearing": [0.0 if abs(c) < 5e-17 else c for c in b]})
    return {"model": model, "params": params, "width": w, "height": h, "cases": cases}


def build() -> dict[str, dict[str, Any]]:
    rng = random.Random(20240601)
    out: dict[str, dict[str, Any]] = {}

    w, h = 3840, 1920
    interior = [
        [w / 2, h / 2],  # centre: forward (0, 0, 1)
        [3 * w / 4, h / 2],  # right (1, 0, 0)
        [w / 4, h / 2],  # left (−1, 0, 0)
        [w / 2, h / 4],  # 45° up: y negative
        [w / 2, 3 * h / 4],  # 45° down: y positive
        [0.5, 0.5],  # centre of the top-left pixel
        [w - 0.5, h - 0.5],  # centre of the bottom-right pixel
        [1234.25, 987.75],  # sub-pixel
        [w / 8, h / 3],
        [7 * w / 8, 2 * h / 3],
    ] + [[round(rng.uniform(1, w - 1), 3), round(rng.uniform(1, h - 1), 3)] for _ in range(20)]
    out["equirect_360_3840x1920"] = _fixture("equirect_360", {}, w, h, interior)
    out["equirect_360_edge_cases"] = _fixture(
        "equirect_360",
        {},
        w,
        h,
        [
            [0.0, h / 2],  # seam, left edge: backward (0, 0, −1)
            [float(w), h / 2],  # seam, right edge: the same bearing
            [0.0, 0.0],  # top-left corner: zenith (0, −1, 0)
            [w / 2, 0.0],  # zenith, any u
            [float(w), 0.0],
            [w / 2, float(h)],  # nadir (0, 1, 0)
            [0.0, float(h)],
            [1e-6, h / 2],  # just right of the seam
            [w - 1e-6, h / 2],  # just left of the seam
            [w / 2, 1e-6],  # just below the zenith
        ],
    )
    w2, h2 = 1000, 500
    out["equirect_360_1000x500"] = _fixture(
        "equirect_360",
        {},
        w2,
        h2,
        [[500.0, 250.0], [750.0, 250.0], [250.0, 125.0], [0.5, 499.5], [999.5, 0.5]]
        + [[round(rng.uniform(1, w2 - 1), 3), round(rng.uniform(1, h2 - 1), 3)] for _ in range(10)],
    )

    w, h = 1920, 1080
    centred = {"cx": 960.0, "cy": 540.0, "f": 1200.0}
    out["pinhole_1920x1080"] = _fixture(
        "pinhole",
        centred,
        w,
        h,
        [
            [960.0, 540.0],  # principal point: (0, 0, 1)
            [0.0, 0.0],  # image corners
            [float(w), 0.0],
            [0.0, float(h)],
            [float(w), float(h)],
            [960.0 + 1200.0, 540.0],  # 45° right
            [960.0, 540.0 - 1200.0],  # 45° up, outside the image
            [0.5, 0.5],
            [1000.125, 333.875],
        ]
        + [[round(rng.uniform(0, w), 3), round(rng.uniform(0, h), 3)] for _ in range(15)],
    )
    off = {"cx": 1011.37, "cy": 498.62, "f": 843.5}
    out["pinhole_offcentre_wide"] = _fixture(
        "pinhole",
        off,
        w,
        h,
        [[1011.37, 498.62], [0.0, 0.0], [float(w), float(h)], [-500.0, 2000.0], [1011.37 + 843.5, 498.62 + 843.5]]
        + [[round(rng.uniform(0, w), 3), round(rng.uniform(0, h), 3)] for _ in range(15)],
    )
    portrait = {"cx": 360.0, "cy": 640.0, "f": 3000.0}
    out["pinhole_portrait_tele"] = _fixture(
        "pinhole",
        portrait,
        720,
        1280,
        [[360.0, 640.0], [0.0, 0.0], [720.0, 1280.0], [360.5, 640.5]]
        + [[round(rng.uniform(0, 720), 3), round(rng.uniform(0, 1280), 3)] for _ in range(10)],
    )
    return out


def main() -> None:
    default = Path(__file__).resolve().parents[3] / "contracts" / "fixtures" / "camera_models"
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else default
    target.mkdir(parents=True, exist_ok=True)
    for name, fixture in build().items():
        (target / f"{name}.json").write_text(json.dumps(fixture, indent=1) + "\n")
        print(f"wrote {target / name}.json ({len(fixture['cases'])} cases)")


if __name__ == "__main__":
    main()
