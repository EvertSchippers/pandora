"""Rigid-body and similarity helpers (pure NumPy).

Conventions (docs/ARCHITECTURE.md §4, contracts/README.md §1): ``T_a_b`` maps points from b to a,
serialised as ``{"t": [x, y, z], "q": [w, x, y, z]}``; a similarity adds ``"s"`` and acts as
``p_a = s·R·p_b + t``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import numpy.typing as npt

FloatArray = npt.NDArray[np.float64]


def quat_to_rot(q: Any) -> FloatArray:
    """Rotation matrix from a ``[w, x, y, z]`` quaternion (normalised first)."""
    w, x, y, z = np.asarray(q, dtype=np.float64) / np.linalg.norm(q)
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ]
    )


def rot_to_quat(r: Any) -> FloatArray:
    """``[w, x, y, z]`` quaternion (w >= 0) from a rotation matrix."""
    m = np.asarray(r, dtype=np.float64)
    tr = m[0, 0] + m[1, 1] + m[2, 2]
    if tr > 0:
        s = 2.0 * np.sqrt(tr + 1.0)
        q = np.array([0.25 * s, (m[2, 1] - m[1, 2]) / s, (m[0, 2] - m[2, 0]) / s, (m[1, 0] - m[0, 1]) / s])
    elif m[0, 0] > m[1, 1] and m[0, 0] > m[2, 2]:
        s = 2.0 * np.sqrt(1.0 + m[0, 0] - m[1, 1] - m[2, 2])
        q = np.array([(m[2, 1] - m[1, 2]) / s, 0.25 * s, (m[0, 1] + m[1, 0]) / s, (m[0, 2] + m[2, 0]) / s])
    elif m[1, 1] > m[2, 2]:
        s = 2.0 * np.sqrt(1.0 + m[1, 1] - m[0, 0] - m[2, 2])
        q = np.array([(m[0, 2] - m[2, 0]) / s, (m[0, 1] + m[1, 0]) / s, 0.25 * s, (m[1, 2] + m[2, 1]) / s])
    else:
        s = 2.0 * np.sqrt(1.0 + m[2, 2] - m[0, 0] - m[1, 1])
        q = np.array([(m[1, 0] - m[0, 1]) / s, (m[0, 2] + m[2, 0]) / s, (m[1, 2] + m[2, 1]) / s, 0.25 * s])
    q = q / np.linalg.norm(q)
    return -q if q[0] < 0 else q


def rotation_angle(r: Any) -> float:
    """Rotation angle (rad) of a rotation matrix."""
    return float(np.arccos(np.clip((np.trace(np.asarray(r)) - 1.0) / 2.0, -1.0, 1.0)))


def _identity_r() -> FloatArray:
    return np.eye(3)


def _zero_t() -> FloatArray:
    return np.zeros(3)


@dataclass(frozen=True)
class Pose:
    """Rigid transform ``p_a = R·p_b + t``."""

    r: FloatArray = field(default_factory=_identity_r)
    t: FloatArray = field(default_factory=_zero_t)

    @staticmethod
    def from_json(d: dict[str, Any]) -> Pose:
        return Pose(quat_to_rot(d["q"]), np.asarray(d["t"], dtype=np.float64))

    def to_json(self) -> dict[str, list[float]]:
        return {"t": [float(v) for v in self.t], "q": [float(v) for v in rot_to_quat(self.r)]}

    def compose(self, other: Pose) -> Pose:
        """``self ∘ other``: apply ``other`` first."""
        return Pose(self.r @ other.r, self.r @ other.t + self.t)

    def inverse(self) -> Pose:
        return Pose(self.r.T, -self.r.T @ self.t)

    def apply(self, p: Any) -> FloatArray:
        return np.asarray(p, dtype=np.float64) @ self.r.T + self.t


@dataclass(frozen=True)
class Sim3:
    """Similarity ``p_a = s·R·p_b + t``."""

    r: FloatArray = field(default_factory=_identity_r)
    t: FloatArray = field(default_factory=_zero_t)
    s: float = 1.0

    @staticmethod
    def from_json(d: dict[str, Any]) -> Sim3:
        return Sim3(quat_to_rot(d["q"]), np.asarray(d["t"], dtype=np.float64), float(d.get("s", 1.0)))

    def to_json(self) -> dict[str, Any]:
        return {
            "t": [float(v) for v in self.t],
            "q": [float(v) for v in rot_to_quat(self.r)],
            "s": float(self.s),
        }

    def world_pose(self, t_trail_frame: Pose) -> Pose:
        """``T_world_frame = S_world_trail ∘ T_trail_frame`` reported as a rigid pose."""
        return Pose(self.r @ t_trail_frame.r, self.s * (self.r @ t_trail_frame.t) + self.t)


def chain_relative_poses(
    n_frames: int, relative: dict[int, tuple[FloatArray, FloatArray]], centre: int | None = None
) -> list[Pose]:
    """Dead-reckon ``T_trail_frame`` for ``n_frames`` consecutive frames.

    ``relative[i]`` is ``(R, t_dir)`` of the step from local frame ``i - 1`` to ``i`` with the contract's
    convention ``p_to = R·p_from + λ·t_dir``; every step gets ``λ = 1`` (or 0 when ``t_dir`` is zero).
    The result is expressed relative to the central frame (identity there) and rescaled so that the
    mean step length is 1 when there is any translation.
    """
    poses = [Pose()]
    for i in range(1, n_frames):
        r, t = relative.get(i, (np.eye(3), np.zeros(3)))
        norm = float(np.linalg.norm(t))
        t_unit = t / norm if norm > 1e-9 else np.zeros(3)
        prev = poses[-1]
        # T_trail_to = T_trail_from ∘ (T_to_from)^-1
        poses.append(prev.compose(Pose(r, t_unit).inverse()))
    c = n_frames // 2 if centre is None else centre
    inv_c = poses[c].inverse()
    poses = [inv_c.compose(p) for p in poses]
    steps = [float(np.linalg.norm(poses[i].t - poses[i - 1].t)) for i in range(1, n_frames)]
    moving = [s for s in steps if s > 1e-9]
    if moving:
        scale = 1.0 / (sum(moving) / len(moving))
        poses = [Pose(p.r, p.t * scale) for p in poses]
    return poses
