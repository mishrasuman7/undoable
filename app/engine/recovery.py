"""The recovery engine: undoes what a failed run already did.

For each effect that really happened, newest first:
  1. use the exact contract that authorised it (pinned in the ledger when it ran)
  2. if its invariants already hold, it is already recovered: do nothing
  3. otherwise write an 'undo_intent', run the contract's undo steps
  4. READ the real systems and check every invariant; only then mark it 'undone'
Anything that cannot be recovered automatically is reported, never guessed at:
irreversible effects are left in place, and effects whose outcome is still unknown are not touched.
"""
import time
from dataclasses import dataclass, field
from typing import Callable

from app.contracts.evaluate import evaluate_check, resolve
from app.contracts.models import ActionClass, Contract
from app.engine.resolve import OutcomeResolver, pinned_contract
from app.ledger.store import Effect, Ledger
from app.world.db import connect
from app.world.registry import run_operation


class RecoveryBusy(Exception):
    """Another process is already recovering this run."""


@dataclass
class RecoveryReport:
    run_id: str
    status: str = "recovered"
    undone: list[dict] = field(default_factory=list)
    failed: list[dict] = field(default_factory=list)
    left_in_place: list[dict] = field(default_factory=list)
    unresolved: list[dict] = field(default_factory=list)
    resolved: list[dict] = field(default_factory=list)  # unknown outcomes settled before undoing


def _brief(e: Effect, **extra) -> dict:
    return {"seq": e.seq, "operation": e.operation, "effect_id": e.effect_id, **extra}


class RecoveryEngine:
    def __init__(self, ledger: Ledger | None = None, runner: Callable = run_operation, *,
                 settle_attempts: int = 4, settle_delay: float = 0.5,
                 resolve_attempts: int = 5, resolve_delay: float = 1.0,
                 sleep: Callable[[float], None] = time.sleep):
        self.ledger = ledger or Ledger()
        self.runner = runner
        self.settle_attempts = settle_attempts
        self.settle_delay = settle_delay
        self.sleep = sleep
        self.resolver = OutcomeResolver(self.ledger, runner, attempts=resolve_attempts, delay=resolve_delay,
                                        sleep=sleep)

    # ---------- helpers ----------
    @staticmethod
    def _contract(effect: Effect) -> Contract | None:
        return pinned_contract(effect)

    @staticmethod
    def _context(effect: Effect) -> dict:
        inputs = dict(effect.inputs or {})
        inputs.setdefault("idempotency_key", effect.idempotency_key)
        result = {k: v for k, v in (effect.result or {}).items() if k != "undo"}
        return {"input": inputs, "result": result}

    def _invariants(self, contract: Contract, ctx: dict, *, settle: bool) -> list[str]:
        problems = []
        for i, chk in enumerate(contract.invariants):
            ok, detail = evaluate_check(chk, ctx, self.runner, attempts=self.settle_attempts if settle else 1,
                                        delay=self.settle_delay, sleep=self.sleep)
            if not ok:
                problems.append(f"invariants[{i}]: {detail}")
        return problems

    # ---------- the main entry point ----------
    def recover(self, run_id: str) -> RecoveryReport:
        self.ledger.get_run(run_id)
        lock = connect()
        try:
            got = lock.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0)) AS ok",
                               (f"recover:{run_id}",)).fetchone()["ok"]
            if not got:
                raise RecoveryBusy(f"run '{run_id}' is already being recovered")
            return self._recover_locked(run_id)
        finally:
            lock.close()  # closing the connection releases the lock

    def _recover_locked(self, run_id: str) -> RecoveryReport:
        ledger = self.ledger
        report = RecoveryReport(run_id)
        ledger.set_run_status(run_id, "recovering")
        report.resolved = self.resolver.resolve_all(run_id)  # first find out what really happened

        for effect in ledger.effects_to_undo(run_id):
            if effect.action_class == ActionClass.IRREVERSIBLE.value:
                report.left_in_place.append(_brief(effect, reason="irreversible: cannot be undone"))
                ledger.record_event(run_id, "left_in_place", {"operation": effect.operation}, effect.effect_id)
                continue

            contract = self._contract(effect)
            if contract is None:
                message = "no approved contract was pinned to this action, so it cannot be undone automatically"
                ledger.mark_undo_failed(effect.effect_id, message)
                report.failed.append(_brief(effect, reason=message))
                break

            ctx = self._context(effect)
            if not self._invariants(contract, ctx, settle=False):
                ledger.record_event(run_id, "already_recovered", {"operation": effect.operation}, effect.effect_id)
                ledger.mark_undone(effect.effect_id, {"already_recovered": True})
                report.undone.append(_brief(effect, already_recovered=True))
                continue

            ledger.record_event(run_id, "undo_intent",
                                {"operation": effect.operation, "steps": [s.operation for s in contract.undo]},
                                effect.effect_id)
            error = ""
            for i, step in enumerate(contract.undo):
                try:
                    params = {k: resolve(v, ctx) for k, v in step.params.items()}
                except KeyError as exc:
                    error = (f"undo step {i} ({step.operation}) needs the value {exc} from the original result, "
                             "which is unknown because the response was lost")
                    break
                try:
                    self.runner(step.operation, params)
                except Exception as exc:
                    error = f"undo step {i} ({step.operation}) failed: {type(exc).__name__}: {exc}"
                    break
            if not error:
                problems = self._invariants(contract, ctx, settle=True)
                if problems:
                    error = "undo ran but the real state is not as required: " + "; ".join(problems)
            if error:
                ledger.mark_undo_failed(effect.effect_id, error)
                report.failed.append(_brief(effect, reason=error))
                break  # later effects may depend on this one: stop rather than risk an inconsistent state
            ledger.mark_undone(effect.effect_id, {"verified": True})
            report.undone.append(_brief(effect))

        for effect in ledger.unresolved_effects(run_id):
            report.unresolved.append(_brief(effect, status=effect.status))

        clean = not (report.failed or report.left_in_place or report.unresolved)
        report.status = "recovered" if clean else "needs_human"
        ledger.set_run_status(run_id, report.status)
        return report
