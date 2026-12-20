"""Fault injection for the demo world.

arm("payments.charge", "lose_response")  -> the charge HAPPENS, but the caller gets a timeout
arm("github.create_issue", "fail_before") -> nothing happens, the caller gets an error
Each armed fault fires `times` times, then disappears.
"""
import functools
from typing import Callable

MODES = {"fail_before", "lose_response"}
_armed: dict[str, list] = {}


class InjectedFailure(Exception):
    """The operation failed before doing anything."""


class InjectedTimeout(Exception):
    """The operation may have succeeded, but the response was lost."""


def arm(operation: str, mode: str, times: int = 1) -> None:
    if mode not in MODES:
        raise ValueError(f"unknown fault mode '{mode}'")
    _armed[operation] = [mode, times]


def clear() -> None:
    _armed.clear()


def _take(operation: str) -> str | None:
    entry = _armed.get(operation)
    if not entry:
        return None
    mode, times = entry
    if times <= 1:
        _armed.pop(operation, None)
    else:
        entry[1] = times - 1
    return mode


def faultable(operation: str) -> Callable:
    def decorator(fn: Callable) -> Callable:
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            mode = _take(operation)
            if mode == "fail_before":
                raise InjectedFailure(f"{operation}: injected failure before execution")
            result = fn(*args, **kwargs)
            if mode == "lose_response":
                raise InjectedTimeout(f"{operation}: injected timeout (the operation did run)")
            return result
        return wrapper
    return decorator
