"""Keeps one recovery worker process running, and starts a new one whenever it dies.
This is what makes 'kill the worker' a harmless demo: the replacement resumes the job."""
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent


class WorkerSupervisor:
    def __init__(self, command: list[str] | None = None, *, restart_delay: float = 2.0, cwd: Path = ROOT):
        self.command = command or [sys.executable, "-m", "app.worker", "--poll", "2"]
        self.restart_delay = restart_delay
        self.cwd = cwd
        self.restarts = 0
        self.last_exit_code: int | None = None
        self.last_exit_at: float | None = None
        self._process: subprocess.Popen | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        first = True
        while not self._stop.is_set():
            if not first:
                self.restarts += 1
            first = False
            self._process = subprocess.Popen(self.command, cwd=self.cwd, stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL)
            code = self._process.wait()
            self.last_exit_code, self.last_exit_at = code, time.time()
            if self._stop.wait(self.restart_delay):
                break

    def status(self) -> dict:
        process = self._process
        return {"supervised": True, "running": bool(process and process.poll() is None),
                "pid": process.pid if process and process.poll() is None else None,
                "restarts": self.restarts, "last_exit_code": self.last_exit_code}

    def stop(self) -> None:
        self._stop.set()
        process = self._process
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
