"""Run the recovery worker:  python -m app.worker   (add --once to check a single time and exit)"""
import argparse
import signal
import sys
import threading

from app.ledger.db import init_ledger
from app.world import faults
from app.worker.worker import Worker


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.worker")
    ap.add_argument("--once", action="store_true", help="check once, then exit")
    ap.add_argument("--poll", type=float, default=2.0, help="seconds between checks")
    ap.add_argument("--stale-after", type=float, default=120.0,
                    help="seconds of silence before a still-'running' run is treated as abandoned")
    ap.add_argument("--max-attempts", type=int, default=3)
    args = ap.parse_args(argv)

    for armed in faults.arm_from_env():
        print(f"[worker] fault armed for testing: {armed}", flush=True)
    init_ledger()
    faults.enable_persistent("worker")  # honour faults armed from the dashboard, including hard crashes
    worker = Worker(poll_interval=args.poll, stale_after=args.stale_after, max_attempts=args.max_attempts,
                    log=lambda m: print(m, flush=True))
    if args.once:
        worker.run_once()
        return 0
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    worker.run_forever(stop)
    return 0


if __name__ == "__main__":
    sys.exit(main())
