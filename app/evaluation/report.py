import math
from collections import defaultdict
from datetime import datetime, timezone

from app.evaluation.setups import BASELINE_NOTES, SETUP_TITLES
from app.evaluation.trials import CATEGORY_TITLES


def wilson(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% confidence interval for a proportion (so a small sample is not oversold)."""
    if n == 0:
        return 0.0, 0.0
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def summarise(rows: list[dict]) -> dict:
    by_setup: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_setup[r["setup"]].append(r)
    out = {}
    for setup, items in by_setup.items():
        n = len(items)
        clean = sum(r["result"] == "clean" for r in items)
        low, high = wilson(clean, n)
        failed_n = sum(r["result"] == "failed" for r in items)
        flow, fhigh = wilson(failed_n, n)
        cats = defaultdict(list)
        for r in items:
            cats[r["category"]].append(r)
        out[setup] = {
            "trials": n, "clean": clean, "safe_stop": sum(r["result"] == "safe_stop" for r in items),
            "failed": sum(r["result"] == "failed" for r in items), "clean_ci": [round(low, 3), round(high, 3)],
            "failed_ci": [round(flow, 3), round(fhigh, 3)],
            "silent_orphans": sum(r["silent_orphans"] for r in items),
            "flagged_orphans": sum(r["flagged_orphans"] for r in items),
            "duplicate_effects": sum(len(r["duplicates"]) for r in items),
            "wrong_undos": sum(r["wrong_undo"] for r in items),
            "false_claims": sum(r["false_claim"] for r in items),
            "by_category": {c: {"trials": len(v), "clean": sum(r["result"] == "clean" for r in v),
                                "safe_stop": sum(r["result"] == "safe_stop" for r in v),
                                "failed": sum(r["result"] == "failed" for r in v)} for c, v in cats.items()},
        }
    return out


def render_markdown(summary: dict, *, seed: int, scale: int) -> str:
    order = [s for s in ("none", "saga", "undoable") if s in summary]
    pct = lambda a, b: f"{100 * a / b:.0f}%" if b else "-"
    lines = [
        "# Evaluation: does recovery actually work?",
        "",
        f"Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}. Seed {seed}, scale {scale}. "
        "Every number below comes from reading the real systems after each trial, not from what a setup reports about itself.",
        "",
        "## What was compared",
        "",
        *[f"- **{SETUP_TITLES[s]}**: {BASELINE_NOTES[s]}" for s in order],
        "",
        "All three get the same order (reserve stock, charge, open a ticket, send an email), the same injected fault at the same "
        "step, and the same real systems.",
        "",
        "## Headline results",
        "",
        "A trial is **clean** when the order ends fully completed or fully rolled back, with no duplicate effects and nothing a "
        "person changed being overwritten. It is a **safe stop** when the setup stopped and asked a person instead. "
        "Anything else is a **failure**.",
        "",
        "| Setup | Trials | Clean | Safe stop | Failure | Silent leftovers | Duplicates | Overwrote a person | False \"recovered\" claims |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for s in order:
        m = summary[s]
        lines.append(f"| {SETUP_TITLES[s]} | {m['trials']} | {m['clean']} ({pct(m['clean'], m['trials'])}) | {m['safe_stop']} | "
                     f"{m['failed']} | {m['silent_orphans']} | {m['duplicate_effects']} | {m['wrong_undos']} | {m['false_claims']} |")
    lines += ["", "95% confidence interval for the clean rate: " +
              "; ".join(f"{SETUP_TITLES[s]} {summary[s]['clean_ci'][0]:.0%} to {summary[s]['clean_ci'][1]:.0%}" for s in order) + ".",
              "95% confidence interval for the failure rate: " +
              "; ".join(f"{SETUP_TITLES[s]} {summary[s]['failed_ci'][0]:.0%} to {summary[s]['failed_ci'][1]:.0%}" for s in order) + ".",
              "", "## By kind of fault", "",
              "Each cell is clean / safe stop / failure out of the trials in that group.", "",
              "| Fault | " + " | ".join(SETUP_TITLES[s] for s in order) + " |", "| --- | " + " | ".join("---" for _ in order) + " |"]
    for cat, title in CATEGORY_TITLES.items():
        cells = []
        for s in order:
            c = summary[s]["by_category"].get(cat)
            cells.append(f"{c['clean']} / {c['safe_stop']} / {c['failed']} of {c['trials']}" if c else "-")
        lines.append(f"| {title} | " + " | ".join(cells) + " |")
    lines += [
        "", "## How to read the limits honestly", "",
        "- GitHub is simulated in this evaluation (an in-memory copy, so a hundred trials do not flood a real repository). "
        "The database is real. The live demo runs the same scenarios against real GitHub.",
        "- Payments are simulated everywhere, with the same idempotency behaviour a real payment API has.",
        "- The baselines were written by the author of Undoable. They are deliberately competent, but a different team might "
        "write a better one. The code is in `app/evaluation/setups.py` so you can judge for yourself.",
        "- The fault set is limited to four kinds. Real systems fail in more ways.",
        "- The trials are fixed, repeatable scenarios, not a random sample of real traffic, so the confidence intervals are only a guide.",
        "- A \"safe stop\" is not a win for free: it hands a decision to a person. It is counted separately on purpose.",
        "- When the reply to the last step (the email) is lost, the email was sent but the order is rolled back, so Undoable "
        "stops and asks a person. It cannot yet finish the order forward instead.",
        "",
    ]
    return "\n".join(lines)
