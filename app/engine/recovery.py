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
from app.engine.baseline import differences
from app.engine.report import build_report
from app.engine.verify import Verifier
from app.engine.resolve import OutcomeResolver, effect_context, pinned_contract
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
    conflicts: list[dict] = field(default_factory=list)  # someone else changed it: needs a person's decision
    overridden: list[dict] = field(default_factory=list)  # conflicts a named person chose to override
    document: dict | None = None  # the full recovery report, verified against the real systems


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
        self.verifier = Verifier(self.ledger, runner, attempts=settle_attempts, delay=settle_delay, sleep=sleep)
        self.resolver = OutcomeResolver(self.ledger, runner, attempts=resolve_attempts, delay=resolve_delay,
                                        sleep=sleep)

    # ---------- helpers ----------
    @staticmethod
    def _contract(effect: Effect) -> Contract | None:
        return pinned_contract(effect)

    @staticmethod
    def _context(effect: Effect) -> dict:
        return effect_context(effect)

    def _invariants(self, contract: Contract, ctx: dict, *, settle: bool) -> list[str]:
        problems = []
        for i, chk in enumerate(contract.invariants):
            ok, detail = evaluate_check(chk, ctx, self.runner, attempts=self.settle_attempts if settle else 1,
                                        delay=self.settle_delay, sleep=self.sleep)
            if not ok:
                problems.append(f"invariants[{i}]: {detail}")
        return problems

    def _conflict(self, effect: Effect, contract: Contract, ctx: dict) -> list[str]:
        """Differences between how the resource looked after our action and how it looks now."""
        if effect.baseline is None or contract.status_check is None:
            return ["no baseline was recorded, so it cannot be confirmed that nobody else changed this"]
        try:
            params = {k: resolve(v, ctx) for k, v in contract.status_check.read.params.items()}
            current = self.runner(contract.status_check.read.operation, params)
        except Exception as exc:
            return [f"could not read the current state: {type(exc).__name__}: {exc}"]
        return differences(effect.baseline, current)

    # ---------- the main entry point ----------
    def recover(self, run_id: str, *, override: dict[int, str] | None = None) -> RecoveryReport:
        """Undo a failed run. `override` maps an effect id to the NAME of a person who has decided that
        it may be undone even though someone else changed it since (their choice is recorded)."""
        self.ledger.get_run(run_id)
        lock = connect()
        try:
            got = lock.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0)) AS ok",
                               (f"recover:{run_id}",)).fetchone()["ok"]
            if not got:
                raise RecoveryBusy(f"run '{run_id}' is already being recovered")
            return self._recover_locked(run_id, override or {})
        finally:
            lock.close()  # closing the connection releases the lock

    def _recover_locked(self, run_id: str, override: dict[int, str]) -> RecoveryReport:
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

            changes = self._conflict(effect, contract, ctx)
            if changes:
                person = (override.get(effect.effect_id) or "").strip()
                if not person:
                    ledger.record_event(run_id, "conflict", {"operation": effect.operation, "differences": changes},
                                        effect.effect_id)
                    report.conflicts.append(_brief(effect, differences=changes))
                    break  # older effects may depend on this one: ask before going any further
                ledger.record_event(run_id, "conflict_overridden", {"operation": effect.operation, "by": person,
                                    "differences": changes}, effect.effect_id)
                report.overridden.append(_brief(effect, by=person, differences=changes))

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

        clean = not (report.failed or report.left_in_place or report.unresolved or report.conflicts)
        report.status = "recovered" if clean else "needs_human"

        # final, independent check: read the real systems again and compare with what the ledger believes
        verification = self.verifier.verify_run(run_id)
        if report.status == "recovered" and not verification.fully_recovered:
            report.status = "needs_human"
            ledger.record_event(run_id, "verification_failed",
                                {"mismatches": [m.summary for m in verification.mismatches]})
        ledger.set_run_status(run_id, report.status)
        report.document = build_report(ledger, run_id, verification)
        ledger.record_event(run_id, "recovery_report", report.document)
        return report
