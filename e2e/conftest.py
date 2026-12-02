"""Fixtures of the end-to-end tests: the stack under test and the rendered clips.

The stack is chosen by the environment:

  PANDORA_E2E_IMAGE=<image>   run that Docker image (data dir bind-mounted); the default in CI
  PANDORA_E2E_URL=<base url>  use a server that is already running (PANDORA_E2E_TOKEN = its token);
                              restart and cache tests are skipped — they need control of the process
  neither                     start `python -m pandora_server` from this checkout with the engine
                              from engine/build and the UI bundle from ui/dist
"""

from __future__ import annotations

import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "e2e"))

import render  # noqa: E402

TOKEN = "e2e-secret-token"
FRAME_CACHE_BYTES = 400_000  # small on purpose: the cache test needs evictions


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class Stack:
    """A running Pandora ToolBox and the means to kill and restart it."""

    kind = "external"

    def __init__(self, url: str, token: str | None, data_dir: Path | None = None) -> None:
        self.url, self.token, self.data_dir = url.rstrip("/"), token, data_dir

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    def client(self, timeout: float = 60.0) -> httpx.Client:
        return httpx.Client(base_url=f"{self.url}/api/v1", headers=self.headers, timeout=timeout)

    def wait_healthy(self, timeout: float = 90.0) -> dict:
        deadline = time.time() + timeout
        last: Exception | None = None
        while time.time() < deadline:
            try:
                r = httpx.get(f"{self.url}/healthz", timeout=3)
                if r.status_code == 200:
                    return dict(r.json())
            except httpx.HTTPError as exc:
                last = exc
            time.sleep(0.3)
        raise AssertionError(f"stack did not become healthy: {last}\n{self.logs()}")

    can_restart = False

    def kill(self) -> None:
        raise NotImplementedError

    def start(self) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        pass

    def logs(self) -> str:
        return ""


class ProcessStack(Stack):
    kind = "process"
    can_restart = True

    def __init__(self, data_dir: Path, log: Path) -> None:
        self.port = _free_port()
        super().__init__(f"http://127.0.0.1:{self.port}", TOKEN, data_dir)
        self.log = log
        self.proc: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        engine = os.environ.get("PANDORA_ENGINE_BIN") or str(ROOT / "engine/build/pandora-engine")
        ui = ROOT / "ui/dist"
        if not os.access(engine, os.X_OK):
            pytest.skip(f"no engine binary at {engine} (build engine/ or set PANDORA_ENGINE_BIN)")
        env = {
            **os.environ,
            "PANDORA_DATA_DIR": str(self.data_dir),
            "PANDORA_API_TOKEN": TOKEN,
            "PANDORA_ENGINE_BIN": engine,
            "PANDORA_PORT": str(self.port),
            "PANDORA_HOST": "127.0.0.1",
            "PANDORA_FRAME_CACHE_BYTES": str(FRAME_CACHE_BYTES),
            "PANDORA_CHECKPOINT_FRAMES": "25",
            "PANDORA_GIT_SHA": "e2e-process",
            "PANDORA_CONTRACTS_DIR": str(ROOT / "contracts"),
        }
        if ui.is_dir():
            env["PANDORA_UI_DIR"] = str(ui)
        with open(self.log, "ab") as log:
            self.proc = subprocess.Popen(
                [sys.executable, "-m", "pandora_server"], cwd=ROOT / "server", env=env, stdout=log, stderr=log
            )

    def kill(self) -> None:
        assert self.proc is not None
        self.proc.send_signal(signal.SIGKILL)
        self.proc.wait()

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def logs(self) -> str:
        return self.log.read_text(errors="replace")[-6000:] if self.log.exists() else ""


class DockerStack(Stack):
    kind = "docker"
    can_restart = True

    def __init__(self, image: str, data_dir: Path) -> None:
        self.port = _free_port()
        super().__init__(f"http://127.0.0.1:{self.port}", TOKEN, data_dir)
        self.image = image
        self.name = f"pandora-e2e-{os.getpid()}"

    def _docker(self, *args: str, check: bool = True) -> str:
        out = subprocess.run(["docker", *args], capture_output=True, text=True)
        if check and out.returncode != 0:
            raise AssertionError(f"docker {' '.join(args)} failed: {out.stderr.strip()}")
        return out.stdout.strip()

    def start(self) -> None:
        if self._docker("ps", "-aq", "--filter", f"name=^{self.name}$"):
            self._docker("start", self.name)
            return
        self._docker(
            "run", "-d", "--name", self.name, "--init",
            "-p", f"127.0.0.1:{self.port}:8080",
            "-v", f"{self.data_dir}:/data",
            "-e", f"PANDORA_API_TOKEN={TOKEN}",
            "-e", f"PANDORA_FRAME_CACHE_BYTES={FRAME_CACHE_BYTES}",
            "-e", "PANDORA_CHECKPOINT_FRAMES=25",
            self.image,
        )  # fmt: skip

    def kill(self) -> None:
        self._docker("kill", "--signal", "KILL", self.name)
        self._docker("wait", self.name, check=False)

    def stop(self) -> None:
        self._docker("rm", "-f", self.name, check=False)
        # files on the bind mount belong to the container's user: remove them from inside
        subprocess.run(
            ["docker", "run", "--rm", "--user", "0", "--entrypoint", "sh", "-v", f"{self.data_dir}:/data", self.image,
             "-c", "rm -rf /data/* /data/.[!.]* 2>/dev/null; true"],
            capture_output=True,
        )  # fmt: skip

    def logs(self) -> str:
        out = subprocess.run(["docker", "logs", "--tail", "200", self.name], capture_output=True, text=True)
        return (out.stdout + out.stderr)[-6000:]


@pytest.fixture(scope="session")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Stack]:
    url, image = os.environ.get("PANDORA_E2E_URL"), os.environ.get("PANDORA_E2E_IMAGE")
    if url:
        s = Stack(url, os.environ.get("PANDORA_E2E_TOKEN") or None)
        s.wait_healthy(30)
        yield s
        return
    data = tmp_path_factory.mktemp("data")
    data.chmod(0o755)
    if image:
        if shutil.which("docker") is None:
            pytest.skip("PANDORA_E2E_IMAGE is set but docker is not available")
        s = DockerStack(image, data)
    else:
        s = ProcessStack(data, tmp_path_factory.mktemp("log") / "server.log")
    s.start()
    try:
        s.wait_healthy()
        yield s
    finally:
        s.stop()


@pytest.fixture(scope="session")
def clips(tmp_path_factory: pytest.TempPathFactory) -> dict[str, render.Clip]:
    """The CI-sized clips: 60 frames each, a 360° walk and a hand-held pinhole shot."""
    out = tmp_path_factory.mktemp("clips")
    return {
        "equirect_360": render.render_clip(out, "equirect_360", 640, 320, frames=60, fps=15, name="pano"),
        "pinhole": render.render_clip(out, "pinhole", 640, 480, frames=60, fps=15, name="flat"),
    }


@pytest.fixture(scope="session")
def long_clip(tmp_path_factory: pytest.TempPathFactory) -> render.Clip:
    """Long enough that the stack can be killed in the middle of tracking."""
    return render.render_clip(
        tmp_path_factory.mktemp("long"), "equirect_360", 960, 480, frames=220, fps=25, length=5.0, name="long"
    )
