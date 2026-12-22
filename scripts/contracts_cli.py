"""Manage recovery contracts.

  python -m scripts.contracts_cli import app/contracts/examples reports/drafts
        re-tests each contract file in the sandbox and stores it (validated if every test passes)
  python -m scripts.contracts_cli list
  python -m scripts.contracts_cli show inventory.reserve
  python -m scripts.contracts_cli approve inventory.reserve --by "Your Name"
  python -m scripts.contracts_cli reject inventory.reserve

Stored evidence is never trusted: 'import' always runs the sandbox tests again.
"""
import argparse
import json
import sys
from pathlib import Path

from app.contracts.models import load_contract
from app.contracts.store import ContractStore, ContractStoreError
from app.ledger.db import init_ledger
from app.sandbox.runner import apply_results, run_sandbox

STRIP = ("state", "evidence", "approved_by")


def collect(paths: list[str]) -> list[Path]:
    files: list[Path] = []
    for p in map(Path, paths):
        files += sorted(p.glob("*.json")) if p.is_dir() else [p]
    return files


def cmd_import(store: ContractStore, paths: list[str]) -> int:
    from app.world.db import reset_world
    reset_world()
    for path in collect(paths):
        data = json.loads(path.read_text())
        for key in STRIP:
            data.pop(key, None)
        contract = load_contract(data)
        checked = apply_results(contract, run_sandbox(contract))
        store.save(checked)
        bad = [e for e in checked.evidence if not e.passed]
        print(f"{'VALIDATED' if not bad else 'DRAFT    '}  {contract.id}  ({contract.action_class.value})")
        for e in bad:
            print(f"     - {e.case}: {e.detail}")
    return 0


def cmd_list(store: ContractStore) -> int:
    for c in store.list():
        print(f"{c.id:28} {c.action_class.value:13} {c.state.value:10} {c.approved_by or ''}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    imp = sub.add_parser("import"); imp.add_argument("paths", nargs="+")
    show = sub.add_parser("show"); show.add_argument("operation")
    appr = sub.add_parser("approve"); appr.add_argument("operation"); appr.add_argument("--by", required=True)
    rej = sub.add_parser("reject"); rej.add_argument("operation")
    args = ap.parse_args()

    init_ledger()
    store = ContractStore()
    try:
        if args.cmd == "import":
            return cmd_import(store, args.paths)
        if args.cmd == "list":
            return cmd_list(store)
        if args.cmd == "show":
            c = store.get(args.operation)
            print(c.model_dump_json(indent=2) if c else f"no contract for {args.operation}")
            return 0 if c else 1
        if args.cmd == "approve":
            c = store.approve(args.operation, args.by)
            print(f"approved {c.id} by {c.approved_by}")
        if args.cmd == "reject":
            print(f"rejected {store.reject(args.operation).id}")
    except ContractStoreError as exc:
        print(f"Error: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
