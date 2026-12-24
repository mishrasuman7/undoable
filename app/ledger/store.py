"""The effect ledger.

Every action an agent takes is written down BEFORE it is attempted (status 'intended')
and updated AFTER, so a crash at any moment leaves an honest record:

    intended  -> succeeded | failed | unknown
    unknown   -> succeeded | failed          (once a status check settles it)
    succeeded -> undone | undo_failed
    undo_failed -> undone | undo_failed

'unknown' means the call may or may not have happened (a timeout, for example).
An effect still 'intended' after a crash is treated the same way.
Events are an append-only history of everything that happened.
"""
import json
import uuid
from dataclasses import dataclass
from typing import Any

from psycopg.types.json import Jsonb

from app.ledger.db import init_ledger
from app.world.db import connect

RUN_STATUSES = {"running", "failed", "recovering", "recovered", "completed", "needs_human",
                "awaiting_approval", "refused", "failed_manual"}

EFFECT_TRANSITIONS: dict[str, set[str]] = {
    "intended": {"succeeded", "failed", "unknown"},
    "unknown": {"succeeded", "failed"},
    "succeeded": {"undone", "undo_failed"},
    "undo_failed": {"undone", "undo_failed"},
    "failed": set(),
    "undone": set(),
}


class LedgerError(Exception):
    pass


def _json(value: Any) -> Jsonb | None:
    if value is None:
        return None
    return Jsonb(value, dumps=lambda o: json.dumps(o, default=str))


@dataclass
class Run:
    run_id: str
    task: str
    status: str
    checkpoint: dict | None
    created_at: Any
    updated_at: Any


@dataclass
class Effect:
    effect_id: int
    run_id: str
    seq: int
    operation: str
    contract_id: str | None
    params: dict
    inputs: dict | None
    idempotency_key: str
    status: str
    result: dict | None
    error: str | None
    intent_at: Any
    finished_at: Any
    action_class: str | None = None
    contract_snapshot: dict | None = None
    baseline: dict | None = None


@dataclass
class Event:
    event_id: int
    run_id: str
    effect_id: int | None
    type: str
    data: dict | None
    at: Any


def _effect(row: dict) -> Effect:
    return Effect(**row)


class Ledger:
    def __init__(self):
        init_ledger()  # creates or upgrades the tables; never deletes data

    # ---------- runs ----------
    def start_run(self, task: str, run_id: str | None = None) -> str:
        run_id = run_id or "run-" + uuid.uuid4().hex[:10]
        with connect() as conn, conn.transaction():
            conn.execute("INSERT INTO ledger.runs (run_id, task) VALUES (%s,%s)", (run_id, task))
            self._event(conn, run_id, None, "run_started", {"task": task})
        return run_id

    def get_run(self, run_id: str) -> Run:
        with connect() as conn:
            row = conn.execute("SELECT * FROM ledger.runs WHERE run_id=%s", (run_id,)).fetchone()
        if row is None:
            raise LedgerError(f"unknown run '{run_id}'")
        return Run(**row)

    def set_run_status(self, run_id: str, status: str) -> None:
        if status not in RUN_STATUSES:
            raise LedgerError(f"unknown run status '{status}'")
        with connect() as conn, conn.transaction():
            row = conn.execute("UPDATE ledger.runs SET status=%s, updated_at=now() WHERE run_id=%s RETURNING run_id",
                               (status, run_id)).fetchone()
            if row is None:
                raise LedgerError(f"unknown run '{run_id}'")
            self._event(conn, run_id, None, "run_status", {"status": status})

    def unfinished_runs(self) -> list[Run]:
        """Runs that were still going when the program stopped: the ones to resume after a crash."""
        with connect() as conn:
            rows = conn.execute("SELECT * FROM ledger.runs WHERE status IN ('running','recovering') "
                                "ORDER BY created_at").fetchall()
        return [Run(**r) for r in rows]

    def clear_all(self) -> None:
        """Delete every run, action, event and armed fault. For the demo's reset button only."""
        with connect() as conn:
            conn.execute("TRUNCATE ledger.events, ledger.effects, ledger.runs, ledger.faults RESTART IDENTITY CASCADE")

    def list_runs(self, limit: int = 20) -> list[Run]:
        with connect() as conn:
            rows = conn.execute("SELECT * FROM ledger.runs ORDER BY created_at DESC LIMIT %s", (limit,)).fetchall()
        return [Run(**r) for r in rows]

    def runs_needing_recovery(self, stale_after: float = 120.0) -> list[Run]:
        """Runs a worker should pick up: failed ones, ones whose recovery was cut short, and runs
        that went quiet while still 'running' (the agent probably died). 'needs_human' waits for a person."""
        with connect() as conn:
            rows = conn.execute(
                "SELECT * FROM ledger.runs WHERE status IN ('failed','recovering') "
                "OR (status='running' AND updated_at < now() - make_interval(secs => %s)) ORDER BY updated_at",
                (stale_after,)).fetchall()
        return [Run(**r) for r in rows]

    def grant_override(self, run_id: str, effect_id: int, by: str) -> None:
        """A named person allows one effect to be undone despite an outside change; the run is queued again."""
        if not by or not by.strip():
            raise LedgerError("an override must name the person who decided it")
        effect = self.get_effect(effect_id)
        if effect.run_id != run_id:
            raise LedgerError(f"effect {effect_id} does not belong to run '{run_id}'")
        self.record_event(run_id, "override_granted", {"by": by.strip()}, effect_id)
        self.set_run_status(run_id, "failed")

    def overrides_for_run(self, run_id: str) -> dict[int, str]:
        return {e.effect_id: e.data["by"] for e in self.events_for_run(run_id)
                if e.type == "override_granted" and e.effect_id is not None and e.data}

    def checkpoint(self, run_id: str, state: dict) -> None:
        with connect() as conn, conn.transaction():
            row = conn.execute("UPDATE ledger.runs SET checkpoint=%s, updated_at=now() WHERE run_id=%s RETURNING run_id",
                               (_json(state), run_id)).fetchone()
            if row is None:
                raise LedgerError(f"unknown run '{run_id}'")
            self._event(conn, run_id, None, "checkpoint", None)

    def load_checkpoint(self, run_id: str) -> dict | None:
        return self.get_run(run_id).checkpoint

    # ---------- effects ----------
    def record_intent(self, run_id: str, operation: str, params: dict, *,
                      contract_id: str | None = None, inputs: dict | None = None,
                      action_class: str | None = None, contract_snapshot: dict | None = None) -> Effect:
        """Write down what is ABOUT to happen. Call this before the real operation."""
        with connect() as conn, conn.transaction():
            locked = conn.execute("SELECT 1 FROM ledger.runs WHERE run_id=%s FOR UPDATE", (run_id,)).fetchone()
            if locked is None:
                raise LedgerError(f"unknown run '{run_id}'")
            seq = conn.execute("SELECT coalesce(max(seq), 0) + 1 AS n FROM ledger.effects WHERE run_id=%s",
                               (run_id,)).fetchone()["n"]
            row = conn.execute(
                "INSERT INTO ledger.effects (run_id, seq, operation, contract_id, params, inputs, idempotency_key, action_class, contract_snapshot) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
                (run_id, seq, operation, contract_id, _json(params), _json(inputs), f"{run_id}:{seq}", action_class,
                 _json(contract_snapshot)),
            ).fetchone()
            conn.execute("UPDATE ledger.runs SET updated_at=now() WHERE run_id=%s", (run_id,))
            self._event(conn, run_id, row["effect_id"], "intent", {"operation": operation, "seq": seq})
        return _effect(row)

    def set_baseline(self, effect_id: int, baseline: dict) -> None:
        """Remember how the affected resource looked right after the action (used to spot later outside changes)."""
        with connect() as conn:
            row = conn.execute("UPDATE ledger.effects SET baseline=%s WHERE effect_id=%s RETURNING effect_id",
                               (_json(baseline), effect_id)).fetchone()
        if row is None:
            raise LedgerError(f"unknown effect {effect_id}")

    def update_intent_params(self, effect_id: int, params: dict) -> Effect:
        """Fill in final parameters (such as the idempotency key) while the effect is still only 'intended'."""
        with connect() as conn:
            row = conn.execute("UPDATE ledger.effects SET params=%s WHERE effect_id=%s AND status='intended' RETURNING *",
                               (_json(params), effect_id)).fetchone()
        if row is None:
            raise LedgerError(f"effect {effect_id} is not in the 'intended' state")
        return _effect(row)

    def _transition(self, effect_id: int, new_status: str, *, result: Any = None, error: str | None = None) -> Effect:
        allowed_from = [s for s, nxt in EFFECT_TRANSITIONS.items() if new_status in nxt]
        with connect() as conn, conn.transaction():
            row = conn.execute(
                "UPDATE ledger.effects SET status=%s, "
                "result = CASE WHEN %s::jsonb IS NULL THEN result ELSE coalesce(result, '{}'::jsonb) || %s::jsonb END, "
                "error=%s, finished_at=now() "
                "WHERE effect_id=%s AND status = ANY(%s) RETURNING *",
                (new_status, _json(result), _json(result), error, effect_id, allowed_from),
            ).fetchone()
            if row is None:
                current = conn.execute("SELECT status FROM ledger.effects WHERE effect_id=%s", (effect_id,)).fetchone()
                if current is None:
                    raise LedgerError(f"unknown effect {effect_id}")
                raise LedgerError(f"effect {effect_id} cannot move from '{current['status']}' to '{new_status}'")
            data = {"error": error} if error else ({"result": result} if result is not None else None)
            self._event(conn, row["run_id"], effect_id, new_status, data)
        return _effect(row)

    def mark_succeeded(self, effect_id: int, result: dict | None = None) -> Effect:
        return self._transition(effect_id, "succeeded", result=result)

    def mark_failed(self, effect_id: int, error: str) -> Effect:
        return self._transition(effect_id, "failed", error=error)

    def mark_unknown(self, effect_id: int, error: str) -> Effect:
        return self._transition(effect_id, "unknown", error=error)

    def mark_undone(self, effect_id: int, detail: dict | None = None) -> Effect:
        return self._transition(effect_id, "undone", result=None if detail is None else {"undo": detail})

    def mark_undo_failed(self, effect_id: int, error: str) -> Effect:
        return self._transition(effect_id, "undo_failed", error=error)

    def get_effect(self, effect_id: int) -> Effect:
        with connect() as conn:
            row = conn.execute("SELECT * FROM ledger.effects WHERE effect_id=%s", (effect_id,)).fetchone()
        if row is None:
            raise LedgerError(f"unknown effect {effect_id}")
        return _effect(row)

    def effects_for_run(self, run_id: str) -> list[Effect]:
        with connect() as conn:
            rows = conn.execute("SELECT * FROM ledger.effects WHERE run_id=%s ORDER BY seq", (run_id,)).fetchall()
        return [_effect(r) for r in rows]

    def effects_to_undo(self, run_id: str) -> list[Effect]:
        """Effects that really happened and still need undoing, newest first."""
        with connect() as conn:
            rows = conn.execute("SELECT * FROM ledger.effects WHERE run_id=%s AND status IN ('succeeded','undo_failed') "
                                "ORDER BY seq DESC", (run_id,)).fetchall()
        return [_effect(r) for r in rows]

    def unresolved_effects(self, run_id: str) -> list[Effect]:
        """Effects we cannot be sure about ('unknown', or still 'intended' after a crash), oldest first."""
        with connect() as conn:
            rows = conn.execute("SELECT * FROM ledger.effects WHERE run_id=%s AND status IN ('intended','unknown') "
                                "ORDER BY seq", (run_id,)).fetchall()
        return [_effect(r) for r in rows]

    # ---------- events ----------
    @staticmethod
    def _event(conn, run_id: str, effect_id: int | None, type_: str, data: dict | None) -> None:
        conn.execute("INSERT INTO ledger.events (run_id, effect_id, type, data) VALUES (%s,%s,%s,%s)",
                     (run_id, effect_id, type_, _json(data)))

    def record_event(self, run_id: str, type_: str, data: dict | None = None, effect_id: int | None = None) -> None:
        """Add a custom entry to the history (for example, 'about to run undo step 2')."""
        with connect() as conn:
            self._event(conn, run_id, effect_id, type_, data)

    def events_for_run(self, run_id: str) -> list[Event]:
        with connect() as conn:
            rows = conn.execute("SELECT * FROM ledger.events WHERE run_id=%s ORDER BY event_id", (run_id,)).fetchall()
        return [Event(**r) for r in rows]
