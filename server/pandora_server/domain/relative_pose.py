"""Frame-to-frame relative pose from bearing correspondences (pure NumPy).

Works on unit bearings, so 360° and pinhole footage share one code path. A RANSAC over a
linear 8-point essential-matrix solver finds the inlier set; a rotation-only model is fitted
alongside so that a rotating or stationary camera (where the essential matrix is degenerate)
is reported as ``t_dir = 0`` instead of a failure.

Convention (contracts/README.md §3): ``p_to = R·p_from + λ·t_dir``.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

FloatArray = npt.NDArray[np.float64]
BoolArray = npt.NDArray[np.bool_]


@dataclass
class RelativePose:
    ok: bool
    r: FloatArray  # R_to_from
    t_dir: FloatArray  # unit, or zeros for (near) pure rotation
    inliers: BoolArray


def _failed(n: int, keep: bool = False) -> RelativePose:
    return RelativePose(False, np.eye(3), np.zeros(3), np.full(n, keep, dtype=bool))


def kabsch(b_from: FloatArray, b_to: FloatArray) -> FloatArray:
    """Rotation ``R`` minimising ``|b_to − R·b_from|`` (also batched over a leading axis)."""
    h = np.swapaxes(b_to, -1, -2) @ b_from  # sum of b_to·b_fromᵀ
    u, _, vt = np.linalg.svd(h)
    d = np.sign(np.linalg.det(u @ vt))
    u = u.copy()
    u[..., :, 2] *= d[..., None] if np.ndim(d) else d
    return np.asarray(u @ vt)


def _essential_from(a_rows: FloatArray) -> FloatArray:
    """Null vector(s) of the stacked epipolar constraints, as 3×3 matrices."""
    if a_rows.shape[-2] >= 9:
        # normal equations keep the SVD small for the all-inlier refit
        _, _, vt = np.linalg.svd(np.swapaxes(a_rows, -1, -2) @ a_rows)
    else:
        _, _, vt = np.linalg.svd(a_rows, full_matrices=True)
    return np.asarray(vt[..., -1, :].reshape(*a_rows.shape[:-2], 3, 3))


def _constraint_rows(b_from: FloatArray, b_to: FloatArray) -> FloatArray:
    # b_toᵀ·E·b_from = 0  →  row = vec(b_to ⊗ b_from)
    return (b_to[..., :, None] * b_from[..., None, :]).reshape(*b_from.shape[:-1], 9)


def _epipolar_error(e: FloatArray, b_from: FloatArray, b_to: FloatArray) -> FloatArray:
    """Angular distance (≈ rad) of each bearing from its epipolar plane; max of both directions.

    ``e`` is ``(K, 3, 3)``; returns ``(K, N)``.
    """
    eb1 = np.einsum("kij,nj->kni", e, b_from)
    etb2 = np.einsum("kji,nj->kni", e, b_to)
    num = np.abs(np.einsum("kni,ni->kn", eb1, b_to))
    n1 = np.linalg.norm(eb1, axis=2)
    n2 = np.linalg.norm(etb2, axis=2)
    return np.asarray(num / np.maximum(np.minimum(n1, n2), 1e-12))


def _project_essential(e: FloatArray) -> tuple[FloatArray, FloatArray, FloatArray]:
    u, _, vt = np.linalg.svd(e)
    if np.linalg.det(u) < 0:
        u = -u
    if np.linalg.det(vt) < 0:
        vt = -vt
    return u @ np.diag([1.0, 1.0, 0.0]) @ vt, u, vt


def _depths(r: FloatArray, t: FloatArray, b_from: FloatArray, b_to: FloatArray) -> tuple[FloatArray, FloatArray]:
    """Least-squares depths with ``λ_to·b_to = λ_from·R·b_from + t``."""
    x = b_from @ r.T
    a = np.einsum("ni,ni->n", x, b_to)
    xt = x @ t
    bt = b_to @ t
    den = np.maximum(1.0 - a * a, 1e-12)
    return (a * bt - xt) / den, (bt - a * xt) / den


def _rodrigues(w: FloatArray) -> FloatArray:
    theta = float(np.linalg.norm(w))
    k = np.array([[0.0, -w[2], w[1]], [w[2], 0.0, -w[0]], [-w[1], w[0], 0.0]])
    if theta < 1e-12:
        return np.eye(3) + k
    return np.asarray(np.eye(3) + np.sin(theta) / theta * k + (1.0 - np.cos(theta)) / theta**2 * (k @ k))


def _plane_residuals(r: FloatArray, t: FloatArray, b_from: FloatArray, b_to: FloatArray) -> FloatArray:
    """Sine of the angle between ``b_to`` and the epipolar plane spanned by ``t`` and ``R·b_from``."""
    n = np.cross(t, b_from @ r.T)
    return np.asarray(np.einsum("ni,ni->n", n, b_to) / np.maximum(np.linalg.norm(n, axis=1), 1e-12))


def refine_pose(
    r: FloatArray, t: FloatArray, b_from: FloatArray, b_to: FloatArray, iterations: int = 6
) -> tuple[FloatArray, FloatArray]:
    """Gauss–Newton polish of ``(R, t_dir)`` on the epipolar-plane residuals (numeric Jacobian)."""
    t = t / np.linalg.norm(t)
    cost = float(np.sum(_plane_residuals(r, t, b_from, b_to) ** 2))
    eps = 1e-6
    for _ in range(iterations):
        res = _plane_residuals(r, t, b_from, b_to)
        jac = np.empty((len(res), 6))
        for k in range(3):
            d = np.zeros(3)
            d[k] = eps
            jac[:, k] = (_plane_residuals(r @ _rodrigues(d), t, b_from, b_to) - res) / eps
            jac[:, 3 + k] = (_plane_residuals(r, t + d, b_from, b_to) - res) / eps
        h = jac.T @ jac
        step = -np.linalg.solve(h + 1e-9 * np.trace(h) * np.eye(6) + 1e-15 * np.eye(6), jac.T @ res)
        r_new = r @ _rodrigues(step[:3])
        t_new = t + step[3:]
        norm = float(np.linalg.norm(t_new))
        if norm < 1e-9:
            break
        t_new = t_new / norm
        new_cost = float(np.sum(_plane_residuals(r_new, t_new, b_from, b_to) ** 2))
        if new_cost >= cost:
            break
        improved = cost - new_cost
        r, t, cost = r_new, t_new, new_cost
        if improved < 1e-12 * max(cost, 1e-30):
            break
    return r, t


def estimate_relative_pose(
    b_from: FloatArray,
    b_to: FloatArray,
    threshold_rad: float,
    rng: np.random.Generator,
    iterations: int = 160,
    min_inliers: int = 12,
    min_inlier_ratio: float = 0.35,
) -> RelativePose:
    b_from = np.asarray(b_from, dtype=np.float64)
    b_to = np.asarray(b_to, dtype=np.float64)
    n = len(b_from)
    if n < max(8, min_inliers):
        return _failed(n)

    # --- rotation-only hypotheses (2-point Kabsch) -------------------------------------------
    k_rot = max(16, iterations // 4)
    idx = np.stack([rng.permutation(n)[:2] for _ in range(k_rot)])
    rots = kabsch(b_from[idx], b_to[idx])  # (K, 3, 3)
    pred = np.einsum("kij,nj->kni", rots, b_from)
    rot_err = np.linalg.norm(pred - b_to[None], axis=2)
    rot_counts = (rot_err < threshold_rad).sum(axis=1)
    best_rot = int(np.argmax(rot_counts))
    rot_inl = rot_err[best_rot] < threshold_rad
    r_rot = rots[best_rot]
    for _ in range(2):
        if rot_inl.sum() < 3:
            break
        r_rot = kabsch(b_from[rot_inl], b_to[rot_inl])
        rot_inl = np.linalg.norm(b_from @ r_rot.T - b_to, axis=1) < threshold_rad

    # --- essential-matrix hypotheses (8-point) -----------------------------------------------
    idx = np.stack([rng.permutation(n)[:8] for _ in range(iterations)])
    cands = _essential_from(_constraint_rows(b_from[idx], b_to[idx]))
    err = _epipolar_error(cands, b_from, b_to)
    counts = (err < threshold_rad).sum(axis=1)
    best = int(np.argmax(counts))
    ess_inl = err[best] < threshold_rad
    e_best = cands[best]
    for _ in range(2):
        if ess_inl.sum() < 8:
            break
        e_fit, _, _ = _project_essential(_essential_from(_constraint_rows(b_from[ess_inl], b_to[ess_inl])))
        new_inl = _epipolar_error(e_fit[None], b_from, b_to)[0] < threshold_rad
        if new_inl.sum() < ess_inl.sum():
            break
        e_best, ess_inl = e_fit, new_inl

    n_rot, n_ess = int(rot_inl.sum()), int(ess_inl.sum())
    need = max(min_inliers, int(np.ceil(min_inlier_ratio * n)))
    if max(n_rot, n_ess) < need:
        return _failed(n)

    # Pure rotation only when the rotation fits clearly better than the noise threshold;
    # otherwise small-parallax steps would lose their translation direction.
    n_rot_tight = int((np.linalg.norm(b_from @ r_rot.T - b_to, axis=1) < 0.5 * threshold_rad).sum())
    if n_rot >= need and n_rot_tight >= 0.9 * n_ess:
        # translation is not observable: report a pure rotation
        return RelativePose(True, r_rot, np.zeros(3), rot_inl | (ess_inl & (n_ess >= need)))

    _, u, vt = _project_essential(e_best)
    w = np.array([[0.0, -1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]])
    best_pose: tuple[FloatArray, FloatArray] | None = None
    best_front = -1
    bf, bt = b_from[ess_inl], b_to[ess_inl]
    for r in (u @ w @ vt, u @ w.T @ vt):
        for t in (u[:, 2], -u[:, 2]):
            l1, l2 = _depths(r, t, bf, bt)
            front = int(((l1 > 0) & (l2 > 0)).sum())
            if front > best_front:
                best_front, best_pose = front, (r, t)
    assert best_pose is not None
    r, t = best_pose
    if best_front < 0.5 * n_ess:
        return _failed(n)
    r, t = refine_pose(r, t, bf, bt)
    for _ in range(2):  # re-select the inliers with the polished pose, then polish again
        l1, l2 = _depths(r, t, b_from, b_to)
        inl = (np.abs(_plane_residuals(r, t, b_from, b_to)) < threshold_rad) & (l1 > 0) & (l2 > 0)
        if inl.sum() < need or np.array_equal(inl, ess_inl):
            break
        ess_inl = inl
        r, t = refine_pose(r, t, b_from[inl], b_to[inl])
    return RelativePose(True, r, t / np.linalg.norm(t), ess_inl)
