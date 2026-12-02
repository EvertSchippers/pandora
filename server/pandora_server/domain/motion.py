"""Motion metadata registries: ``motion_type`` (orientation priors) and ``velocity`` (tracker
parameters and the weight of the motion-smoothness prior). One class per entry."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

from pandora_server.domain.registry import Registry


class MotionType:
    type: ClassVar[str]
    description: ClassVar[str]
    level_sigma_rad: ClassVar[float | None] = None
    yaw_walk_sigma_rad: ClassVar[float | None] = None

    def orientation_priors(self, trail_frame_ids: Sequence[str]) -> Iterator[dict[str, Any]]:
        """Prior factors (without ids) for one trail's ordered frame ids."""
        if self.level_sigma_rad is not None:
            for fid in trail_frame_ids:
                yield {"type": "level_prior", "frame": fid, "sigma": self.level_sigma_rad}
        if self.yaw_walk_sigma_rad is not None:
            for a, b in zip(trail_frame_ids, trail_frame_ids[1:], strict=False):
                yield {"type": "yaw_walk_prior", "frame_a": a, "frame_b": b, "sigma": self.yaw_walk_sigma_rad}


MOTION_TYPES: Registry[MotionType] = Registry("motion type")


class StableLevel(MotionType):
    type = "stable_level"
    description = "levelled and smoothed, free yaw"
    level_sigma_rad = 0.02


class StableYaw(MotionType):
    type = "stable_yaw"
    description = "levelled and stabilised, yaw may drift slowly"
    level_sigma_rad = 0.02
    yaw_walk_sigma_rad = 0.005


class Handheld(MotionType):
    type = "handheld"
    description = "shaky, unknown orientation"


@dataclass(frozen=True)
class TrackerParams:
    """Parameters of the feature tracker, in units of the tracking image."""

    search_radius_frac: float  # search radius as a fraction of the tracking image width
    template_refresh: int  # re-extract the template every N frames
    template_half: int = 10  # template is (2·half+1)² pixels
    grid_cols: int = 24
    grid_rows: int = 12
    min_score: float = 0.75  # normalised cross-correlation acceptance threshold
    reseed_interval: int = 3  # frames between reseeding passes
    ransac_threshold_px: float = 1.5  # inlier threshold, in tracking-image pixels
    min_inliers: int = 12
    max_tracks_factor: float = 1.15  # cap on live tracks, relative to the number of grid cells


class Velocity:
    type: ClassVar[str]
    description: ClassVar[str]
    tracker: ClassVar[TrackerParams]
    #: sigma of the constant-velocity prior in trail units; ``None`` = no prior
    smoothness_sigma: ClassVar[float | None]

    def smoothness_priors(self, trail_frame_ids: Sequence[str]) -> Iterator[dict[str, Any]]:
        if self.smoothness_sigma is None:
            return
        ids = trail_frame_ids
        for a, b, c in zip(ids, ids[1:], ids[2:], strict=False):
            yield {
                "type": "motion_smoothness_prior",
                "frame_a": a,
                "frame_b": b,
                "frame_c": c,
                "sigma": self.smoothness_sigma,
            }


VELOCITIES: Registry[Velocity] = Registry("velocity")


class Slow(Velocity):
    type = "slow"
    description = "walking pace, small frame-to-frame motion"
    tracker = TrackerParams(search_radius_frac=0.012, template_refresh=8)
    smoothness_sigma = 0.05


class Fast(Velocity):
    type = "fast"
    description = "vehicle or fast pan, large frame-to-frame motion"
    tracker = TrackerParams(search_radius_frac=0.03, template_refresh=3)
    smoothness_sigma = 0.2


class Timelapse(Velocity):
    type = "timelapse"
    description = "large, irregular steps between frames"
    tracker = TrackerParams(search_radius_frac=0.05, template_refresh=1, min_score=0.65, reseed_interval=1)
    smoothness_sigma = None


for _m in (StableLevel, StableYaw, Handheld):
    MOTION_TYPES.register(_m.type)(_m())
for _v in (Slow, Fast, Timelapse):
    VELOCITIES.register(_v.type)(_v())
