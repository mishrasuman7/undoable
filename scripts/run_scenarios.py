"""Run the five demo scenarios against your real database and real GitHub sandbox.

  python -m scripts.run_scenarios            run all five
  python -m scripts.run_scenarios --only failure
  python -m scripts.run_scenarios --list
  python -m scripts.run_scenarios --no-github   leave GitHub out (the conflict scenario is skipped)

Each scenario creates its own order, so they can be run again and again.
"""
import argparse
import sys

from app.scenarios import SCENARIOS, Demo, MissingContracts, require_contracts, run_scenario


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--no-github", action="store_true")
    args = ap.parse_args()
    if args.list:
        print("\n".join(SCENARIOS))
        return 0

    demo = Demo()
    try:
        require_contracts(demo.store)
    except MissingContracts as exc:
        print(f"Cannot start: {exc}")
        return 1
    names = [args.only] if args.only else list(SCENARIOS)
    results = []
    for name in names:
        try:
            result = run_scenario(name, demo, include_github=not args.no_github)
        except MissingContracts as exc:
            print(f"SKIPPED  {name}: {exc}\n")
            continue
        print(result.text() + "\n")
        results.append(result)
    passed = sum(r.passed for r in results)
    print(f"{passed} of {len(results)} scenarios passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
