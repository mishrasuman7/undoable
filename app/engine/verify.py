"""The verifier: checks the REAL systems against what the ledger believes.

It does not trust the ledger and it does not trust the recovery engine. For every action in a run it
reads the real systems again and decides:
  verified     the real state matches what the ledger says (undone, or never happened)
  outstanding  it matches, but the action is still in place (irreversible, or recovery is unfinished)
  mismatch     the ledger and the real world DISAGREE
  unverifiable it cannot be checked (no contract with checks was pinned to it)
A run is 'fully recovered' only if every action is verified as undone or as never having happened.
"""
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from app.contracts.evaluate import evaluate_check_detailed, resolve
from app.contracts.models import ActionClass, Check
from app.engine.resolve import effect_context, pinned_contract
from app.ledger.store import Effect, Ledger

OPS = {"eq": "==", "ne": "!=", "gte": ">=", "lte": "<=", "exists": "exists", "not_exists": "does not exist"}


@dataclass
class CheckResult:
    description: str
    passed: bool
    observed: Any = None
    detail: str = ""


@dataclass
class EffectVerification:
    effect_id: int
    seq: int
    operation: str
    action_class: str | None
    ledger_status: str
    expectation: str          # what the real world should look like if the ledger is right
    verdict: str              # verified | outstanding | mismatch | unverifiable
    summary: str
    checks: list[CheckResult] = field(default_factory=list)


@dataclass
class RunVerification:
    run_id: str
    effects: list[EffectVerification]

    @property
    def mismatches(self) -> list[EffectVerification]:
        return [e for e in self.effects if e.verdict == "mismatch"]

    @property
    def consistent(self) -> bool:
        return not self.mismatches

    @property
    def fully_recovered(self) -> bool:
        return all(e.verdict == "verified" for e in self.effects)


def describe(chk: Check, ctx: dict) -> str:
    base = f"{chk.read.operation}.{chk.expect.path}"
    if chk.expect.op in ("exists", "not_exists"):
        return f"{base} {OPS[chk.expect.op]}"
    try:
        expected = resolve(chk.expect.value, ctx)
    except KeyError:
        expected = chk.expect.value
    return f"{base} {OPS[chk.expect.op]} {expected!r}"


class Verifier:
    def __init__(self, ledger: Ledger, runner: Callable, *, attempts: int = 4, delay: float = 0.5,
                 sleep: Callable[[float], None] = time.sleep):
        self.ledger = ledger
        self.runner = runner
        self.attempts = attempts
        self.delay = delay
        self.sleep = sleep

    def verify_run(self, run_id: str) -> RunVerification:
        self.ledger.get_run(run_id)
        return RunVerification(run_id, [self.verify_effect(e) for e in self.ledger.effects_for_run(run_id)])

    # ---------- one action ----------
    def _check(self, chk: Check, ctx: dict, attempts: int) -> CheckResult:
        ok, detail, observed = evaluate_check_detailed(chk, ctx, self.runner, attempts=attempts,
                                                       delay=self.delay, sleep=self.sleep)
        return CheckResult(describe(chk, ctx), ok, observed, detail)

    @staticmethod
    def _seen(checks: list[CheckResult]) -> str:
        return "; ".join(f"{c.description} (observed {c.observed!r})" for c in checks)

    def verify_effect(self, effect: Effect) -> EffectVerification:
        def make(expectation: str, verdict: str, summary: str, checks=None) -> EffectVerification:
            return EffectVerification(effect.effect_id, effect.seq, effect.operation, effect.action_class,
                                      effect.status, expectation, verdict, summary, checks or [])

        contract = pinned_contract(effect)
        if contract is None:
            return make("unknown", "unverifiable", "no approved contract is pinned to this action, so it cannot be checked")
        ctx = effect_context(effect)
        status_check, status = contract.status_check, effect.status

        if status == "undone":
            checks = [self._check(c, ctx, self.attempts) for c in contract.invariants]
            if checks and all(c.passed for c in checks):
                return make("recovered", "verified", "verified undone: " + self._seen(checks), checks)
            bad = "; ".join(c.detail for c in checks if not c.passed) or "it has no invariants to check"
            return make("recovered", "mismatch", f"the ledger says undone, but the real state disagrees: {bad}", checks)

        if status == "failed":
            if status_check is None:
                return make("never happened", "unverifiable", "failed, and the contract has no status check to confirm that")
            check = self._check(status_check, ctx, 1)
            if check.passed:
                return make("never happened", "mismatch",
                            f"the ledger says it never happened, but the real systems show it did: {self._seen([check])}", [check])
            return make("never happened", "verified", f"verified it never happened: {check.description} is false "
                        f"(observed {check.observed!r})", [check])

        if status in ("succeeded", "undo_failed"):
            if status_check is None:
                return make("still in place", "unverifiable", "the contract has no status check")
            check = self._check(status_check, ctx, self.attempts)
            irreversible = effect.action_class == ActionClass.IRREVERSIBLE.value
            expectation = "in place (irreversible)" if irreversible else "still in place (not yet undone)"
            if not check.passed:
                return make(expectation, "mismatch", f"the ledger says it is in place, but: {check.detail}", [check])
            note = "irreversible: cannot be undone" if irreversible else "recovery has not undone it yet"
            return make(expectation, "outstanding", f"in place as recorded ({note}): {self._seen([check])}", [check])

        # intended / unknown: nobody knows yet, so just look
        if status_check is None:
            return make("unsettled", "unverifiable", "outcome unknown and the contract has no status check")
        check = self._check(status_check, ctx, 1)
        seen = "the effect IS visible" if check.passed else "the effect is NOT visible"
        return make("unsettled", "outstanding", f"outcome still unknown; right now {seen}: {self._seen([check])}", [check])
