"""Turns ledger objects into plain data for the web page."""
from app.contracts.store import ContractStore
from app.engine.report import latest_report
from app.ledger.store import Effect, Event, Ledger, Run
from app.world.db import connect

EVENT_TYPES_SHOWN = {"run_started", "intent", "blocked", "approval_requested", "approval_granted", "resolved",
                     "conflict", "conflict_overridden", "override_granted", "undo_intent", "already_recovered",
                     "left_in_place", "run_status", "verification_failed", "preflight_failed", "worker_error",
                     "gave_up", "baseline_missing"}


def run_view(run: Run) -> dict:
    return {"run_id": run.run_id, "task": run.task, "status": run.status,
            "created_at": run.created_at, "updated_at": run.updated_at}


def effect_view(e: Effect) -> dict:
    return {"effect_id": e.effect_id, "seq": e.seq, "operation": e.operation, "action_class": e.action_class,
            "status": e.status, "error": e.error, "params": e.params, "result": e.result,
            "intent_at": e.intent_at, "finished_at": e.finished_at}


def event_view(ev: Event) -> dict:
    return {"type": ev.type, "effect_id": ev.effect_id, "data": ev.data, "at": ev.at}


def pending_conflicts(ledger: Ledger, run_id: str) -> list[dict]:
    """Conflicts recovery stopped on, that no named person has yet decided."""
    events = ledger.events_for_run(run_id)
    decided = {ev.effect_id for ev in events if ev.type == "override_granted"}
    latest: dict[int, dict] = {}
    for ev in events:
        if ev.type == "conflict" and ev.effect_id is not None and ev.effect_id not in decided and ev.data:
            latest[ev.effect_id] = {"effect_id": ev.effect_id, "operation": ev.data["operation"],
                                    "differences": ev.data["differences"]}
    return list(latest.values())


def run_detail(ledger: Ledger, run_id: str) -> dict:
    run = ledger.get_run(run_id)
    events = [event_view(e) for e in ledger.events_for_run(run_id) if e.type in EVENT_TYPES_SHOWN]
    return {"run": run_view(run), "effects": [effect_view(e) for e in ledger.effects_for_run(run_id)],
            "events": events[-200:], "report": latest_report(ledger, run_id),
            "pending_conflicts": pending_conflicts(ledger, run_id),
            "awaiting_approval": run.status == "awaiting_approval"}


def world_state() -> dict:
    with connect() as conn:
        stock = conn.execute("SELECT sku, available FROM world.stock ORDER BY sku").fetchall()
        charges = conn.execute("SELECT count(*) AS total, "
                               "count(*) FILTER (WHERE status = 'succeeded') AS active, "
                               "count(*) FILTER (WHERE status = 'refunded') AS refunded FROM world.charges").fetchone()
        emails = conn.execute("SELECT count(*) AS n FROM world.emails").fetchone()["n"]
        held = conn.execute("SELECT count(*) AS n FROM world.reservations WHERE status='held'").fetchone()["n"]
    return {"stock": stock, "charges": charges, "emails_sent": emails, "reservations_held": held}


def contracts_view(store: ContractStore) -> list[dict]:
    return [{"id": c.id, "action_class": c.action_class.value, "state": c.state.value,
             "approved_by": c.approved_by, "description": c.description,
             "undo": [s.operation for s in c.undo], "tests_passed": sum(1 for e in c.evidence if e.passed),
             "tests_total": len(c.evidence)} for c in store.list()]
