"""Runs slow work (a scenario, an order) in the background so a web request returns at once.
Only one job runs at a time: scenarios arm faults, and two at once would steal each other's."""
import threading
import time
import uuid
from collections import defaultdict, deque
from typing import Callable


class JobBusy(Exception):
    pass


class Jobs:
    def __init__(self):
        self._jobs: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._running: str | None = None

    def submit(self, kind: str, fn: Callable[[], dict]) -> dict:
        with self._lock:
            if self._running and self._jobs[self._running]["status"] == "running":
                raise JobBusy(f"another job is still running ({self._jobs[self._running]['kind']})")
            job = {"id": uuid.uuid4().hex[:10], "kind": kind, "status": "running", "result": None, "error": None,
                   "started_at": time.time(), "finished_at": None}
            self._jobs[job["id"]] = job
            self._running = job["id"]
            if len(self._jobs) > 50:  # keep memory bounded
                for old in sorted(self._jobs.values(), key=lambda j: j["started_at"])[:10]:
                    if old["status"] != "running":
                        self._jobs.pop(old["id"], None)
        threading.Thread(target=self._run, args=(job, fn), daemon=True).start()
        return dict(job)

    def _run(self, job: dict, fn: Callable[[], dict]) -> None:
        try:
            job["result"] = fn()
            job["status"] = "done"
        except Exception as exc:
            job["error"] = f"{type(exc).__name__}: {exc}"
            job["status"] = "error"
        finally:
            job["finished_at"] = time.time()

    def get(self, job_id: str) -> dict | None:
        job = self._jobs.get(job_id)
        return dict(job) if job else None

    def busy(self) -> bool:
        return bool(self._running and self._jobs[self._running]["status"] == "running")


class RateLimiter:
    """At most `calls` requests per `window` seconds for each client."""

    def __init__(self, calls: int = 60, window: float = 600):
        self.calls, self.window = calls, window
        self._hits: dict[str, deque] = defaultdict(deque)

    def allow(self, who: str) -> bool:
        now = time.time()
        hits = self._hits[who]
        while hits and hits[0] < now - self.window:
            hits.popleft()
        if len(hits) >= self.calls:
            return False
        hits.append(now)
        return True
