"""Conflict check: a person changes things after the agent acts, and recovery refuses to overwrite them.

Run from the project root:  python -m scripts.check_conflicts
Uses a scratch database and your real GitHub sandbox repository
(one issue is opened, commented on as the 'person', then closed once you 'approve' it).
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
from app.world.db import reset_world
from app.world.registry import run_operation

ROOT = Path(__file__).resolve().parent.parent / "app" / "contracts"
ORDER = "cfl-1"


def main() -> int:
    reset_world(); reset_ledger(); reset_registry()
    store, ledger = ContractStore(), Ledger()
    print("Preparing contracts (sandbox tests, then approval) ...")
    for name in ("reference/customers_update_email", "examples/github_create_issue"):
        contract = load_contract((ROOT / f"{name}.json").read_text())
        checked = apply_results(contract, run_sandbox(contract))
        assert checked.state.value == "validated", f"{contract.id} failed its sandbox tests"
        store.save(checked)
        store.approve(contract.id, "check script")
    reset_world()

    gateway, engine = Gateway(store, ledger), RecoveryEngine(ledger)
    run = ledger.start_run("agent work that a person then touches")
    ok = True

    def report(name: str, passed: bool, detail: str = "") -> None:
        nonlocal ok
        ok = ok and passed
        print(f"{'PASS' if passed else 'FAIL'}  {name}" + (f": {detail}" if detail else ""))

    gateway.execute(run, "customers.update_email", {"customer_id": "cust-1", "new_email": "agent@example.com"})
    r = gateway.execute(run, "github.create_issue",
                        {"title": "Review the new address", "body": "Please check", "marker": f"order-{ORDER}"})
    issue = r.result["issue_number"]
    report("the agent changed an email and opened an issue", r.status == "done")

    run_operation("github.add_comment", {"issue_number": str(issue), "body": "A person is on it - please leave this open"})
    rec = engine.recover(run)
    report("recovery stopped and asked", rec.status == "needs_human" and bool(rec.conflicts),
           rec.conflicts[0]["differences"][0] if rec.conflicts else "")
    found = run_operation("github.find_issue_by_marker", {"marker": f"order-{ORDER}"})
    report("the person's issue was not closed behind their back", found["state"] == "open")
    report("nothing older was touched either",
           run_operation("customers.get", {"customer_id": "cust-1"})["email"] == "agent@example.com")

    effect = [e for e in ledger.effects_for_run(run) if e.operation == "github.create_issue"][0]
    rec = engine.recover(run, override={effect.effect_id: "check script (a named person)"})
    report("after a named person says go ahead, recovery finishes", rec.status == "recovered",
           f"overridden by {rec.overridden[0]['by']}" if rec.overridden else "")
    report("the issue is closed", run_operation("github.find_issue_by_marker",
                                                {"marker": f"order-{ORDER}"})["state"] == "closed")
    report("the email is restored", run_operation("customers.get", {"customer_id": "cust-1"})["email"] == "ada@example.com")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
