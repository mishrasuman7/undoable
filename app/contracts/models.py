"""Recovery contract schema (Step 1).

A contract describes ONE forward action and exactly how to recover from it:
what must hold first, how to undo it, how to tell whether it happened,
what must be true after recovery, and the test evidence behind it.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.contracts.operations import OPERATIONS

REF_PATTERN = re.compile(r"^\$\{(input|result)\.([a-z_][a-z0-9_]*)\}$")


class ActionClass(str, Enum):
    REVERSIBLE = "reversible"      # exact undo exists
    COMPENSABLE = "compensable"    # effect can be offset, not erased (e.g. refund)
    IRREVERSIBLE = "irreversible"  # cannot be undone (e.g. email sent)


class ContractState(str, Enum):
    DRAFT = "draft"
    VALIDATED = "validated"  # passed its sandbox tests
    APPROVED = "approved"    # a person signed it off
    REJECTED = "rejected"


ALLOWED_TRANSITIONS: dict[ContractState, set[ContractState]] = {
    ContractState.DRAFT: {ContractState.VALIDATED, ContractState.REJECTED},
    ContractState.VALIDATED: {ContractState.APPROVED, ContractState.REJECTED, ContractState.DRAFT},
    ContractState.APPROVED: {ContractState.DRAFT, ContractState.REJECTED},
    ContractState.REJECTED: {ContractState.DRAFT},
}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OperationCall(Strict):
    operation: str
    # values are literals or references like ${input.sku} / ${result.charge_id}
    params: dict[str, str] = Field(default_factory=dict)


class Expectation(Strict):
    path: str                       # a field the read operation returns
    op: str                         # eq, ne, exists, not_exists, gte, lte
    value: str | int | float | bool | None = None

    @model_validator(mode="after")
    def _check_op(self) -> "Expectation":
        if self.op not in {"eq", "ne", "exists", "not_exists", "gte", "lte"}:
            raise ValueError(f"unknown expectation op '{self.op}'")
        if self.op in {"eq", "ne", "gte", "lte"} and self.value is None:
            raise ValueError(f"expectation op '{self.op}' needs a value")
        return self


class Check(Strict):
    """Run a read operation and compare one returned field with an expectation."""
    read: OperationCall
    expect: Expectation


class Evidence(Strict):
    case: str
    passed: bool
    detail: str = ""
    ran_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class Contract(Strict):
    id: str = Field(pattern=r"^[a-z][a-z0-9_.-]*$")
    version: int = Field(default=1, ge=1)
    description: str
    action: OperationCall
    inputs: list[str] = Field(default_factory=list)  # names the agent supplies
    action_class: ActionClass
    preconditions: list[Check] = Field(default_factory=list)
    status_check: Check | None = None      # how to find out if the action happened
    undo: list[OperationCall] = Field(default_factory=list)
    invariants: list[Check] = Field(default_factory=list)  # must hold after recovery
    evidence: list[Evidence] = Field(default_factory=list)
    state: ContractState = ContractState.DRAFT
    approved_by: str | None = None

    # ---------- helpers ----------
    @staticmethod
    def _refs(call: OperationCall) -> list[tuple[str, str]]:
        out = []
        for v in call.params.values():
            m = REF_PATTERN.match(v)
            if m:
                out.append((m.group(1), m.group(2)))
            elif "${" in v:
                raise ValueError(f"malformed reference '{v}'")
        return out

    def _check_call(self, call: OperationCall, *, where: str, kind: str | None,
                    allow_result: bool, undo_only: bool = False) -> None:
        spec = OPERATIONS.get(call.operation)
        if spec is None:
            raise ValueError(f"{where}: unknown operation '{call.operation}'")
        if kind and spec.kind != kind:
            raise ValueError(f"{where}: '{call.operation}' must be a {kind} operation")
        if undo_only and not spec.undo_capable:
            raise ValueError(f"{where}: '{call.operation}' is not allowed in an undo plan")
        missing = set(spec.params) - set(call.params)
        extra = set(call.params) - set(spec.params)
        if missing or extra:
            raise ValueError(f"{where}: parameters for '{call.operation}' wrong "
                             f"(missing={sorted(missing)}, unexpected={sorted(extra)})")
        action_spec = OPERATIONS[self.action.operation]
        for source, name in self._refs(call):
            if source == "input" and name not in self.inputs:
                raise ValueError(f"{where}: ${{input.{name}}} is not a declared input")
            if source == "result":
                if not allow_result:
                    raise ValueError(f"{where}: result references are not available here")
                if name not in action_spec.returns:
                    raise ValueError(f"{where}: '{self.action.operation}' does not return '{name}'")

    def _check_expectation(self, chk: Check, where: str, allow_result: bool = False) -> None:
        spec = OPERATIONS[chk.read.operation]
        if chk.expect.path not in spec.returns:
            raise ValueError(f"{where}: '{chk.read.operation}' does not return '{chk.expect.path}'")
        value = chk.expect.value
        if isinstance(value, str) and "${" in value:
            m = REF_PATTERN.match(value)
            if not m:
                raise ValueError(f"{where}: malformed reference '{value}'")
            source, name = m.groups()
            if source == "input" and name not in self.inputs:
                raise ValueError(f"{where}: ${{input.{name}}} is not a declared input")
            if source == "result":
                if not allow_result:
                    raise ValueError(f"{where}: result references are not available here")
                if name not in OPERATIONS[self.action.operation].returns:
                    raise ValueError(f"{where}: '{self.action.operation}' does not return '{name}'")

    # ---------- validation ----------
    @model_validator(mode="after")
    def _validate(self) -> "Contract":
        # the forward action must be a write
        self._check_call(self.action, where="action", kind="write", allow_result=False)

        for i, c in enumerate(self.preconditions):
            self._check_call(c.read, where=f"preconditions[{i}]", kind="read", allow_result=False)
            self._check_expectation(c, f"preconditions[{i}]")
        if self.status_check:
            self._check_call(self.status_check.read, where="status_check", kind="read", allow_result=False)
            self._check_expectation(self.status_check, "status_check")
        for i, step in enumerate(self.undo):
            self._check_call(step, where=f"undo[{i}]", kind="write", allow_result=True, undo_only=True)
        for i, c in enumerate(self.invariants):
            self._check_call(c.read, where=f"invariants[{i}]", kind="read", allow_result=True)
            self._check_expectation(c, f"invariants[{i}]", allow_result=True)

        if self.action_class == ActionClass.IRREVERSIBLE:
            if self.undo:
                raise ValueError("an irreversible contract must not define undo steps")
        else:
            if not self.undo:
                raise ValueError(f"a {self.action_class.value} contract needs at least one undo step")
            if not self.invariants:
                raise ValueError("a recoverable contract needs at least one invariant")
            if self.status_check is None:
                raise ValueError("a recoverable contract needs a status_check")

        if self.state in {ContractState.VALIDATED, ContractState.APPROVED}:
            if not self.evidence:
                raise ValueError(f"a {self.state.value} contract needs test evidence")
            if not all(e.passed for e in self.evidence):
                raise ValueError(f"a {self.state.value} contract cannot have failed evidence")
        if self.state == ContractState.APPROVED and not self.approved_by:
            raise ValueError("an approved contract needs approved_by")
        return self


def transition(contract: Contract, new_state: ContractState, *, approved_by: str | None = None) -> Contract:
    """Return a copy of the contract in a new state, enforcing allowed moves and re-validating."""
    if new_state not in ALLOWED_TRANSITIONS[contract.state]:
        raise ValueError(f"cannot move from {contract.state.value} to {new_state.value}")
    data = contract.model_dump()
    data["state"] = new_state
    if new_state == ContractState.APPROVED:
        data["approved_by"] = approved_by
    elif new_state in {ContractState.DRAFT, ContractState.REJECTED}:
        data["approved_by"] = None
    return Contract.model_validate(data)


def load_contract(raw: str | bytes | dict[str, Any]) -> Contract:
    if isinstance(raw, dict):
        return Contract.model_validate(raw)
    return Contract.model_validate_json(raw)
