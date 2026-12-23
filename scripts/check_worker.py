"""Worker check: a recovery worker is killed in the middle of its work, and a new one finishes the job.

Run from the project root:  python -m scripts.check_worker
Uses a scratch database. Starts real separate worker processes and makes the first one die
(like kill -9) right after it has issued a refund but before it could write that down.
"""
from app.scratch_db import use_scratch_database

use_scratch_database()

import os
import subprocess
import sys
from pathlib import Path

from app.contracts.models import load_contract
from app.contracts.store import ContractStore, reset_registry
from app.gateway.gateway import Gateway
from app.ledger.db import reset_ledger
from app.ledger.store import Ledger
from app.sandbox.runner import apply_results, run_sandbox
from app.world.db import reset_world
from app.world.registry import run_operation

ROOT = Path(__file__).resolve().parent.parent
ORDER = "wrk-1"


def start_worker(fault: str | None = None) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    env.pop("UNDOABLE_FAULTS", None)
    if fault:
        env["UNDOABLE_FAULTS"] = fault
    return subprocess.run([sys.executable, "-m", "app.worker", "--once"], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=120)


def main() -> int:
    reset_world(); reset_ledger(); reset_registry()
    store, ledger = ContractStore(), Ledger()
    print("Preparing contracts (sandbox tests, then approval) ...")
    for name in ("reference/inventory_reserve", "examples/payments_charge"):
        contract = load_contract((ROOT / "app" / "contracts" / f"{name}.json").read_text())
        checked = apply_results(contract, run_sandbox(contract))
        assert checked.state.value == "validated", f"{contract.id} failed its sandbox tests"
        store.save(checked)
        store.approve(contract.id, "check script")
    reset_world()

    gateway = Gateway(store, ledger)
    run = ledger.start_run("order that failed")
    gateway.execute(run, "inventory.reserve", {"sku": "WIDGET-1", "qty": "2", "order_ref": ORDER})
    gateway.execute(run, "payments.charge", {"order_ref": ORDER, "amount": "2500"})
    ledger.set_run_status(run, "failed")
    ok = True

    def report(name: str, passed: bool, detail: str = "") -> None:
        nonlocal ok
        ok = ok and passed
        print(f"{'PASS' if passed else 'FAIL'}  {name}" + (f": {detail}" if detail else ""))

    print("Starting worker 1 and killing it right after the refund ...")
    first = start_worker("payments.refund=crash_after")
    report("worker 1 died in the middle of its work", first.returncode == 137, f"exit code {first.returncode}")
    charge = run_operation("payments.get_charge", {"order_ref": ORDER})
    report("the refund had already happened, but was never written down",
           charge["status"] == "refunded" and ledger.effects_to_undo(run) != [])
    report("the run is marked as interrupted", ledger.get_run(run).status == "recovering")

    print("Starting worker 2 ...")
    second = start_worker()
    report("worker 2 finished the job", second.returncode == 0 and ledger.get_run(run).status == "recovered")
    charge = run_operation("payments.get_charge", {"order_ref": ORDER})
    report("the customer was refunded exactly once", charge["refunded_amount"] == 2500, f"refunded {charge['refunded_amount']}")
    report("stock restored", run_operation("inventory.get_stock", {"sku": "WIDGET-1"})["available"] == 50)
    report("worker 2 noticed the refund was already done",
           "already_recovered" in [e.type for e in ledger.events_for_run(run)])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
