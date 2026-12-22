"""Gateway check, against your real local database.

Run from the project root:  python -m scripts.check_gateway
Shows that an action with no approved contract is blocked, and runs once it is approved.
Runs in a scratch database (your real data is not touched).
"""
import json
import sys
from pathlib import Path

from app.scratch_db import use_scratch_database

use_scratch_database()  # never touch the real contracts, approvals or ledger

from app.contracts.models import load_contract
from app.contracts.store import ContractStore, reset_registry
from app.gateway.gateway import Gateway
from app.ledger.db import reset_ledger
from app.ledger.store import Ledger
from app.sandbox.runner import apply_results, run_sandbox
from app.world.db import reset_world
from app.world.registry import run_operation

ROOT = Path(__file__).resolve().parent.parent / "app" / "contracts"
RESERVE = {"sku": "WIDGET-1", "qty": "2", "order_ref": "gw-1"}


def main() -> int:
    reset_world(); reset_ledger(); reset_registry()
    store, ledger = ContractStore(), Ledger()
    gateway = Gateway(store, ledger)
    run = ledger.start_run("gateway check")
    ok = True

    def report(name: str, passed: bool, detail: str = "") -> None:
        nonlocal ok
        ok = ok and passed
        print(f"{'PASS' if passed else 'FAIL'}  {name}" + (f": {detail}" if detail else ""))

    r = gateway.execute(run, "inventory.reserve", RESERVE)
    report("no contract: blocked", r.status == "blocked", r.reason)

    contract = load_contract((ROOT / "reference" / "inventory_reserve.json").read_text())
    store.save(apply_results(contract, run_sandbox(contract)))
    r = gateway.execute(run, "inventory.reserve", RESERVE)
    report("contract tested but not approved: blocked", r.status == "blocked", r.reason)

    store.approve("inventory.reserve", "check script")
    r = gateway.execute(run, "inventory.reserve", RESERVE)
    report("approved contract: allowed and done", r.status == "done", str(r.result))
    report("the stock really changed", run_operation("inventory.get_stock", {"sku": "WIDGET-1"})["available"] == 48)

    effect = ledger.effects_for_run(run)[0]
    report("the ledger recorded it", effect.status == "succeeded" and effect.contract_id == "inventory.reserve",
           f"seq {effect.seq}, key {effect.idempotency_key}")
    report("blocked attempts left an audit trail",
           [e.type for e in ledger.events_for_run(run)].count("blocked") == 2)

    r = gateway.execute(run, "inventory.reserve", {**RESERVE, "surprise": "x"})
    report("unexpected inputs: blocked", r.status == "blocked", r.reason)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
