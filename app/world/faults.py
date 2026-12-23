"""Fault injection for the demo world.

arm("payments.charge", "lose_response")  -> the charge HAPPENS, but the caller gets a timeout
arm("github.create_issue", "fail_before") -> nothing happens, the caller gets an error
arm("payments.refund", "crash_after")    -> the refund HAPPENS, then the whole process dies (like kill -9)
arm("payments.refund", "crash_before")   -> the process dies just before the refund
Each armed fault fires `times` times, then disappears.

A separate process can be armed with an environment variable, for example
UNDOABLE_FAULTS="payments.refund=crash_after,email.send=fail_before:2"
"""
import functools
import os
from typing import Callable

MODES = {"fail_before", "lose_response", "crash_before", "crash_after"}
_armed: dict[str, list] = {}
_role: str | None = None  # set when faults armed in the database should be honoured by this process
CRASHES = ("crash_before", "crash_after")


class InjectedFailure(Exception):
    """The operation failed before doing anything."""


class InjectedTimeout(Exception):
    """The operation may have succeeded, but the response was lost."""


def arm(operation: str, mode: str, times: int = 1) -> None:
    if mode not in MODES:
        raise ValueError(f"unknown fault mode '{mode}'")
    _armed[operation] = [mode, times]


def arm_from_env(var: str = "UNDOABLE_FAULTS") -> list[str]:
    """Arm faults listed in an environment variable. Returns what was armed."""
    armed = []
    for item in filter(None, (x.strip() for x in os.environ.get(var, "").split(","))):
        operation, _, rest = item.partition("=")
        mode, _, times = rest.partition(":")
        arm(operation.strip(), mode.strip(), int(times) if times else 1)
        armed.append(item)
    return armed


def clear() -> None:
    _armed.clear()


def enable_persistent(role: str) -> None:
    """Honour faults armed in the database. Hard crashes are only honoured when role == 'worker',
    so arming a crash can never take down the web server."""
    global _role
    _role = role


def disable_persistent() -> None:
    global _role
    _role = None


def arm_persistent(operation: str, mode: str, times: int = 1) -> int:
    from app.world.db import connect
    if mode not in MODES:
        raise ValueError(f"unknown fault mode '{mode}'")
    with connect() as conn:
        return conn.execute("INSERT INTO ledger.faults (operation, mode, remaining) VALUES (%s,%s,%s) RETURNING fault_id",
                            (operation, mode, times)).fetchone()["fault_id"]


def list_persistent() -> list[dict]:
    from app.world.db import connect
    with connect() as conn:
        return conn.execute("SELECT fault_id, operation, mode, remaining FROM ledger.faults "
                            "WHERE remaining > 0 ORDER BY fault_id").fetchall()


def clear_persistent() -> None:
    from app.world.db import connect
    with connect() as conn:
        conn.execute("DELETE FROM ledger.faults")


def _take_persistent(operation: str) -> str | None:
    from app.world.db import connect
    skip = "" if _role == "worker" else "AND mode NOT IN ('crash_before', 'crash_after')"
    try:
        with connect() as conn:
            row = conn.execute(
                "UPDATE ledger.faults SET remaining = remaining - 1 WHERE fault_id = ("
                f"SELECT fault_id FROM ledger.faults WHERE operation=%s AND remaining > 0 {skip} "
                "ORDER BY fault_id LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING mode", (operation,)).fetchone()
    except Exception:
        return None  # a missing table must never break a real operation
    return row["mode"] if row else None


def _take(operation: str) -> str | None:
    entry = _armed.get(operation)
    if not entry:
        return _take_persistent(operation) if _role else None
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
            if mode == "crash_before":
                os._exit(137)
            if mode == "fail_before":
                raise InjectedFailure(f"{operation}: injected failure before execution")
            result = fn(*args, **kwargs)
            if mode == "crash_after":
                os._exit(137)
            if mode == "lose_response":
                raise InjectedTimeout(f"{operation}: injected timeout (the operation did run)")
            return result
        return wrapper
    return decorator
