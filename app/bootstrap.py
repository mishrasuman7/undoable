"""Prepares the contracts the demo needs: re-test each in the sandbox, then approve it in a named person's name."""
import json
from pathlib import Path
from typing import Callable

from app.contracts.models import load_contract
from app.contracts.store import ContractStore
from app.sandbox.runner import apply_results, run_sandbox
from app.scenarios import REQUIRED_CONTRACTS

ROOT = Path(__file__).resolve().parent.parent
CONTRACTS = ROOT / "app" / "contracts"


def find_contract_file(operation: str) -> Path:
    stem = operation.replace(".", "_")
    for folder in (ROOT / "reports" / "drafts", CONTRACTS / "examples", CONTRACTS / "reference"):
        if (folder / f"{stem}.json").exists():
            return folder / f"{stem}.json"
    raise FileNotFoundError(f"no contract file found for {operation}")


def bootstrap_contracts(store: ContractStore, approved_by: str, log: Callable[[str], None] = print) -> bool:
    ok = True
    for op in REQUIRED_CONTRACTS:
        path = find_contract_file(op)
        data = json.loads(path.read_text())
        for key in ("state", "evidence", "approved_by"):
            data.pop(key, None)
        contract = load_contract(data)
        checked = apply_results(contract, run_sandbox(contract))
        store.save(checked)
        if checked.state.value != "validated":
            ok = False
            log(f"FAILED   {op} ({path.relative_to(ROOT)})")
            for e in checked.evidence:
                if not e.passed:
                    log(f"     - {e.case}: {e.detail}")
            continue
        store.approve(op, approved_by)
        log(f"APPROVED {op}  ({path.relative_to(ROOT)})")
    return ok
