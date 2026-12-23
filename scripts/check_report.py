"""Report check: a failed order is recovered, and the report is checked against the real systems.

Run from the project root:  python -m scripts.check_report
Uses a scratch database and your real GitHub sandbox repository (one issue is opened and closed).
Then it secretly changes the real data, and shows that a fresh check catches the disagreement.
"""
from app.scratch_db import use_scratch_database

use_scratch_database()

import sys
from pathlib import Path

from app.contracts.models import load_contract
from app.contracts.store import ContractStore, reset_registry
from app.engine.recovery import RecoveryEngine
from app.engine.report import render_text
from app.engine.verify import Verifier
from app.gateway.gateway import Gateway
from app.ledger.db import reset_ledger
from app.ledger.store import Ledger
from app.sandbox.runner import apply_results, run_sandbox
from app.world import faults
from app.world.db import connect, reset_world
from app.world.registry import run_operation

ROOT = Path(__file__).resolve().parent.parent / "app" / "contracts"
ORDER = "rpt-1"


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

    gateway.execute(run, "inventory.reserve", {"sku": "WIDGET-1", "qty": "2", "order_ref": ORDER})
    gateway.execute(run, "payments.charge", {"order_ref": ORDER, "amount": "2500"})
    gateway.execute(run, "github.create_issue",
                    {"title": "Fulfil order", "body": "Please ship", "marker": f"order-{ORDER}"})
    faults.arm("email.send", "fail_before")
    gateway.execute(run, "email.send", {"order_ref": ORDER, "to": "a@b.c", "subject": "Thanks"},
                    approved_by="check script")

    rec = engine.recover(run)
    print("\n" + render_text(rec.document) + "\n")
    report("recovery finished", rec.status == "recovered")
    report("the report says every action was verified", rec.document["fully_recovered"] and rec.document["consistent"],
           f"{len(rec.document['effects'])} actions")
    report("the report matches the real systems",
           run_operation("inventory.get_stock", {"sku": "WIDGET-1"})["available"] == 50
           and run_operation("payments.get_charge", {"order_ref": ORDER})["status"] == "refunded"
           and run_operation("github.find_issue_by_marker", {"marker": f"order-{ORDER}"})["state"] == "closed"
           and run_operation("email.get_status", {"order_ref": ORDER})["exists"] is False)

    print("Now secretly un-refunding the payment behind the system's back ...")
    with connect() as conn:
        conn.execute("UPDATE world.charges SET status='succeeded', refunded_amount=0")
    fresh = Verifier(ledger, run_operation).verify_run(run)
    report("a fresh check catches the disagreement", not fresh.consistent,
           fresh.mismatches[0].summary[:110] if fresh.mismatches else "")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
