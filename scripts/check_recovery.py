"""Recovery check: runs a real order that fails at the last step, then recovers it.

Run from the project root:  python -m scripts.check_recovery
Uses a scratch database for contracts and the ledger, and your real GitHub sandbox repository
(one issue is opened and then closed by the recovery).
"""
from app.scratch_db import use_scratch_database

use_scratch_database()

import json
import sys
from pathlib import Path

from app.contracts.models import load_contract
from app.contracts.store import ContractStore, reset_registry
from app.engine.recovery import RecoveryEngine
from app.gateway.gateway import Gateway
from app.ledger.db import reset_ledger
from app.ledger.store import Ledger
from app.sandbox.runner import apply_results, run_sandbox
from app.world import faults
from app.world.db import reset_world
from app.world.registry import run_operation

ROOT = Path(__file__).resolve().parent.parent / "app" / "contracts"
ORDER = "chk-1"


def main() -> int:
    reset_world(); reset_ledger(); reset_registry()
    store, ledger = ContractStore(), Ledger()
    print("Preparing contracts (sandbox tests, then approval) ...")
    for name in ("reference/inventory_reserve", "examples/payments_charge",
                 "examples/github_create_issue", "examples/email_send"):
        contract = load_contract((ROOT / f"{name}.json").read_text())
        checked = apply_results(contract, run_sandbox(contract))
        assert checked.state.value == "validated", f"{contract.id} failed its sandbox tests"
        store.save(checked)
        store.approve(contract.id, "check script")
    reset_world()

    gateway, engine = Gateway(store, ledger), RecoveryEngine(ledger)
    run = ledger.start_run("order that fails at the last step")
    ok = True

    def report(name: str, passed: bool, detail: str = "") -> None:
        nonlocal ok
        ok = ok and passed
        print(f"{'PASS' if passed else 'FAIL'}  {name}" + (f": {detail}" if detail else ""))

    steps = [
        ("inventory.reserve", {"sku": "WIDGET-1", "qty": "2", "order_ref": ORDER}, None),
        ("payments.charge", {"order_ref": ORDER, "amount": "2500"}, None),
        ("github.create_issue", {"title": "Fulfil order", "body": "Please ship", "marker": f"order-{ORDER}"}, None),
    ]
    for op, inputs, approver in steps:
        r = gateway.execute(run, op, inputs, approved_by=approver)
        report(f"order step {op}", r.status == "done", r.reason)
    faults.arm("email.send", "fail_before")
    r = gateway.execute(run, "email.send", {"order_ref": ORDER, "to": "a@b.c", "subject": "Thanks"},
                        approved_by="check script")
    report("the final step (email) fails", r.status == "failed", r.reason)
    report("before recovery: stock reduced and money taken",
           run_operation("inventory.get_stock", {"sku": "WIDGET-1"})["available"] == 48
           and run_operation("payments.get_charge", {"order_ref": ORDER})["status"] == "succeeded")

    rec = engine.recover(run)
    report("recovery finished", rec.status == "recovered", f"undone: {[u['operation'] for u in rec.undone]}")
    report("stock restored", run_operation("inventory.get_stock", {"sku": "WIDGET-1"})["available"] == 50)
    report("payment refunded", run_operation("payments.get_charge", {"order_ref": ORDER})["status"] == "refunded")
    found = run_operation("github.find_issue_by_marker", {"marker": f"order-{ORDER}"})
    report("GitHub issue closed", found["state"] == "closed")
    report("no email was sent", run_operation("email.get_status", {"order_ref": ORDER})["exists"] is False)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
