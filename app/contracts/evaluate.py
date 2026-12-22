"""Shared logic for evaluating contract checks (used by the sandbox tester and the recovery engine)."""
import time
from typing import Callable

from app.contracts.models import REF_PATTERN, Check


def resolve(value, ctx: dict):
    """Replace ${input.x} / ${result.x} with real values; anything else is a literal."""
    if isinstance(value, str):
        m = REF_PATTERN.match(value)
        if m:
            return ctx[m.group(1)][m.group(2)]
    return value


def same(a, b) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return str(a).lower() == str(b).lower()
    try:
        return float(a) == float(b)
    except (TypeError, ValueError):
        return str(a) == str(b)


def holds(actual, op: str, expected) -> bool:
    if op == "exists":
        return actual is not None
    if op == "not_exists":
        return actual is None
    if op == "eq":
        return same(actual, expected)
    if op == "ne":
        return not same(actual, expected)
    try:
        a, e = float(actual), float(expected)
    except (TypeError, ValueError):
        return False
    return a >= e if op == "gte" else a <= e


def evaluate_check(chk: Check, ctx: dict, runner: Callable, *, attempts: int = 1, delay: float = 0.5,
                   sleep: Callable[[float], None] = time.sleep) -> tuple[bool, str]:
    """Run the read operation and compare. Retries a few times to ride out systems that lag behind writes."""
    try:
        params = {k: resolve(v, ctx) for k, v in chk.read.params.items()}
        expected = resolve(chk.expect.value, ctx)
    except KeyError as exc:
        return False, f"needs the value {exc}, which is not available (it came from a response that was lost)"
    detail = ""
    for attempt in range(max(attempts, 1)):
        try:
            actual = runner(chk.read.operation, params).get(chk.expect.path)
        except Exception as exc:
            return False, f"{chk.read.operation} raised {type(exc).__name__}: {exc}"
        if holds(actual, chk.expect.op, expected):
            return True, ""
        detail = f"{chk.read.operation}.{chk.expect.path} was {actual!r}, expected {chk.expect.op} {expected!r}"
        if attempt + 1 < attempts:
            sleep(delay)
    return False, detail
