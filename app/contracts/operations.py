"""Registry of every operation a recovery contract is allowed to use.

Contracts are data, not code. The engine only ever runs operations listed here.
Each operation is either a read (safe, no side effects) or a write.
Only writes marked undo_capable may appear inside an undo plan.
"""
from dataclasses import dataclass, field, replace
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
    # Repeating the call with the same parameters returns the same result and changes nothing more.
    # Verified by tests; recovery relies on it to learn the exact result of a call whose response was lost.
    idempotent: bool = False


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
                  ("exists", "issue_number", "state", "comment_count"), description="Find an issue by its marker"),
    # --- email (fake outbox) ---
    OperationSpec("email.send", "email", "write", ("order_ref", "to", "subject"),
                  ("email_id", "status"), description="Send an email (cannot be recalled)"),
    OperationSpec("email.get_status", "email", "read", ("order_ref",),
                  ("exists", "email_id", "status"), description="Check whether an email was sent"),
    # --- GitHub extras ---
    OperationSpec("github.reopen_issue", "github", "write", ("issue_number",),
                  ("issue_number", "state"), undo_capable=True, description="Reopen a closed issue"),
    OperationSpec("github.add_label", "github", "write", ("issue_number", "label"),
                  ("issue_number", "label"), description="Add a label to an issue"),
    OperationSpec("github.remove_label", "github", "write", ("issue_number", "label"),
                  ("issue_number",), undo_capable=True, description="Remove a label from an issue"),
    OperationSpec("github.has_label", "github", "read", ("issue_number", "label"),
                  ("exists",), description="Whether an issue has a label"),
    OperationSpec("github.add_comment", "github", "write", ("issue_number", "body"),
                  ("comment_id",), description="Comment on an issue"),
    OperationSpec("github.delete_comment", "github", "write", ("comment_id",),
                  ("comment_id",), undo_capable=True, description="Delete a comment"),
    OperationSpec("github.get_comment", "github", "read", ("comment_id",),
                  ("exists",), description="Whether a comment exists"),
    # --- orders (PostgreSQL) ---
    OperationSpec("orders.create", "postgres", "write", ("order_ref", "sku", "qty"),
                  ("order_id", "status"), description="Create an order record"),
    OperationSpec("orders.cancel", "postgres", "write", ("order_ref",),
                  ("status",), undo_capable=True, description="Cancel an order (the record stays, marked canceled)"),
    OperationSpec("orders.get", "postgres", "read", ("order_ref",),
                  ("exists", "status"), description="Look up an order"),
    # --- customers (PostgreSQL) ---
    OperationSpec("customers.update_email", "postgres", "write", ("customer_id", "new_email"),
                  ("customer_id", "previous_email", "email"), undo_capable=True,
                  description="Change a customer's email; returns the previous email"),
    OperationSpec("customers.get", "postgres", "read", ("customer_id",),
                  ("exists", "email"), description="Look up a customer"),
    # --- coupons (PostgreSQL) ---
    OperationSpec("coupons.apply", "postgres", "write", ("order_ref", "code"),
                  ("code",), description="Apply a coupon code to an order"),
    OperationSpec("coupons.remove", "postgres", "write", ("order_ref",),
                  ("removed",), undo_capable=True, description="Remove the coupon from an order"),
    OperationSpec("coupons.get", "postgres", "read", ("order_ref",),
                  ("exists", "code"), description="Look up the coupon on an order"),
    # --- loyalty points (PostgreSQL) ---
    OperationSpec("loyalty.award_points", "postgres", "write", ("customer_id", "points", "order_ref"),
                  ("award_id", "points_total"), description="Award loyalty points for an order"),
    OperationSpec("loyalty.revoke_points", "postgres", "write", ("order_ref",),
                  ("revoked_points",), undo_capable=True, description="Take back the points awarded for an order"),
    OperationSpec("loyalty.get_award", "postgres", "read", ("order_ref",),
                  ("exists", "points", "revoked"), description="Look up the points award for an order"),
    OperationSpec("loyalty.get_points", "postgres", "read", ("customer_id",),
                  ("points",), description="A customer's current points"),
)



IDEMPOTENT = {"inventory.reserve", "payments.charge", "orders.create", "loyalty.award_points"}
for _name in IDEMPOTENT:
    OPERATIONS[_name] = replace(OPERATIONS[_name], idempotent=True)


def get_operation(name: str) -> OperationSpec | None:
    return OPERATIONS.get(name)
