"""Trail cutting: split a video into runs of frames with unbroken tracking (pure function)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class FrameStat:
    """Tracking statistics of the step from frame ``index − 1`` to ``index``."""

    index: int
    tracked: int  # tracks alive in the previous frame
    survived: int  # of those, still alive (matched and geometrically consistent) in this frame
    pose_ok: bool  # frame-to-frame relative pose succeeded


@dataclass(frozen=True)
class CutParams:
    min_survival: float = 0.4  # cut when fewer than this fraction of tracks survive a step
    min_tracks: int = 8  # cut when fewer tracks than this connect two frames


def cut_trails(stats: Sequence[FrameStat], params: CutParams = CutParams()) -> list[tuple[int, int]]:
    """Return inclusive ``(start_index, end_index)`` ranges covering every frame exactly once.

    ``stats`` holds one entry per frame in order (the first entry's step statistics are ignored).
    A cut is placed before a frame when the frame-to-frame pose failed, too few tracks connect
    it to its predecessor, or most tracks were lost at once.
    """
    if not stats:
        return []
    trails: list[tuple[int, int]] = []
    start = stats[0].index
    prev = start
    for s in stats[1:]:
        lost_most = s.tracked > 0 and s.survived < params.min_survival * s.tracked
        cut = (not s.pose_ok) or s.survived < params.min_tracks or lost_most or s.index != prev + 1
        if cut:
            trails.append((start, prev))
            start = s.index
        prev = s.index
    trails.append((start, prev))
    return trails
