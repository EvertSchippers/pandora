from __future__ import annotations

from pathlib import Path

import pytest

from pandora_server.adapters.memory import (
    FakeClock,
    FakeFrameSource,
    FakeSolver,
    FakeTracker,
    InMemoryBlobStore,
    InMemoryJobQueue,
    InMemoryRepository,
)
from pandora_server.api.deps import Container
from pandora_server.app.context import AppContext, AppSettings
from pandora_server.main import assemble
from tests import synth

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = REPO_ROOT / "contracts"


def make_fake_container(**overrides: object) -> Container:
    blobs = InMemoryBlobStore()
    ctx = AppContext(
        repo=InMemoryRepository(),
        blobs=blobs,
        frames=FakeFrameSource(),
        tracker=FakeTracker(),
        solver=FakeSolver(blobs=blobs),
        queue=InMemoryJobQueue(),
        clock=FakeClock(step=0.01),
        settings=AppSettings(progress_interval_s=0.05, sse_poll_s=0.01, checkpoint_frames=4, resume_overlap_frames=2),
    )
    for name, value in overrides.items():
        setattr(ctx, name, value)
    counter = iter(range(1, 1_000_000))
    ctx.id_factory = lambda: f"id{next(counter)}"
    return assemble(ctx)


@pytest.fixture
def container() -> Container:
    return make_fake_container()


def add_ready_video(c: Container, file_id: str = "vid", model: str = "equirect_360", **kw: object) -> None:
    """Create a video, upload fake content and run the processing job synchronously."""
    params = kw.pop("params", {})
    c.videos.create(file_id, model, params, str(kw.pop("motion_type", "stable_level")), str(kw.pop("velocity", "slow")))  # type: ignore[arg-type]
    key, writer = c.videos.begin_upload(file_id, "clip.mp4")
    writer.write(b"not really a video")
    writer.close()
    c.videos.complete_upload(file_id, key, "clip.mp4")
    c.runner.run_pending()


@pytest.fixture(scope="session")
def clips(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict]:
    """Tiny generated clips of a moving textured scene, with their ground truth."""
    root = tmp_path_factory.mktemp("clips")
    out = {}
    for name, model, (w, h), n, fps in (
        ("pano", "equirect_360", (640, 320), 40, 12),
        ("flat", "pinhole", (480, 360), 30, 10),
    ):
        poses = synth.trajectory(n, step=0.04)
        images = list(synth.frames(model, w, h, poses))
        path = root / f"{name}.mp4"
        synth.write_clip(path, iter(images), w, h, fps=fps)
        out[name] = {"path": path, "model": model, "size": (w, h), "n": n, "fps": fps, "poses": poses, "images": images}
    return out
