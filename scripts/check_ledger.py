"""Ledger check: proves the record survives a crash.

Run from the project root:  python -m scripts.check_ledger
It runs in a scratch database and starts a separate program that records an intent and then DIES without finishing,
and checks that the ledger still remembers it. Touches only the `ledger` schema.
"""
import os
import subprocess
import sys
from pathlib import Path

from app.scratch_db import use_scratch_database

use_scratch_database()  # never touch the real contracts, approvals or ledger

from app.ledger.db import reset_ledger
from app.ledger.store import Ledger, LedgerError

ROOT = Path(__file__).resolve().parent.parent
CRASH = (
    "import os\n"
    "from app.ledger.store import Ledger\n"
    "l = Ledger()\n"
    "l.start_run('charge a customer', run_id='crash-demo')\n"
    "l.record_intent('crash-demo', 'payments.charge', {'amount': '2500'})\n"
    "os._exit(1)  # the program dies here, before the charge is confirmed\n"
)


def main() -> int:
    reset_ledger()
    ok = True

    def report(name: str, passed: bool, detail: str = "") -> None:
        nonlocal ok
        ok = ok and passed
        print(f"{'PASS' if passed else 'FAIL'}  {name}" + (f": {detail}" if detail else ""))

    proc = subprocess.run([sys.executable, "-c", CRASH], cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)})
    report("a separate program recorded an intent and crashed", proc.returncode == 1)

    ledger = Ledger()
    unfinished = [r.run_id for r in ledger.unfinished_runs()]
    report("the crashed run is found as unfinished", unfinished == ["crash-demo"], str(unfinished))
    unresolved = ledger.unresolved_effects("crash-demo")
    report("its half-finished action is still on record",
           len(unresolved) == 1 and unresolved[0].status == "intended",
           f"{unresolved[0].operation} is '{unresolved[0].status}'" if unresolved else "nothing found")

    effect = unresolved[0]
    ledger.mark_succeeded(effect.effect_id, {"charge_id": "ch_demo"})
    try:
        ledger.mark_failed(effect.effect_id, "oops")
        report("an impossible status change is refused", False)
    except LedgerError:
        report("an impossible status change is refused", True)

    ledger.mark_undone(effect.effect_id, {"refund_id": "re_demo"})
    ledger.set_run_status("crash-demo", "recovered")
    types = [e.type for e in ledger.events_for_run("crash-demo")]
    report("the history shows every step in order",
           types == ["run_started", "intent", "succeeded", "undone", "run_status"], " > ".join(types))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
