"""Registry of every operation a recovery contract is allowed to use.

Contracts are data, not code. The engine only ever runs operations listed here.
Each operation is either a read (safe, no side effects) or a write.
Only writes marked undo_capable may appear inside an undo plan.
"""
from dataclasses import dataclass, field
from typing import Literal


@dataclass(frozen=True)
class OperationSpec:
    name: str
    system: str
    kind: Literal["read", "write"]
    params: tuple[str, ...]
    returns: tuple[str, ...] = ()
    undo_capable: bool = False
    description: str = ""


def _ops(*specs: OperationSpec) -> dict[str, OperationSpec]:
    return {s.name: s for s in specs}


OPERATIONS: dict[str, OperationSpec] = _ops(
    # --- inventory (PostgreSQL) ---
    OperationSpec("inventory.reserve", "postgres", "write", ("sku", "qty", "order_ref"),
                  ("reservation_id", "sku", "qty"), description="Reserve stock for an order"),
    OperationSpec("inventory.release", "postgres", "write", ("order_ref",),
                  ("released_qty",), undo_capable=True, description="Release stock held for an order"),
    OperationSpec("inventory.get_reservation", "postgres", "read", ("order_ref",),
                  ("exists", "qty", "status"), description="Look up a reservation"),
    OperationSpec("inventory.get_stock", "postgres", "read", ("sku",),
                  ("available",), description="Current available stock"),
    # --- payments (simulated service) ---
    OperationSpec("payments.charge", "payments", "write", ("order_ref", "amount", "idempotency_key"),
                  ("charge_id", "amount", "status"), description="Charge a customer"),
    OperationSpec("payments.refund", "payments", "write", ("charge_id", "amount"),
                  ("refund_id", "amount"), undo_capable=True, description="Refund a charge"),
    OperationSpec("payments.get_charge", "payments", "read", ("order_ref",),
                  ("exists", "charge_id", "amount", "refunded_amount", "status"),
                  description="Look up a charge by order reference"),
    # --- GitHub (real test repository) ---
    OperationSpec("github.create_issue", "github", "write", ("title", "body", "marker"),
                  ("issue_number", "state"), description="Open an issue carrying a unique marker"),
    OperationSpec("github.close_issue", "github", "write", ("issue_number",),
                  ("issue_number", "state"), undo_capable=True, description="Close an issue"),
    OperationSpec("github.get_issue", "github", "read", ("issue_number",),
                  ("exists", "state", "comment_count"), description="Read an issue"),
    OperationSpec("github.find_issue_by_marker", "github", "read", ("marker",),
                  ("exists", "issue_number", "state"), description="Find an issue by its marker"),
    # --- email (fake outbox) ---
    OperationSpec("email.send", "email", "write", ("order_ref", "to", "subject"),
                  ("email_id", "status"), description="Send an email (cannot be recalled)"),
    OperationSpec("email.get_status", "email", "read", ("order_ref",),
                  ("exists", "email_id", "status"), description="Check whether an email was sent"),
)


def get_operation(name: str) -> OperationSpec | None:
    return OPERATIONS.get(name)
