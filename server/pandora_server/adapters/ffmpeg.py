"""``FfmpegFrameSource``: ffprobe, a single streaming ffmpeg decode, and on-demand full frames
with a size-bounded LRU cache on the volume."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import uuid
from collections.abc import Iterator
from fractions import Fraction
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from pandora_server.adapters.volume import VolumeBlobStore
from pandora_server.domain.entities import VideoInfo
from pandora_server.ports import DecodedFrame

log = logging.getLogger(__name__)


class VideoProbeError(ValueError):
    pass


def _rate(value: Any) -> float:
    try:
        f = Fraction(str(value))
        return float(f) if f > 0 else 0.0
    except (ValueError, ZeroDivisionError):
        return 0.0


def _even(v: float) -> int:
    return max(2, int(round(v / 2.0)) * 2)


class FfmpegFrameSource:
    def __init__(
        self,
        blobs: VolumeBlobStore,
        cache_bytes: int = 256 * 1024 * 1024,
        track_max_width: int = 1920,
        thumb_width: int = 320,
        threads: int = 2,
        ffmpeg: str = "ffmpeg",
        ffprobe: str = "ffprobe",
    ) -> None:
        self.blobs = blobs
        self.cache_bytes = cache_bytes
        self.track_max_width = track_max_width
        self.thumb_width = thumb_width
        self.threads = threads
        self.ffmpeg = ffmpeg
        self.ffprobe = ffprobe
        self.cache_root = blobs.path("cache/frames")
        self._cache_lock = threading.Lock()
        self._extract_slots = threading.Semaphore(2)

    # --- probe ------------------------------------------------------------------------------------
    def probe(self, source_key: str) -> VideoInfo:
        cmd = [
            self.ffprobe, "-v", "error", "-select_streams", "v:0",
            "-show_entries",
            "stream=width,height,r_frame_rate,avg_frame_rate,nb_frames,duration:stream_tags=rotate"
            ":stream_side_data=rotation:format=duration",
            "-of", "json", str(self.blobs.path(source_key)),
        ]  # fmt: skip
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            raise VideoProbeError("ffprobe timed out") from None
        if out.returncode != 0:
            tail = (out.stderr.strip().splitlines() or ["unknown error"])[-1]
            # ffprobe prefixes its message with the path on the volume: of no use to the client
            tail = tail.replace(f"{self.blobs.path(source_key)}: ", "")
            raise VideoProbeError(f"not a readable video file: {tail}")
        data = json.loads(out.stdout or "{}")
        streams = data.get("streams") or []
        if not streams:
            raise VideoProbeError("the file contains no video stream")
        s = streams[0]
        width, height = int(s.get("width") or 0), int(s.get("height") or 0)
        if width <= 0 or height <= 0:
            raise VideoProbeError("the video stream has no valid frame size")
        rotation = 0.0
        for sd in s.get("side_data_list") or []:
            if "rotation" in sd:
                rotation = float(sd["rotation"])
        if "rotate" in (s.get("tags") or {}):
            rotation = float(s["tags"]["rotate"])
        if int(round(abs(rotation))) % 180 == 90:  # ffmpeg auto-rotates while decoding
            width, height = height, width
        fps = _rate(s.get("avg_frame_rate")) or _rate(s.get("r_frame_rate"))
        if fps <= 0:
            raise VideoProbeError("the video stream has no frame rate")
        frame_count: int | None = None
        nb = str(s.get("nb_frames", ""))
        if nb.isdigit() and int(nb) > 0:
            frame_count = int(nb)
        else:
            for dur in (s.get("duration"), (data.get("format") or {}).get("duration")):
                try:
                    frame_count = max(1, int(round(float(str(dur)) * fps)))
                    break
                except (TypeError, ValueError):
                    continue
        return VideoInfo(width, height, fps, frame_count)

    def tracking_size(self, info: VideoInfo) -> tuple[int, int]:
        if info.width <= self.track_max_width:
            return _even(info.width), _even(info.height)
        w = _even(self.track_max_width)
        return w, _even(info.height * w / info.width)

    # --- streaming decode -------------------------------------------------------------------------
    def decode(
        self, source_key: str, info: VideoInfo, start_index: int = 0, thumbnails_from: int = 0
    ) -> Iterator[DecodedFrame]:
        tw, th = self.tracking_size(info)
        cmd = [self.ffmpeg, "-v", "error", "-nostdin", "-threads", str(self.threads)]
        if start_index > 0:
            cmd += ["-ss", f"{(start_index - 0.5) / info.fps:.6f}"]
        cmd += [
            "-i", str(self.blobs.path(source_key)), "-map", "0:v:0", "-an", "-sn", "-dn",
            "-vf", f"scale={tw}:{th}:flags=area", "-fps_mode", "passthrough",
            "-pix_fmt", "yuv420p", "-f", "rawvideo", "pipe:1",
        ]  # fmt: skip
        frame_bytes = tw * th * 3 // 2
        thumb_w = min(self.thumb_width, tw)
        thumb_h = max(2, int(round(th * thumb_w / tw)))
        with tempfile.TemporaryFile() as err:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, bufsize=0)
            assert proc.stdout is not None
            index = start_index
            try:
                while True:
                    buf = bytearray(frame_bytes)
                    view = memoryview(buf)
                    got = 0
                    while got < frame_bytes:
                        n = proc.stdout.readinto(view[got:])  # type: ignore[attr-defined]
                        if not n:
                            break
                        got += n
                    if got < frame_bytes:
                        break
                    yuv = np.frombuffer(buf, dtype=np.uint8)
                    gray = yuv[: tw * th].reshape(th, tw)
                    thumb: bytes | None = None
                    if index >= thumbnails_from:
                        bgr = cv2.cvtColor(yuv.reshape(th * 3 // 2, tw), cv2.COLOR_YUV2BGR_I420)
                        small = cv2.resize(bgr, (thumb_w, thumb_h), interpolation=cv2.INTER_AREA)
                        ok, enc = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 80])
                        thumb = enc.tobytes() if ok else None
                    yield DecodedFrame(index, gray, thumb)
                    index += 1
                rc = proc.wait(timeout=30)
                if rc != 0:
                    err.seek(0)
                    tail = err.read().decode(errors="replace").strip().splitlines()[-1:] or ["unknown error"]
                    if index == start_index:
                        raise RuntimeError(f"ffmpeg could not decode the video: {tail[0]}")
                    log.warning("ffmpeg exited with %d after %d frames: %s", rc, index, tail[0])
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.stdout.close()
                proc.wait()

    # --- frames on demand -------------------------------------------------------------------------
    def _cache_path(self, file_id: str, index: int) -> Path:
        return self.cache_root / file_id / f"{index}.jpg"

    def get_frame(self, file_id: str, source_key: str, index: int, fps: float) -> bytes:
        path = self._cache_path(file_id, index)
        try:
            data = path.read_bytes()
            os.utime(path, None)  # mark as recently used
            return data
        except FileNotFoundError:
            pass
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{index}.{uuid.uuid4().hex[:8]}.jpg")
        seek = max(0.0, (index - 0.5) / fps)
        # -ss before -i is frame-accurate when transcoding: ffmpeg seeks to the preceding
        # keyframe and discards decoded frames up to the requested time.
        cmd = [
            self.ffmpeg, "-v", "error", "-nostdin", "-threads", str(self.threads),
            "-ss", f"{seek:.6f}", "-i", str(self.blobs.path(source_key)),
            "-map", "0:v:0", "-frames:v", "1", "-q:v", "2", "-pix_fmt", "yuvj420p",
            "-f", "image2", "-c:v", "mjpeg", "-y", str(tmp),
        ]  # fmt: skip
        with self._extract_slots:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if out.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
            tmp.unlink(missing_ok=True)
            tail = (out.stderr.strip().splitlines() or ["no frame at this position"])[-1]
            raise LookupError(f"could not extract frame {index}: {tail}")
        data = tmp.read_bytes()
        os.replace(tmp, path)
        self._evict()
        return data

    def _evict(self) -> None:
        with self._cache_lock:
            entries: list[tuple[float, int, str]] = []
            total = 0
            for root, _dirs, files in os.walk(self.cache_root):
                for name in files:
                    p = os.path.join(root, name)
                    try:
                        st = os.stat(p)
                    except OSError:
                        continue
                    entries.append((st.st_mtime, st.st_size, p))
                    total += st.st_size
            if total <= self.cache_bytes:
                return
            entries.sort()
            # always keep the newest entry so a frame larger than the budget can still be served
            for _mtime, size, p in entries[:-1]:
                if total <= self.cache_bytes:
                    break
                try:
                    os.unlink(p)
                    total -= size
                except OSError:
                    pass

    def cache_size(self) -> int:
        return sum(
            os.path.getsize(os.path.join(root, n)) for root, _d, files in os.walk(self.cache_root) for n in files
        )

    def forget(self, file_id: str) -> None:
        shutil.rmtree(self.cache_root / file_id, ignore_errors=True)
