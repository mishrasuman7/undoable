"""Prepare the contracts the demo needs: re-test each one in the sandbox, then approve it in your name.

  python -m scripts.bootstrap_demo --by "Your Name"

Uses the contract the model drafted (reports/drafts) when there is one, otherwise the hand-written reference.
Run this once on each new database (for example, the one you deploy with).
"""
import argparse
import sys

from app.bootstrap import bootstrap_contracts
from app.contracts.store import ContractStore
from app.ledger.db import init_ledger
from app.world.db import reset_world


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--by", required=True, help="the name of the person approving")
    args = ap.parse_args()
    init_ledger()
    store = ContractStore()
    reset_world()
    ok = bootstrap_contracts(store, args.by)
    reset_world()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
