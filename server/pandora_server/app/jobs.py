"""Background job runner: one job at a time, persisted through the ``JobQueue`` port."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pandora_server.domain.entities import Job
from pandora_server.ports import JobQueue

log = logging.getLogger(__name__)


class JobCancelledError(Exception):
    """The job's subject was deleted; drop the job."""


class JobInterruptedError(Exception):
    """The server is shutting down; the job stays persisted and resumes on the next start."""


@dataclass
class JobContext:
    job: Job
    queue: JobQueue
    stopping: Callable[[], bool]

    @property
    def state(self) -> dict[str, Any]:
        return self.job.state

    def save(self) -> None:
        """Persist the checkpoint in ``job.state``."""
        self.queue.save_state(self.job.job_id, self.job.state)

    def check(self) -> None:
        """Raise when the job should stop."""
        if self.stopping():
            raise JobInterruptedError()
        if self.queue.is_cancelled(self.job.job_id):
            raise JobCancelledError()


Handler = Callable[[JobContext], None]


class JobRunner:
    def __init__(self, queue: JobQueue, handlers: dict[str, Handler]) -> None:
        self.queue = queue
        self.handlers = handlers
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def notify(self) -> None:
        self._wake.set()

    def run_one(self) -> bool:
        job = self.queue.claim_next()
        if job is None:
            return False
        ctx = JobContext(job, self.queue, self._stop.is_set)
        try:
            self.handlers[job.kind](ctx)
        except JobInterruptedError:
            log.info("job %s (%s %s) interrupted; it resumes on restart", job.job_id, job.kind, job.ref_id)
            return False
        except JobCancelledError:
            log.info("job %s (%s %s) cancelled", job.job_id, job.kind, job.ref_id)
            self.queue.finish(job.job_id, "cancelled")
        except Exception:
            log.exception("job %s (%s %s) failed", job.job_id, job.kind, job.ref_id)
            self.queue.finish(job.job_id, "failed")
        else:
            self.queue.finish(job.job_id, "done")
        return True

    def run_pending(self) -> int:
        """Run queued jobs synchronously until the queue is empty (used by tests)."""
        n = 0
        while self.run_one():
            n += 1
        return n

    def start(self) -> None:
        requeued = self.queue.requeue_running()
        if requeued:
            log.info("resuming %d interrupted job(s)", requeued)
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="pandora-jobs", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            if not self.run_one():
                self._wake.wait(timeout=1.0)
                self._wake.clear()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None
