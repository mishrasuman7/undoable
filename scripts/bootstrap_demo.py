"""Prepare the contracts the demo needs: re-test each one in the sandbox, then approve it in your name.

  python -m scripts.bootstrap_demo --by "Your Name"

Uses the contract the model drafted (reports/drafts) when there is one, otherwise the hand-written reference.
Run this once on each new database (for example, the one you deploy with).
"""
import argparse
import json
import sys
from pathlib import Path

from app.contracts.models import load_contract
from app.contracts.store import ContractStore
from app.ledger.db import init_ledger
from app.sandbox.runner import apply_results, run_sandbox
from app.scenarios import REQUIRED_CONTRACTS
from app.world.db import reset_world

ROOT = Path(__file__).resolve().parent.parent
CONTRACTS = ROOT / "app" / "contracts"


def find(operation: str) -> Path:
    stem = operation.replace(".", "_")
    for folder in (ROOT / "reports" / "drafts", CONTRACTS / "examples", CONTRACTS / "reference"):
        if (folder / f"{stem}.json").exists():
            return folder / f"{stem}.json"
    raise FileNotFoundError(f"no contract file found for {operation}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--by", required=True, help="the name of the person approving")
    args = ap.parse_args()
    init_ledger()
    store = ContractStore()
    reset_world()
    ok = True
    for op in REQUIRED_CONTRACTS:
        path = find(op)
        data = json.loads(path.read_text())
        for key in ("state", "evidence", "approved_by"):
            data.pop(key, None)
        contract = load_contract(data)
        checked = apply_results(contract, run_sandbox(contract))
        store.save(checked)
        if checked.state.value != "validated":
            ok = False
            print(f"FAILED   {op} ({path.relative_to(ROOT)})")
            for e in checked.evidence:
                if not e.passed:
                    print(f"     - {e.case}: {e.detail}")
            continue
        store.approve(op, args.by)
        print(f"APPROVED {op}  ({path.relative_to(ROOT)})")
    reset_world()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
