"""The go / no-go test: can the model write trustworthy recovery contracts for operations
it has never seen, with no hand-written undo logic?

Run from the project root:   python -m scripts.go_no_go
Options:  --only inventory.reserve     run a single operation
          --attempts 3                 repair attempts per operation
Saves drafts to reports/drafts/ and a summary to reports/go_no_go.json.
"""
import argparse
import json
import sys
from pathlib import Path

from app.config import settings
from app.contracts.models import load_contract
from app.drafter.drafter import compare_with_reference, draft_contract
from app.llm.client import GeminiClient, LLMError
from app.world.db import reset_world

ROOT = Path(__file__).resolve().parent.parent
REFERENCE = {load_contract(p.read_text()).action.operation: load_contract(p.read_text())
             for p in (ROOT / "app" / "contracts" / "reference").glob("*.json")}

HELD_OUT = ["inventory.reserve", "github.add_label", "github.add_comment", "github.close_issue",
            "orders.create", "customers.update_email", "coupons.apply", "loyalty.award_points",
            "payments.refund"]
BAR_VALIDATED = 7


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only")
    ap.add_argument("--attempts", type=int, default=3)
    args = ap.parse_args()

    try:
        llm = GeminiClient(settings.gemini_api_key, settings.gemini_model, cache_dir=ROOT / ".llm_cache",
                            fallback_models=settings.gemini_fallback_models.split(","))
    except LLMError as exc:
        print(f"Cannot start: {exc}")
        return 1

    reset_world()
    ops = [args.only] if args.only else HELD_OUT
    (ROOT / "reports" / "drafts").mkdir(parents=True, exist_ok=True)
    rows = []
    for op in ops:
        print(f"\n== {op}")
        try:
            result = draft_contract(op, llm, max_attempts=args.attempts,
                                    on_attempt=lambda a: print(f"   attempt {a.number}: {a.outcome}"
                                                               + (f"\n      {a.detail[:300]}" if a.detail else "")))
        except LLMError as exc:
            print(f"   model error: {exc}")
            rows.append({"operation": op, "validated": False, "error": str(exc)})
            continue
        verdict = "no contract"
        if result.contract:
            verdict = compare_with_reference(result.contract, REFERENCE[op]) if op in REFERENCE else "n/a"
            (ROOT / "reports" / "drafts" / f"{op.replace('.', '_')}.json").write_text(
                result.contract.model_dump_json(indent=2))
        rows.append({"operation": op, "validated": result.validated, "first_try": result.first_try,
                     "attempts": len(result.attempts),
                     "class": result.contract.action_class.value if result.contract else None,
                     "vs_reference": verdict})
        print(f"   -> {'VALIDATED' if result.validated else 'NOT VALIDATED'}  (class: {rows[-1]['class']}, vs reference: {verdict})")

    validated = sum(1 for r in rows if r["validated"])
    first = sum(1 for r in rows if r.get("first_try"))
    overclaims = [r["operation"] for r in rows if r.get("vs_reference") == "overclaims"]
    summary = {"model": llm.model, "model_used": llm.model_used, "validated": validated, "of": len(rows), "first_try": first,
               "overclaims": overclaims, "api_calls": llm.calls, "cache_hits": llm.cache_hits, "rows": rows}
    (ROOT / "reports" / "go_no_go.json").write_text(json.dumps(summary, indent=2))

    print("\n================ RESULT ================")
    print(f"validated: {validated} of {len(rows)}   (first try: {first})")
    print(f"claimed recovery for something irreversible: {overclaims or 'none'}")
    print(f"model calls: {llm.calls}   from cache: {llm.cache_hits}")
    go = validated >= BAR_VALIDATED and not overclaims
    print(f"bar: at least {BAR_VALIDATED} validated and no overclaims  ->  {'GO' if go else 'NO-GO'}")
    return 0 if go else 2


if __name__ == "__main__":
    sys.exit(main())
