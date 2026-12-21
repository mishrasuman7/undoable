"""Step 3A check: runs every hand-written contract through the sandbox tester
against your REAL local database and REAL GitHub sandbox repository.

Run from the project root:  python -m scripts.check_sandbox
It resets only the `world` schema, and leaves a few closed test issues in your sandbox repository.
"""
import json
import sys
from pathlib import Path

from app.contracts.models import load_contract
from app.sandbox.runner import run_sandbox
from app.world.db import reset_world

ROOT = Path(__file__).resolve().parent.parent / "app" / "contracts"


def main() -> int:
    reset_world()
    files = sorted(list((ROOT / "examples").glob("*.json")) + list((ROOT / "reference").glob("*.json")))
    bad = 0
    for path in files:
        contract = load_contract(path.read_text())
        evidence = run_sandbox(contract)
        problems = [e for e in evidence if not e.passed]
        if problems:
            bad += 1
            print(f"FAIL  {contract.id}")
            for e in problems:
                print(f"        - {e.case}: {e.detail}")
        else:
            print(f"PASS  {contract.id}  ({len(evidence)} cases)")
    print(f"\n{len(files) - bad} of {len(files)} contracts passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
