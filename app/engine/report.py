"""Builds and renders the recovery report: what happened, what was undone, and what the real systems say."""
from dataclasses import asdict
from datetime import datetime, timezone

from app.engine.verify import RunVerification
from app.ledger.store import Ledger

TIMELINE_EVENTS = {"run_started", "intent", "blocked", "approval_requested", "approval_granted", "resolved",
                   "conflict", "conflict_overridden", "override_granted", "undo_intent", "already_recovered",
                   "left_in_place", "run_status"}
LABELS = {"undone": "UNDONE", "failed": "NEVER HAPPENED", "succeeded": "IN PLACE", "undo_failed": "UNDO FAILED",
          "unknown": "UNKNOWN", "intended": "UNKNOWN"}


def build_report(ledger: Ledger, run_id: str, verification: RunVerification) -> dict:
    run = ledger.get_run(run_id)
    effects = {e.effect_id: e for e in ledger.effects_for_run(run_id)}
    rows = []
    for v in verification.effects:
        row = asdict(v)
        row["error"] = effects[v.effect_id].error
        rows.append(row)

    needs_person = []
    for e in effects.values():
        if e.status == "undo_failed":
            needs_person.append(f"#{e.seq} {e.operation}: undo failed: {e.error}")
        if e.status in ("intended", "unknown"):
            needs_person.append(f"#{e.seq} {e.operation}: outcome still unknown")
        if e.action_class == "irreversible" and e.status == "succeeded":
            needs_person.append(f"#{e.seq} {e.operation}: irreversible, left in place")
    events = ledger.events_for_run(run_id)
    overridden = {ev.effect_id for ev in events if ev.type == "conflict_overridden"}
    for ev in events:
        if ev.type == "conflict" and ev.effect_id not in overridden and ev.data:
            needs_person.append(f"{ev.data['operation']}: changed by someone else: " + "; ".join(ev.data["differences"]))
    needs_person = list(dict.fromkeys(needs_person))

    decisions, seen = [], set()
    for e in effects.values():
        approver = (e.contract_snapshot or {}).get("approved_by")
        if approver and e.operation not in seen:
            seen.add(e.operation)
            decisions.append({"by": approver, "what": f"approved the recovery contract for {e.operation}"})
    for ev in events:
        if ev.type == "approval_granted" and ev.data:
            decisions.append({"by": ev.data["by"], "what": f"approved running {ev.data['operation']} ({ev.data.get('reason', '')})"})
        if ev.type == "override_granted" and ev.data and ev.effect_id in effects:
            decisions.append({"by": ev.data["by"], "what": f"allowed {effects[ev.effect_id].operation} to be undone "
                                                              "although someone else had changed it"})

    if verification.mismatches:
        headline = "NEEDS ATTENTION: the ledger and the real systems disagree"
    elif verification.fully_recovered and run.status == "recovered":
        headline = "RECOVERED: every action was undone or never happened, verified against the real systems"
    elif run.status == "needs_human" or needs_person:
        headline = "NEEDS A PERSON: some actions could not be recovered automatically"
    else:
        headline = f"RUN STATUS: {run.status}"

    timeline = [{"type": ev.type, "at": ev.at.isoformat(timespec="seconds"), **({"data": ev.data} if ev.data else {})}
                for ev in events if ev.type in TIMELINE_EVENTS]
    return {
        "run_id": run_id, "task": run.task, "run_status": run.status, "headline": headline,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "consistent": verification.consistent, "fully_recovered": verification.fully_recovered,
        "mismatches": len(verification.mismatches), "effects": rows, "needs_person": needs_person,
        "decisions": decisions,
        "timeline": timeline,
    }


def render_text(report: dict) -> str:
    out = [f"RECOVERY REPORT  -  run {report['run_id']}  ({report['task']})", "", report["headline"], "",
           "Actions, newest first:"]
    for e in sorted(report["effects"], key=lambda x: -x["seq"]):
        label = LABELS.get(e["ledger_status"], e["ledger_status"].upper())
        out.append(f"  #{e['seq']} {e['operation']:<24} {label:<15} [{e['verdict']}]")
        out.append(f"        {e['summary']}")
    out.append("")
    out.append("Ledger vs real systems: " + ("they agree on every action" if report["consistent"]
               else f"{report['mismatches']} DISAGREEMENT(S) - see MISMATCH lines above"))
    out.append("Needs a person: " + ("nothing" if not report["needs_person"] else ""))
    out += [f"  - {item}" for item in report["needs_person"]]
    if report.get("decisions"):
        out.append("Decisions by people:")
        out += [f"  - {d['by']} {d['what']}" for d in report["decisions"]]
    return "\n".join(out)


def latest_report(ledger: Ledger, run_id: str) -> dict | None:
    saved = [e for e in ledger.events_for_run(run_id) if e.type == "recovery_report"]
    return saved[-1].data if saved else None
