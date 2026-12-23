"""Print the recovery report for a run, checked fresh against the real systems.

  python -m scripts.show_report --latest
  python -m scripts.show_report RUN_ID
  python -m scripts.show_report RUN_ID --json
  python -m scripts.show_report --list
"""
import argparse
import json
import sys

from app.engine.report import build_report, render_text
from app.engine.verify import Verifier
from app.ledger.store import Ledger, LedgerError
from app.world.registry import run_operation


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run_id", nargs="?")
    ap.add_argument("--latest", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    ledger = Ledger()
    if args.list:
        for r in ledger.list_runs():
            print(f"{r.run_id:20} {r.status:12} {r.task}")
        return 0
    run_id = args.run_id
    if args.latest:
        runs = ledger.list_runs(1)
        run_id = runs[0].run_id if runs else None
    if not run_id:
        print("Give a run id, or use --latest or --list")
        return 1
    try:
        verification = Verifier(ledger, run_operation).verify_run(run_id)
    except LedgerError as exc:
        print(f"Error: {exc}")
        return 1
    report = build_report(ledger, run_id, verification)
    print(json.dumps(report, indent=2, default=str) if args.json else render_text(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
