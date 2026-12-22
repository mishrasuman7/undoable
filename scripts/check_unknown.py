"""Unknown-outcome check: two responses are lost, then recovery works out what really happened.

Run from the project root:  python -m scripts.check_unknown
Uses a scratch database and your real GitHub sandbox repository (one issue is opened, found and closed).
GitHub can take a second or two to show a new issue, so this check may pause while it waits.
"""
from app.scratch_db import use_scratch_database

use_scratch_database()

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
from app.world.db import connect, reset_world
from app.world.registry import run_operation

ROOT = Path(__file__).resolve().parent.parent / "app" / "contracts"
ORDER = "unk-1"


def main() -> int:
    reset_world(); reset_ledger(); reset_registry()
    store, ledger = ContractStore(), Ledger()
    print("Preparing contracts (sandbox tests, then approval) ...")
    for name in ("reference/inventory_reserve", "examples/payments_charge", "examples/github_create_issue"):
        contract = load_contract((ROOT / f"{name}.json").read_text())
        checked = apply_results(contract, run_sandbox(contract))
        assert checked.state.value == "validated", f"{contract.id} failed its sandbox tests"
        store.save(checked)
        store.approve(contract.id, "check script")
    reset_world()

    gateway, engine = Gateway(store, ledger), RecoveryEngine(ledger)
    run = ledger.start_run("order where two responses are lost")
    ok = True

    def report(name: str, passed: bool, detail: str = "") -> None:
        nonlocal ok
        ok = ok and passed
        print(f"{'PASS' if passed else 'FAIL'}  {name}" + (f": {detail}" if detail else ""))

    r = gateway.execute(run, "inventory.reserve", {"sku": "WIDGET-1", "qty": "2", "order_ref": ORDER})
    report("stock reserved", r.status == "done")
    faults.arm("payments.charge", "lose_response")
    r = gateway.execute(run, "payments.charge", {"order_ref": ORDER, "amount": "2500"})
    report("charge response lost: outcome unknown", r.status == "unknown")
    faults.arm("github.create_issue", "lose_response")
    r = gateway.execute(run, "github.create_issue",
                        {"title": "Fulfil order", "body": "Please ship", "marker": f"order-{ORDER}"})
    report("issue response lost: outcome unknown", r.status == "unknown")
    with connect() as conn:
        charges = conn.execute("SELECT count(*) AS n FROM world.charges").fetchone()["n"]
    report("the money really was taken, exactly once", charges == 1)

    print("Recovering (this may wait a moment for GitHub) ...")
    rec = engine.recover(run)
    for item in rec.resolved:
        print(f"      settled {item['operation']}: {item['outcome']} ({item.get('method', '')}, {item['checks']} check(s))")
    report("recovery finished", rec.status == "recovered", f"undone: {[u['operation'] for u in rec.undone]}")
    with connect() as conn:
        charges = conn.execute("SELECT count(*) AS n FROM world.charges").fetchone()["n"]
    report("still exactly one charge, never a second", charges == 1)
    report("payment refunded", run_operation("payments.get_charge", {"order_ref": ORDER})["status"] == "refunded")
    report("stock restored", run_operation("inventory.get_stock", {"sku": "WIDGET-1"})["available"] == 50)
    found = run_operation("github.find_issue_by_marker", {"marker": f"order-{ORDER}"})
    report("GitHub issue found and closed", found["exists"] and found["state"] == "closed")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
