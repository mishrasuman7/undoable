"""Baselines: how a resource looked right after our action, so a later outside change can be noticed.

The baseline is whatever the contract's status check reads (an order's status, a charge's refunded
amount, an issue's comment count ...). Before undoing, we read it again: if any field differs,
someone else changed it, and recovery must stop and ask instead of overwriting their work.
"""
import time
from typing import Callable

from app.contracts.evaluate import holds, resolve, same
from app.contracts.models import Check


def read_status(chk: Check, ctx: dict, runner: Callable, *, attempts: int = 1, delay: float = 0.5,
                sleep: Callable[[float], None] = time.sleep) -> tuple[bool, dict | None]:
    """Run the status check's read. Returns (the expectation held, the output).
    Waits and retries while the expectation does not yet hold, because a system may lag behind a write."""
    try:
        params = {k: resolve(v, ctx) for k, v in chk.read.params.items()}
        expected = resolve(chk.expect.value, ctx)
    except KeyError:
        return False, None
    output = None
    for attempt in range(max(attempts, 1)):
        try:
            output = runner(chk.read.operation, params)
        except Exception:
            return False, None
        if holds(output.get(chk.expect.path), chk.expect.op, expected):
            return True, output
        if attempt + 1 < attempts:
            sleep(delay)
    return False, output


def differences(baseline: dict, current: dict) -> list[str]:
    return [f"{k}: was {baseline[k]!r}, now {current.get(k)!r}" for k in baseline if not same(baseline[k], current.get(k))]
