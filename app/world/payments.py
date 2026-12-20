"""A small payment simulator with Stripe-like behaviour (amounts are whole cents).

Stripe is not available in Nepal, so payments are simulated here. It keeps the
properties that matter for recovery: idempotency keys, refunds, status lookup,
and lost responses (see faults.py).
"""
import uuid

from app.world.db import connect
from app.world.errors import WorldError
from app.world.faults import faultable


def _int(value, name: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise WorldError(f"{name} must be a whole number, got {value!r}")


@faultable("payments.charge")
def charge(order_ref: str, amount, idempotency_key: str) -> dict:
    amount = _int(amount, "amount")
    if amount <= 0:
        raise WorldError("amount must be positive")
    with connect() as conn, conn.transaction():
        seen = conn.execute(
            "SELECT c.charge_id, c.amount, c.status FROM world.idempotency i "
            "JOIN world.charges c USING (charge_id) WHERE i.idempotency_key=%s FOR UPDATE OF c",
            (idempotency_key,),
        ).fetchone()
        if seen:  # a repeat of the same request: return the original result
            return dict(seen)
        if conn.execute("SELECT 1 FROM world.charges WHERE order_ref=%s", (order_ref,)).fetchone():
            raise WorldError(f"order '{order_ref}' has already been charged")
        charge_id = "ch_" + uuid.uuid4().hex[:12]
        conn.execute(
            "INSERT INTO world.charges (charge_id, order_ref, amount, status) VALUES (%s,%s,%s,'succeeded')",
            (charge_id, order_ref, amount),
        )
        conn.execute("INSERT INTO world.idempotency VALUES (%s,%s)", (idempotency_key, charge_id))
        return {"charge_id": charge_id, "amount": amount, "status": "succeeded"}


@faultable("payments.refund")
def refund(charge_id: str, amount) -> dict:
    amount = _int(amount, "amount")
    if amount <= 0:
        raise WorldError("amount must be positive")
    with connect() as conn, conn.transaction():
        row = conn.execute(
            "SELECT amount, refunded_amount FROM world.charges WHERE charge_id=%s FOR UPDATE", (charge_id,)
        ).fetchone()
        if row is None:
            raise WorldError(f"unknown charge '{charge_id}'")
        new_total = row["refunded_amount"] + amount
        if new_total > row["amount"]:
            raise WorldError("refund exceeds the amount charged")
        status = "refunded" if new_total == row["amount"] else "partially_refunded"
        conn.execute(
            "UPDATE world.charges SET refunded_amount=%s, status=%s WHERE charge_id=%s",
            (new_total, status, charge_id),
        )
        return {"refund_id": "re_" + uuid.uuid4().hex[:12], "amount": amount}


@faultable("payments.get_charge")
def get_charge(order_ref: str) -> dict:
    with connect() as conn:
        row = conn.execute(
            "SELECT charge_id, amount, refunded_amount, status FROM world.charges WHERE order_ref=%s", (order_ref,)
        ).fetchone()
    if row is None:
        return {"exists": False, "charge_id": None, "amount": None, "refunded_amount": None, "status": None}
    return {"exists": True, **row}
