from app.world.db import connect
from app.world.errors import WorldError
from app.world.faults import faultable


def _int(value, name: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise WorldError(f"{name} must be a whole number, got {value!r}")


@faultable("inventory.reserve")
def reserve(sku: str, qty, order_ref: str) -> dict:
    qty = _int(qty, "qty")
    if qty <= 0:
        raise WorldError("qty must be positive")
    with connect() as conn, conn.transaction():
        existing = conn.execute(
            "SELECT reservation_id, sku, qty FROM world.reservations WHERE order_ref=%s", (order_ref,)
        ).fetchone()
        if existing:  # same order again: do not take stock twice
            return dict(existing)
        updated = conn.execute(
            "UPDATE world.stock SET available = available - %s WHERE sku=%s AND available >= %s RETURNING sku",
            (qty, sku, qty),
        ).fetchone()
        if updated is None:
            raise WorldError(f"insufficient stock or unknown sku '{sku}'")
        row = conn.execute(
            "INSERT INTO world.reservations (order_ref, sku, qty) VALUES (%s,%s,%s) "
            "RETURNING reservation_id, sku, qty", (order_ref, sku, qty),
        ).fetchone()
        return dict(row)


@faultable("inventory.release")
def release(order_ref: str) -> dict:
    with connect() as conn, conn.transaction():
        row = conn.execute(
            "SELECT reservation_id, sku, qty FROM world.reservations "
            "WHERE order_ref=%s AND status='held' FOR UPDATE", (order_ref,)
        ).fetchone()
        if row is None:
            return {"released_qty": 0}
        conn.execute("UPDATE world.stock SET available = available + %s WHERE sku=%s", (row["qty"], row["sku"]))
        conn.execute("UPDATE world.reservations SET status='released' WHERE reservation_id=%s", (row["reservation_id"],))
        return {"released_qty": row["qty"]}


@faultable("inventory.get_reservation")
def get_reservation(order_ref: str) -> dict:
    with connect() as conn:
        row = conn.execute("SELECT qty, status FROM world.reservations WHERE order_ref=%s", (order_ref,)).fetchone()
    if row is None:
        return {"exists": False, "qty": None, "status": None}
    return {"exists": True, "qty": row["qty"], "status": row["status"]}


@faultable("inventory.get_stock")
def get_stock(sku: str) -> dict:
    with connect() as conn:
        row = conn.execute("SELECT available FROM world.stock WHERE sku=%s", (sku,)).fetchone()
    if row is None:
        raise WorldError(f"unknown sku '{sku}'")
    return {"available": row["available"]}
