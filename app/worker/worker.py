"""The recovery worker: finds runs that need recovery and finishes them, even after a crash.

Safe to start, stop, kill and restart at any moment: all of its state lives in the ledger,
and recovery itself is repeatable (it never undoes something twice). Several workers may run
at once; a lock lets only one of them recover a given run.
"""
import threading
import time
from typing import Callable

from app.engine.recovery import RecoveryBusy, RecoveryEngine
from app.ledger.store import Ledger


class Worker:
    def __init__(self, ledger: Ledger | None = None, engine: RecoveryEngine | None = None, *,
                 poll_interval: float = 2.0, stale_after: float = 120.0, max_attempts: int = 3,
                 log: Callable[[str], None] = print):
        self.ledger = ledger or Ledger()
        self.engine = engine or RecoveryEngine(self.ledger)
        self.poll_interval = poll_interval
        self.stale_after = stale_after
        self.max_attempts = max_attempts
        self.log = log

    def run_once(self) -> list[dict]:
        results = []
        for run in self.ledger.runs_needing_recovery(self.stale_after):
            try:
                report = self.engine.recover(run.run_id, override=self.ledger.overrides_for_run(run.run_id))
            except RecoveryBusy:
                continue  # another worker has it
            except Exception as exc:  # never let one bad run stop the worker
                message = f"{type(exc).__name__}: {exc}"
                self.ledger.record_event(run.run_id, "worker_error", {"error": message})
                errors = sum(1 for e in self.ledger.events_for_run(run.run_id) if e.type == "worker_error")
                if errors >= self.max_attempts:
                    self.ledger.set_run_status(run.run_id, "needs_human")
                    self.ledger.record_event(run.run_id, "gave_up", {"after_errors": errors})
                self.log(f"[worker] run {run.run_id}: error ({errors}/{self.max_attempts}): {message}")
                results.append({"run_id": run.run_id, "status": "error", "error": message})
                continue
            self.log(f"[worker] run {run.run_id}: {report.status} (undone {len(report.undone)}, "
                     f"conflicts {len(report.conflicts)}, failed {len(report.failed)})")
            results.append({"run_id": run.run_id, "status": report.status, "report": report})
        return results

    def run_forever(self, stop: threading.Event) -> None:
        self.log(f"[worker] started (checking every {self.poll_interval}s)")
        while not stop.is_set():
            self.run_once()
            stop.wait(self.poll_interval)
        self.log("[worker] stopped")
