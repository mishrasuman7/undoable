"""Run the evaluation: the same failures against no recovery, a hand-written saga, and Undoable.

  python -m scripts.run_evaluation            120 trials per setup (about 2 minutes)
  python -m scripts.run_evaluation --quick    a small run to check everything works
  python -m scripts.run_evaluation --scale 2 --seed 11

Uses a scratch database and a simulated GitHub. Writes reports/evaluation.md and reports/evaluation.json.
"""
from app.scratch_db import use_scratch_database

use_scratch_database()

import argparse
import json
import sys
import time
from pathlib import Path

import httpx

from app.bootstrap import bootstrap_contracts
from app.contracts.store import ContractStore, reset_registry
from app.evaluation.fake_github import FakeGitHub
from app.evaluation.report import render_markdown, summarise
from app.evaluation.runner import run_evaluation
from app.evaluation.trials import build_trials
from app.ledger.db import reset_ledger
from app.ledger.store import Ledger
from app.scenarios import Demo
from app.world import github_world
from app.world.db import reset_world

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scale", type=int, default=2, help="1 = 60 trials, 2 = 120 (default)")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--quick", action="store_true", help="3 trials per kind of fault")
    args = ap.parse_args()

    trials = build_trials(args.scale, args.seed)
    if args.quick:
        seen, small = {}, []
        for t in trials:
            seen[t.category] = seen.get(t.category, 0) + 1
            if seen[t.category] <= 3:
                small.append(t)
        trials = small

    reset_world(); reset_ledger(); reset_registry()
    github_world.configure(client=httpx.Client(transport=httpx.MockTransport(FakeGitHub()),
                                               base_url="https://api.github.com"), repo="o/r")
    store = ContractStore()
    print("Preparing contracts (sandbox tests, then approval) ...")
    if not bootstrap_contracts(store, "evaluation harness", log=lambda m: None):
        print("A contract failed its sandbox tests; cannot evaluate.")
        return 1
    demo = Demo(store, Ledger(), fast=True)

    print(f"Running {len(trials)} trials against 3 setups ...")
    start = time.time()
    rows = run_evaluation(trials, demo, log=print)
    summary = summarise(rows)
    markdown = render_markdown(summary, seed=args.seed, scale=args.scale)
    reports = ROOT / "reports"
    reports.mkdir(exist_ok=True)
    name = "evaluation_quick" if args.quick else "evaluation"
    (reports / f"{name}.md").write_text(markdown)
    (reports / f"{name}.json").write_text(json.dumps({"seed": args.seed, "scale": args.scale, "summary": summary,
                                                      "rows": rows}, indent=2))
    print(f"\nDone in {time.time() - start:.0f}s. Saved reports/{name}.md and reports/{name}.json\n")
    print(markdown.split("## How to read the limits")[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
