"""The action gateway: the only door an agent's actions go through.

For every action it decides ALLOW, NEEDS_APPROVAL or BLOCK using fixed rules, writes the
intent to the ledger BEFORE the call, runs the operation, and records what happened.

Rules (see Policy):
  - unknown operations are blocked
  - reads are allowed and not recorded (no side effects)
  - a write needs an APPROVED contract; draft, validated or rejected contracts are not enough
  - the caller must supply exactly the inputs the contract declares
  - irreversible actions, and values over a limit, need a named human's approval
  - nothing may follow an irreversible action in the same run
"""
import json
import time
from dataclasses import dataclass, field
from typing import Callable

import httpx

from app.contracts.models import REF_PATTERN, ActionClass, Contract, ContractState
from app.contracts.operations import OPERATIONS
from app.contracts.store import ContractStore
from app.engine.baseline import read_status
from app.gateway.policy import Policy
from app.ledger.store import Effect, Ledger
from app.world import faults
from app.world.registry import IMPLEMENTATIONS, run_operation

AUTO_KEY = "idempotency_key"


@dataclass
class Decision:
    verdict: str                        # "allow" | "block" | "needs_approval"
    reason: str = ""
    contract: Contract | None = None
    reasons: list[str] = field(default_factory=list)


@dataclass
class ExecResult:
    status: str                         # done | blocked | needs_approval | failed | unknown
    reason: str = ""
    result: dict | None = None
    effect: Effect | None = None


def classify_exception(exc: Exception) -> str:
    """'unknown' when the action may have happened anyway (lost response), otherwise 'failed'."""
    if isinstance(exc, (faults.InjectedTimeout, httpx.TransportError)):
        return "unknown"
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code >= 500:
        return "unknown"
    return "failed"


def resolve_params(contract: Contract, inputs: dict, auto: dict | None = None) -> dict:
    values = {**inputs, **(auto or {})}
    out = {}
    for key, raw in contract.action.params.items():
        m = REF_PATTERN.match(raw)
        out[key] = values[m.group(2)] if m and m.group(1) == "input" else raw
    return out


class Gateway:
    def __init__(self, store: ContractStore | None = None, ledger: Ledger | None = None,
                 policy: Policy | None = None, runner: Callable = run_operation,
                 baseline_attempts: int = 5, baseline_delay: float = 0.5,
                 sleep: Callable[[float], None] = time.sleep):
        self.store = store or ContractStore()
        self.ledger = ledger or Ledger()
        self.policy = policy or Policy()
        self.runner = runner
        self.baseline_attempts = baseline_attempts
        self.baseline_delay = baseline_delay
        self.sleep = sleep

    # ---------- deciding ----------
    def evaluate(self, run_id: str, operation: str, inputs: dict) -> Decision:
        spec = OPERATIONS.get(operation)
        if spec is None or operation not in IMPLEMENTATIONS:
            return Decision("block", f"unknown operation '{operation}'")
        if spec.kind == "read":
            return Decision("allow", "read-only operations need no contract")

        contract = self.store.get(operation)
        if contract is None:
            return Decision("block", f"no contract exists for '{operation}'")
        if contract.state != ContractState.APPROVED:
            return Decision("block", f"the contract for '{operation}' is {contract.state.value}, not approved",
                            contract)

        declared = set(contract.inputs)
        auto = {AUTO_KEY} if AUTO_KEY in declared and AUTO_KEY in spec.params else set()
        given = set(inputs)
        missing, extra = declared - given - auto, given - declared
        if missing or extra:
            return Decision("block", f"inputs do not match the contract (missing={sorted(missing)}, "
                                     f"unexpected={sorted(extra)})", contract)

        if self.policy.block_after_irreversible:
            for e in self.ledger.effects_for_run(run_id):
                if e.action_class == ActionClass.IRREVERSIBLE.value and e.status in ("succeeded", "unknown"):
                    return Decision("block", f"'{e.operation}' is irreversible and already ran in this run; "
                                             "nothing after it could be rolled back with it", contract)

        reasons = []
        if contract.action_class == ActionClass.IRREVERSIBLE:
            reasons.append(f"'{operation}' is irreversible and cannot be undone")
        params = resolve_params(contract, inputs, {k: "auto" for k in auto})
        for key, limit in self.policy.numeric_limits.items():
            op, param = key.rsplit(".", 1)
            if op == operation and param in params:
                try:
                    if float(params[param]) > limit:
                        reasons.append(f"{param} {params[param]} is over the limit of {limit}")
                except (TypeError, ValueError):
                    return Decision("block", f"{param} must be a number", contract)
        if reasons:
            return Decision("needs_approval", "; ".join(reasons), contract, reasons)
        return Decision("allow", "approved contract and within policy", contract)

    # ---------- doing ----------
    def execute(self, run_id: str, operation: str, inputs: dict, *, approved_by: str | None = None) -> ExecResult:
        self.ledger.get_run(run_id)  # raises for an unknown run
        decision = self.evaluate(run_id, operation, inputs)

        if decision.verdict == "block":
            self.ledger.record_event(run_id, "blocked", {"operation": operation, "reason": decision.reason,
                                                         "inputs": inputs})
            return ExecResult("blocked", decision.reason)

        if OPERATIONS[operation].kind == "read":
            try:
                return ExecResult("done", result=self.runner(operation, dict(inputs)))
            except Exception as exc:
                return ExecResult("failed", f"{type(exc).__name__}: {exc}")

        if decision.verdict == "needs_approval":
            if not (approved_by and approved_by.strip()):
                self.ledger.record_event(run_id, "approval_requested",
                                         {"operation": operation, "reason": decision.reason, "inputs": inputs})
                return ExecResult("needs_approval", decision.reason)
            self.ledger.record_event(run_id, "approval_granted",
                                     {"operation": operation, "by": approved_by.strip(), "reason": decision.reason})

        contract = decision.contract
        spec = OPERATIONS[operation]
        auto_needed = AUTO_KEY in contract.inputs and AUTO_KEY in spec.params and AUTO_KEY not in inputs

        # 1. write the intent BEFORE doing anything
        effect = self.ledger.record_intent(
            run_id, operation, resolve_params(contract, inputs, {AUTO_KEY: "pending"} if auto_needed else None),
            contract_id=contract.id, inputs=inputs, action_class=contract.action_class.value,
        contract_snapshot=json.loads(contract.model_dump_json()))
        # 2. the effect's own key makes a retry safe: the same effect always sends the same key
        params = resolve_params(contract, inputs, {AUTO_KEY: effect.idempotency_key} if auto_needed else None)
        if auto_needed:
            effect = self.ledger.update_intent_params(effect.effect_id, params)

        # 3. do it, then record what happened
        try:
            result = self.runner(operation, params)
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            if classify_exception(exc) == "unknown":
                effect = self.ledger.mark_unknown(effect.effect_id, message)
                return ExecResult("unknown", message, effect=effect)
            effect = self.ledger.mark_failed(effect.effect_id, message)
            return ExecResult("failed", message, effect=effect)
        effect = self.ledger.mark_succeeded(effect.effect_id, result)
        self._capture_baseline(effect, contract, inputs)
        return ExecResult("done", result=result, effect=effect)

    def _capture_baseline(self, effect: Effect, contract: Contract, inputs: dict) -> None:
        """Record how the resource looks right after our action, once the system shows the change."""
        if contract.status_check is None:
            return
        ctx = {"input": {"idempotency_key": effect.idempotency_key, **inputs}, "result": {}}
        held, output = read_status(contract.status_check, ctx, self.runner, attempts=self.baseline_attempts,
                                   delay=self.baseline_delay, sleep=self.sleep)
        if held and output is not None:
            self.ledger.set_baseline(effect.effect_id, output)
        else:
            self.ledger.record_event(effect.run_id, "baseline_missing", {"operation": effect.operation},
                                     effect.effect_id)
