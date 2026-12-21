"""The sandbox tester: runs a recovery contract against the demo world and
produces evidence. A contract is only 'validated' if every case passes.

Cases, in order:
  inputs available               the fixture can supply every declared input
  preconditions hold             the world is in the expected starting state
  action runs                    the forward action succeeds
  status check sees the effect   the status check can tell the action happened
  invariants fail before undo    the invariants really detect the difference
  undo runs                      every undo step executes
  invariants hold after undo     the world ends in an acceptable state
  no collateral changes          unrelated data is untouched, and restored data matches
"""
import re
import time
import uuid
from typing import Callable

from app.contracts.models import REF_PATTERN, Check, Contract, ContractState, Evidence, OperationCall
from app.sandbox.fixtures import FIXTURES, Fixture, Step
from app.world.registry import run_operation

_FX = re.compile(r"\$\{(unique|setup\.([a-z_0-9]+)\.([a-z_0-9]+))\}")


class _Stop(Exception):
    """Abort the remaining cases."""


def _fx(value, unique: str, setup: dict):
    if not isinstance(value, str):
        return value

    def sub(m):
        return unique if m.group(1) == "unique" else str(setup[m.group(2)][m.group(3)])
    return _FX.sub(sub, value)


def _fx_params(params: dict, unique: str, setup: dict) -> dict:
    return {k: _fx(v, unique, setup) for k, v in params.items()}


def _resolve(value, ctx: dict):
    if isinstance(value, str):
        m = REF_PATTERN.match(value)
        if m:
            return ctx[m.group(1)][m.group(2)]
    return value


def _same(a, b) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return str(a).lower() == str(b).lower()
    try:
        return float(a) == float(b)
    except (TypeError, ValueError):
        return str(a) == str(b)


def _holds(actual, op: str, expected) -> bool:
    if op == "exists":
        return actual is not None
    if op == "not_exists":
        return actual is None
    if op == "eq":
        return _same(actual, expected)
    if op == "ne":
        return not _same(actual, expected)
    try:
        a, e = float(actual), float(expected)
    except (TypeError, ValueError):
        return False
    return a >= e if op == "gte" else a <= e


def run_sandbox(contract: Contract, fixture: Fixture | None = None, *,
                runner: Callable = run_operation, settle_attempts: int = 4,
                settle_delay: float = 0.5) -> list[Evidence]:
    evidence: list[Evidence] = []

    def record(case: str, passed: bool, detail: str = "") -> bool:
        evidence.append(Evidence(case=case, passed=passed, detail=detail))
        return passed

    fixture = fixture or FIXTURES.get(contract.action.operation)
    if fixture is None:
        record("fixture available", False, f"no sandbox fixture for '{contract.action.operation}'")
        return evidence

    unique = uuid.uuid4().hex[:8]
    setup: dict[str, dict] = {}

    def check(chk: Check, ctx: dict, retry: bool = True) -> tuple[bool, str]:
        params = {k: _resolve(v, ctx) for k, v in chk.read.params.items()}
        expected = _resolve(chk.expect.value, ctx)
        detail = ""
        for attempt in range(settle_attempts if retry else 1):
            try:
                actual = runner(chk.read.operation, params).get(chk.expect.path)
            except Exception as exc:
                return False, f"{chk.read.operation} raised {type(exc).__name__}: {exc}"
            if _holds(actual, chk.expect.op, expected):
                return True, ""
            detail = (f"{chk.read.operation}.{chk.expect.path} was {actual!r}, "
                      f"expected {chk.expect.op} {expected!r}")
            if attempt + 1 < settle_attempts and retry:
                time.sleep(settle_delay)
        return False, detail

    def snapshot() -> list[dict]:
        out = []
        for read in fixture.unchanged:
            res = runner(read.operation, _fx_params(read.params, unique, setup))
            out.append({f: res.get(f) for f in read.fields})
        return out

    try:
        for step in fixture.setup:
            setup[step.bind] = runner(step.operation, _fx_params(step.params, unique, setup))

        inputs = {k: str(_fx(v, unique, setup)) for k, v in fixture.inputs.items()}
        missing = [n for n in contract.inputs if n not in inputs]
        if not record("inputs available", not missing, f"fixture lacks inputs {missing}" if missing else ""):
            raise _Stop
        ctx: dict = {"input": inputs, "result": {}}

        before = snapshot()

        failures = []
        for i, chk in enumerate(contract.preconditions):
            ok, detail = check(chk, ctx)
            if not ok:
                failures.append(f"preconditions[{i}]: {detail}")
        if not record("preconditions hold", not failures, "; ".join(failures)):
            raise _Stop

        try:
            ctx["result"] = runner(contract.action.operation,
                                   {k: _resolve(v, ctx) for k, v in contract.action.params.items()})
            record("action runs", True)
        except Exception as exc:
            record("action runs", False, f"{type(exc).__name__}: {exc}")
            raise _Stop

        if contract.status_check:
            ok, detail = check(contract.status_check, ctx)
            if not record("status check sees the effect", ok, detail):
                pass  # keep going: we still want to undo what happened

        if contract.undo:
            results = [check(c, ctx, retry=False) for c in contract.invariants]
            detected = any(not ok for ok, _ in results)
            record("invariants fail before undo", detected,
                   "" if detected else "every invariant already held before undoing, so none of them proves recovery")

            undo_error = ""
            for i, step in enumerate(contract.undo):
                try:
                    runner(step.operation, {k: _resolve(v, ctx) for k, v in step.params.items()})
                except Exception as exc:
                    undo_error = f"undo[{i}] {step.operation}: {type(exc).__name__}: {exc}"
                    break
            if not record("undo runs", not undo_error, undo_error):
                raise _Stop

            failures = []
            for i, chk in enumerate(contract.invariants):
                ok, detail = check(chk, ctx)
                if not ok:
                    failures.append(f"invariants[{i}]: {detail}")
            record("invariants hold after undo", not failures, "; ".join(failures))

            if fixture.unchanged:
                diff = ""
                for _ in range(max(settle_attempts, 1)):
                    after = snapshot()
                    diff = "" if after == before else f"before={before} after={after}"
                    if not diff:
                        break
                    time.sleep(settle_delay)
                record("no collateral changes", not diff, diff)
    except _Stop:
        pass
    except Exception as exc:  # setup or snapshot failed: the test itself could not run
        record("sandbox setup", False, f"{type(exc).__name__}: {exc}")
    finally:
        for step in fixture.cleanup:
            try:
                runner(step.operation, _fx_params(step.params, unique, setup))
            except Exception:
                pass
    return evidence


def apply_results(contract: Contract, evidence: list[Evidence]) -> Contract:
    """Return the contract with the evidence attached: validated if all passed, otherwise still a draft."""
    data = contract.model_dump()
    data["evidence"] = [e.model_dump() for e in evidence]
    data["state"] = ContractState.VALIDATED if evidence and all(e.passed for e in evidence) else ContractState.DRAFT
    data["approved_by"] = None
    return Contract.model_validate(data)
