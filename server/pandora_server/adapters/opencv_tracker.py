"""``OpenCvTracker``: uniformly spread random points tracked by template matching, with a
frame-to-frame relative pose (RANSAC on bearings) rejecting outliers and reseeding of lost tracks.

Positions are continuous pixel coordinates of the tracking image (origin at the top-left corner
of the top-left pixel); bearings are computed with the full-resolution camera model at the
full-resolution-equivalent coordinates.
"""

from __future__ import annotations

from typing import Any

import cv2
import numpy as np
import numpy.typing as npt

from pandora_server.domain.camera_models import CameraModel
from pandora_server.domain.geometry import rot_to_quat
from pandora_server.domain.motion import TrackerParams
from pandora_server.domain.relative_pose import estimate_relative_pose
from pandora_server.domain.trail_cutting import FrameStat
from pandora_server.ports import FrameTracks, TrackingSession

cv2.setNumThreads(2)

_SEED_CANDIDATES = 8


def _subpixel(res: npt.NDArray[Any], x: int, y: int) -> tuple[float, float]:
    """Parabolic refinement of a correlation peak."""
    dx = dy = 0.0
    if 0 < x < res.shape[1] - 1:
        left, mid, right = float(res[y, x - 1]), float(res[y, x]), float(res[y, x + 1])
        den = left - 2 * mid + right
        if den < -1e-9:
            dx = float(np.clip(0.5 * (left - right) / den, -0.5, 0.5))
    if 0 < y < res.shape[0] - 1:
        up, mid, down = float(res[y - 1, x]), float(res[y, x]), float(res[y + 1, x])
        den = up - 2 * mid + down
        if den < -1e-9:
            dy = float(np.clip(0.5 * (up - down) / den, -0.5, 0.5))
    return dx, dy


class _Session:
    def __init__(
        self,
        camera: CameraModel,
        image_size: tuple[int, int],
        params: TrackerParams,
        first_track_id: int,
        seed: int,
    ) -> None:
        self.camera = camera
        self.w, self.h = image_size
        self.p = params
        self.scale_x = camera.width / self.w
        self.scale_y = camera.height / self.h
        self.wrap = camera.wraps_horizontally
        self.half = params.template_half
        self.radius = max(4, int(round(params.search_radius_frac * self.w)))
        self.pad = self.radius * 2 + self.half + 2 if self.wrap else 0
        self.rng = np.random.default_rng(seed)
        self.next_id = first_track_id
        self.threshold_rad = params.ransac_threshold_px * camera.pixel_angle() * self.scale_x
        # rows usable for tracking (templates must fit; strongly distorted latitudes are skipped)
        margin = self.half + 1
        self.y_min, self.y_max = float(margin), float(self.h - margin)
        max_lat = camera.max_trackable_latitude()
        if max_lat is not None and self.wrap:
            band = max_lat / np.pi * self.h
            self.y_min = max(self.y_min, self.h / 2 - band)
            self.y_max = min(self.y_max, self.h / 2 + band)
        self.x_min, self.x_max = (0.0, float(self.w)) if self.wrap else (float(margin), float(self.w - margin))

        self.ids = np.empty(0, dtype=np.uint32)
        self.pts = np.empty((0, 2), dtype=np.float64)  # continuous tracking-image pixels
        self.vel = np.empty((0, 2), dtype=np.float64)
        self.off = np.empty((0, 2), dtype=np.float64)  # track position − template centre
        self.age = np.empty(0, dtype=np.int32)  # frames since the template was taken
        self.templates: list[npt.NDArray[np.uint8]] = []
        self.bearings = np.empty((0, 3), dtype=np.float64)
        self.frames_seen = 0

    # --- helpers ----------------------------------------------------------------------------------
    def _bearings(self, pts: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
        full = pts * np.array([self.scale_x, self.scale_y])
        return self.camera.unproject(full)

    def _padded(self, gray: npt.NDArray[np.uint8]) -> npt.NDArray[np.uint8]:
        if not self.wrap:
            return gray
        return cv2.copyMakeBorder(gray, 0, 0, self.pad, self.pad, cv2.BORDER_WRAP)  # type: ignore[return-value]

    def _template(self, padded: npt.NDArray[np.uint8], cx: int, cy: int) -> npt.NDArray[np.uint8] | None:
        """Patch centred on integer pixel (cx, cy) of the unpadded image."""
        h = self.half
        x0, y0 = cx + self.pad - h, cy - h
        if x0 < 0 or y0 < 0 or x0 + 2 * h + 1 > padded.shape[1] or y0 + 2 * h + 1 > padded.shape[0]:
            return None
        return padded[y0 : y0 + 2 * h + 1, x0 : x0 + 2 * h + 1].copy()

    # --- matching ---------------------------------------------------------------------------------
    def _match(self, padded: npt.NDArray[np.uint8]) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.bool_]]:
        n = len(self.ids)
        new_pts = np.zeros((n, 2))
        ok = np.zeros(n, dtype=bool)
        h, r = self.half, self.radius
        ph, pw = padded.shape
        for i in range(n):
            centre = self.pts[i] - self.off[i] + self.vel[i]  # predicted template centre (continuous)
            cx, cy = int(np.floor(centre[0])), int(np.floor(centre[1]))
            x0, x1 = cx + self.pad - h - r, cx + self.pad + h + r + 1
            y0, y1 = cy - h - r, cy + h + r + 1
            x0c, y0c, x1c, y1c = max(x0, 0), max(y0, 0), min(x1, pw), min(y1, ph)
            if x1c - x0c < 2 * h + 1 or y1c - y0c < 2 * h + 1:
                continue
            res = cv2.matchTemplate(padded[y0c:y1c, x0c:x1c], self.templates[i], cv2.TM_CCOEFF_NORMED)
            _, score, _, loc = cv2.minMaxLoc(res)
            if not np.isfinite(score) or score < self.p.min_score:
                continue
            dx, dy = _subpixel(res, loc[0], loc[1])
            # centre of the matched patch, continuous coordinates of the unpadded image
            mx = x0c + loc[0] + h + 0.5 + dx - self.pad
            my = y0c + loc[1] + h + 0.5 + dy
            new_pts[i] = (mx + self.off[i, 0], my + self.off[i, 1])
            ok[i] = True
        return new_pts, ok

    def _in_bounds(self, pts: npt.NDArray[np.float64]) -> npt.NDArray[np.bool_]:
        ok = (pts[:, 1] >= self.y_min) & (pts[:, 1] < self.y_max)
        if not self.wrap:
            ok &= (pts[:, 0] >= self.x_min) & (pts[:, 0] < self.x_max)
        return np.asarray(ok)

    def _keep(self, mask: npt.NDArray[np.bool_]) -> None:
        self.ids, self.pts, self.vel = self.ids[mask], self.pts[mask], self.vel[mask]
        self.off, self.age, self.bearings = self.off[mask], self.age[mask], self.bearings[mask]
        self.templates = [t for t, m in zip(self.templates, mask, strict=True) if m]

    # --- seeding ----------------------------------------------------------------------------------
    def _seed(self, gray: npt.NDArray[np.uint8], padded: npt.NDArray[np.uint8]) -> int:
        cols, rows = self.p.grid_cols, self.p.grid_rows
        cell_w = (self.x_max - self.x_min) / cols
        cell_h = (self.y_max - self.y_min) / rows
        occupied = np.zeros((rows, cols), dtype=bool)
        if len(self.pts):
            c = np.clip(((self.pts[:, 0] % self.w - self.x_min) / cell_w).astype(int), 0, cols - 1)
            r = np.clip(((self.pts[:, 1] - self.y_min) / cell_h).astype(int), 0, rows - 1)
            occupied[r, c] = True
        empty_r, empty_c = np.nonzero(~occupied)
        budget = int(self.p.max_tracks_factor * rows * cols) - len(self.ids)
        if len(empty_r) == 0 or budget <= 0:
            return 0
        if len(empty_r) > budget:
            pick = self.rng.choice(len(empty_r), size=budget, replace=False)
            empty_r, empty_c = empty_r[pick], empty_c[pick]
        small = cv2.resize(gray, (self.w // 2, self.h // 2), interpolation=cv2.INTER_AREA)
        eig = cv2.cornerMinEigenVal(small, blockSize=5, ksize=3)
        floor = 0.005 * float(eig.max())
        # uniformly random candidates per empty cell; keep the most textured one
        k = _SEED_CANDIDATES
        u = self.x_min + (empty_c[:, None] + self.rng.random((len(empty_c), k))) * cell_w
        v = self.y_min + (empty_r[:, None] + self.rng.random((len(empty_r), k))) * cell_h
        ui = np.clip(u.astype(int), 0, self.w - 1)
        vi = np.clip(v.astype(int), 0, self.h - 1)
        score = eig[np.clip(vi // 2, 0, eig.shape[0] - 1), np.clip(ui // 2, 0, eig.shape[1] - 1)]
        best = np.argmax(score, axis=1)
        sel = np.arange(len(best))
        good = score[sel, best] > max(floor, 1e-12)
        added = 0
        new_pts, new_ids = [], []
        for cx, cy in zip(ui[sel, best][good], vi[sel, best][good], strict=True):
            tmpl = self._template(padded, int(cx), int(cy))
            if tmpl is None or float(tmpl.std()) < 2.0:
                continue
            self.templates.append(tmpl)
            new_pts.append((cx + 0.5, cy + 0.5))
            new_ids.append(self.next_id)
            self.next_id += 1
            added += 1
        if added:
            pts = np.array(new_pts, dtype=np.float64)
            self.pts = np.concatenate([self.pts, pts])
            self.ids = np.concatenate([self.ids, np.array(new_ids, dtype=np.uint32)])
            self.vel = np.concatenate([self.vel, np.zeros((added, 2))])
            self.off = np.concatenate([self.off, np.zeros((added, 2))])
            self.age = np.concatenate([self.age, np.zeros(added, dtype=np.int32)])
            self.bearings = np.concatenate([self.bearings, self._bearings(pts)])
        return added

    def _refresh_templates(self, padded: npt.NDArray[np.uint8]) -> None:
        for i in np.nonzero(self.age >= self.p.template_refresh)[0]:
            cx, cy = int(np.floor(self.pts[i, 0])), int(np.floor(self.pts[i, 1]))
            tmpl = self._template(padded, cx % self.w if self.wrap else cx, cy)
            if tmpl is None:
                continue
            self.templates[i] = tmpl
            self.off[i] = (self.pts[i, 0] - (cx + 0.5), self.pts[i, 1] - (cy + 0.5))
            self.age[i] = 0

    # --- main -------------------------------------------------------------------------------------
    def process(self, index: int, gray: npt.NDArray[np.uint8]) -> FrameTracks:
        if gray.shape != (self.h, self.w):
            raise ValueError(f"tracking image is {gray.shape[1]}x{gray.shape[0]}, expected {self.w}x{self.h}")
        padded = self._padded(gray)
        tracked = len(self.ids)
        survived = 0
        pose_ok = True
        rel_q = (1.0, 0.0, 0.0, 0.0)
        rel_t = (0.0, 0.0, 0.0)
        first = self.frames_seen == 0

        if tracked:
            new_pts, ok = self._match(padded)
            ok &= self._in_bounds(new_pts)
            cur_b = self._bearings(new_pts)
            pose = estimate_relative_pose(
                self.bearings[ok], cur_b[ok], self.threshold_rad, self.rng, min_inliers=self.p.min_inliers
            )
            pose_ok = pose.ok
            if pose.ok:
                keep = ok.copy()
                keep[np.nonzero(ok)[0]] = pose.inliers
                step = new_pts - self.pts
                self.vel = step
                self.pts = new_pts.copy()
                if self.wrap:
                    self.pts[:, 0] %= self.w
                self.bearings = cur_b
                self.age = self.age + 1
                self._keep(keep)
                survived = len(self.ids)
                rel_q = tuple(float(v) for v in rot_to_quat(pose.r))  # type: ignore[assignment]
                rel_t = tuple(float(v) for v in pose.t_dir)  # type: ignore[assignment]
                self._refresh_templates(padded)
            else:
                # no geometric check possible: drop everything and start over on this frame
                self._keep(np.zeros(tracked, dtype=bool))
        elif not first:
            pose_ok = False

        cells = self.p.grid_cols * self.p.grid_rows
        if first or not pose_ok or self.frames_seen % self.p.reseed_interval == 0 or len(self.ids) < 0.6 * cells:
            self._seed(gray, padded)
        self.frames_seen += 1

        order = np.argsort(self.ids, kind="stable")
        return FrameTracks(
            index=index,
            track_ids=self.ids[order].astype(np.uint32),
            bearings=self.bearings[order].astype(np.float32),
            stat=FrameStat(index, tracked, survived, pose_ok),
            rel_q=rel_q,
            rel_t=rel_t,
        )


class OpenCvTracker:
    def start(
        self,
        camera: CameraModel,
        image_size: tuple[int, int],
        params: TrackerParams,
        first_track_id: int = 0,
        seed: int = 0,
    ) -> TrackingSession:
        return _Session(camera, image_size, params, first_track_id, seed)
