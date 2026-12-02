"""FfmpegFrameSource against real ffmpeg/ffprobe on a tiny generated clip."""

from __future__ import annotations

import shutil

import cv2
import numpy as np
import pytest

from pandora_server.adapters.ffmpeg import FfmpegFrameSource, VideoProbeError
from pandora_server.adapters.volume import VolumeBlobStore
from pandora_server.domain.entities import VideoInfo


@pytest.fixture
def source(tmp_path, clips):  # type: ignore[no-untyped-def]
    blobs = VolumeBlobStore(tmp_path / "data")
    for name, clip in clips.items():
        dest = blobs.path(f"videos/{name}/source.mp4")
        dest.parent.mkdir(parents=True)
        shutil.copy(clip["path"], dest)
    return FfmpegFrameSource(blobs, cache_bytes=10_000_000), blobs


def best_match(image: np.ndarray, references: list[np.ndarray]) -> int:
    diffs = [float(np.mean(np.abs(image.astype(np.float32) - ref.astype(np.float32)))) for ref in references]
    return int(np.argmin(diffs))


def test_probe(source, clips) -> None:  # type: ignore[no-untyped-def]
    src, blobs = source
    assert src.probe("videos/pano/source.mp4") == VideoInfo(640, 320, 12.0, 40)
    assert src.probe("videos/flat/source.mp4") == VideoInfo(480, 360, 10.0, 30)
    blobs.write_bytes("videos/junk/source.bin", b"this is not a video" * 100)
    with pytest.raises(VideoProbeError):
        src.probe("videos/junk/source.bin")


def test_streaming_decode_yields_every_frame_in_order_with_thumbnails(source, clips) -> None:  # type: ignore[no-untyped-def]
    src, _ = source
    clip = clips["pano"]
    info = src.probe("videos/pano/source.mp4")
    assert src.tracking_size(info) == (640, 320)
    frames = list(src.decode("videos/pano/source.mp4", info))
    assert [f.index for f in frames] == list(range(40))
    for f in (frames[0], frames[17], frames[39]):
        assert f.gray.shape == (320, 640) and f.gray.dtype == np.uint8
        assert best_match(f.gray, clip["images"]) == f.index
        assert float(np.mean(np.abs(f.gray.astype(float) - clip["images"][f.index]))) < 6.0
        thumb = cv2.imdecode(np.frombuffer(f.thumbnail_jpeg, np.uint8), cv2.IMREAD_COLOR)
        assert thumb.shape == (160, 320, 3)
        small = cv2.resize(clip["images"][f.index], (320, 160), interpolation=cv2.INTER_AREA)
        assert float(np.mean(np.abs(thumb[:, :, 1].astype(float) - small))) < 8.0

    # resume: decoding from the middle starts at exactly that frame; old thumbnails are not re-encoded
    tail = list(src.decode("videos/pano/source.mp4", info, start_index=23, thumbnails_from=30))
    assert [f.index for f in tail] == list(range(23, 40))
    assert best_match(tail[0].gray, clip["images"]) == 23 and best_match(tail[-1].gray, clip["images"]) == 39
    assert tail[0].thumbnail_jpeg is None and tail[6].thumbnail_jpeg is None and tail[7].thumbnail_jpeg is not None


def test_decode_downscales_for_tracking(source, clips) -> None:  # type: ignore[no-untyped-def]
    _, blobs = source
    src = FfmpegFrameSource(blobs, track_max_width=320, thumb_width=100)
    info = src.probe("videos/pano/source.mp4")
    assert src.tracking_size(info) == (320, 160)
    first = next(iter(src.decode("videos/pano/source.mp4", info)))
    assert first.gray.shape == (160, 320)
    reference = cv2.resize(clips["pano"]["images"][0], (320, 160), interpolation=cv2.INTER_AREA)
    assert float(np.mean(np.abs(first.gray.astype(float) - reference))) < 5.0
    assert cv2.imdecode(np.frombuffer(first.thumbnail_jpeg, np.uint8), cv2.IMREAD_COLOR).shape == (50, 100, 3)


def test_decode_of_garbage_raises(source) -> None:  # type: ignore[no-untyped-def]
    src, blobs = source
    blobs.write_bytes("videos/junk/source.bin", b"junk" * 1000)
    with pytest.raises(RuntimeError, match="could not decode"):
        list(src.decode("videos/junk/source.bin", VideoInfo(64, 32, 10.0, 5)))


@pytest.mark.parametrize("name", ["pano", "flat"])
def test_frames_on_demand_are_full_resolution_and_frame_accurate(source, clips, name) -> None:  # type: ignore[no-untyped-def]
    src, _ = source
    clip = clips[name]
    w, h = clip["size"]
    # GOP is 12 with B-frames: probe around keyframes and at both ends
    for index in (0, 1, 11, 12, 13, 22, clip["n"] - 2, clip["n"] - 1):
        jpeg = src.get_frame(name, f"videos/{name}/source.mp4", index, float(clip["fps"]))
        assert jpeg[:2] == b"\xff\xd8"
        image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_GRAYSCALE)
        assert image.shape == (h, w)
        assert best_match(image, clip["images"]) == index
    with pytest.raises(LookupError):
        src.get_frame(name, f"videos/{name}/source.mp4", 10_000, float(clip["fps"]))


def test_frame_cache_is_a_size_bounded_lru(source, clips) -> None:  # type: ignore[no-untyped-def]
    _, blobs = source
    key = "videos/pano/source.mp4"
    probe = FfmpegFrameSource(blobs)
    one = len(probe.get_frame("pano", key, 0, 12.0))
    probe.forget("pano")
    assert probe.cache_size() == 0

    src = FfmpegFrameSource(blobs, cache_bytes=int(one * 3.5))
    import os
    import time

    for i in range(3):
        src.get_frame("pano", key, i, 12.0)
        os.utime(src._cache_path("pano", i), (time.time() - 100 + i, time.time() - 100 + i))  # distinct ages
    assert sorted(p.name for p in (src.cache_root / "pano").iterdir()) == ["0.jpg", "1.jpg", "2.jpg"]

    cached = src.get_frame("pano", key, 0, 12.0)  # a hit: served from the cache and marked as recently used
    src.ffmpeg = "/nonexistent/ffmpeg"
    assert src.get_frame("pano", key, 0, 12.0) == cached  # no decoder needed for cached frames
    src.ffmpeg = "ffmpeg"

    src.get_frame("pano", key, 3, 12.0)
    src.get_frame("pano", key, 4, 12.0)
    names = sorted(p.name for p in (src.cache_root / "pano").iterdir())
    assert src.cache_size() <= int(one * 3.5)
    assert "4.jpg" in names and "0.jpg" in names  # most recent and recently-used entries stay
    assert "1.jpg" not in names  # least recently used entries are evicted first
    src.forget("pano")
    assert src.cache_size() == 0
