"""Settles effects whose outcome is unknown: did the action happen or not?

An effect is 'unknown' after a lost response, or still 'intended' after a crash.
The contract's status check answers the question, with patience: a system that has
not shown the change yet may only be lagging, so 'not seen' is only believed after
several checks. 'Seen' is believed at once.

When the action did happen, we need its result (an id, say) so it can be undone:
  - an idempotent operation is simply repeated with the SAME parameters and idempotency key,
    which returns the original result and cannot do the thing twice
  - otherwise the matching fields are taken from what the status check read
A result that cannot be recovered either way is reported honestly when undo needs it.
"""
import time
from typing import Callable

from app.contracts.evaluate import holds, resolve
from app.contracts.models import Contract, ContractState, load_contract
from app.contracts.operations import OPERATIONS
from app.ledger.store import Effect, Ledger


def pinned_contract(effect: Effect) -> Contract | None:
    """The approved contract that authorised this effect, as it was when the action ran."""
    if not effect.contract_snapshot:
        return None
    contract = load_contract(effect.contract_snapshot)
    return contract if contract.state == ContractState.APPROVED else None


def effect_context(effect: Effect) -> dict:
    """Values a contract's ${input.x} and ${result.x} refer to, for an effect that already ran."""
    inputs = dict(effect.inputs or {})
    inputs.setdefault("idempotency_key", effect.idempotency_key)
    result = {k: v for k, v in (effect.result or {}).items() if k != "undo"}
    return {"input": inputs, "result": result}


class OutcomeResolver:
    def __init__(self, ledger: Ledger, runner: Callable, *, attempts: int = 5, delay: float = 1.0,
                 sleep: Callable[[float], None] = time.sleep):
        self.ledger = ledger
        self.runner = runner
        self.attempts = attempts
        self.delay = delay
        self.sleep = sleep

    def resolve_all(self, run_id: str) -> list[dict]:
        return [self.resolve(e) for e in self.ledger.unresolved_effects(run_id)]

    def resolve(self, effect: Effect) -> dict:
        record = {"seq": effect.seq, "operation": effect.operation, "effect_id": effect.effect_id}
        contract = pinned_contract(effect)
        if contract is None or contract.status_check is None:
            return {**record, "outcome": "unresolved", "reason": "no approved contract with a status check"}

        inputs = dict(effect.inputs or {})
        inputs.setdefault("idempotency_key", effect.idempotency_key)
        ctx = {"input": inputs, "result": {}}
        chk = contract.status_check
        try:
            params = {k: resolve(v, ctx) for k, v in chk.read.params.items()}
            expected = resolve(chk.expect.value, ctx)
        except KeyError as exc:
            return {**record, "outcome": "unresolved", "reason": f"status check needs missing value {exc}"}

        seen_output, checks = None, 0
        for attempt in range(self.attempts):
            checks += 1
            try:
                output = self.runner(chk.read.operation, params)
            except Exception as exc:
                return {**record, "outcome": "unresolved", "reason": f"status check failed: {type(exc).__name__}: {exc}"}
            if holds(output.get(chk.expect.path), chk.expect.op, expected):
                seen_output = output
                break
            if attempt + 1 < self.attempts:
                self.sleep(self.delay)

        if seen_output is None:
            self.ledger.mark_failed(effect.effect_id, f"status check found no effect after {checks} checks")
            self.ledger.record_event(effect.run_id, "resolved", {"operation": effect.operation, "outcome":
                                     "did_not_happen", "checks": checks}, effect.effect_id)
            return {**record, "outcome": "did_not_happen", "checks": checks}

        result, method = self._result(effect, seen_output)
        self.ledger.mark_succeeded(effect.effect_id, result)
        self.ledger.set_baseline(effect.effect_id, seen_output)
        self.ledger.record_event(effect.run_id, "resolved", {"operation": effect.operation, "outcome": "happened",
                                 "method": method, "checks": checks}, effect.effect_id)
        return {**record, "outcome": "happened", "method": method, "checks": checks}

    def _result(self, effect: Effect, status_output: dict) -> tuple[dict, str]:
        spec = OPERATIONS[effect.operation]
        params_final = "pending" not in effect.params.values()  # not yet filled in => the call was never made
        if spec.idempotent and params_final:
            try:
                return dict(self.runner(effect.operation, dict(effect.params))), "safe repeat with the same key"
            except Exception:
                pass
        derived = {k: v for k, v in status_output.items() if k in spec.returns and v is not None}
        return derived, "read from the status check"
