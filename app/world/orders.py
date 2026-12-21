from app.world.db import connect
from app.world.errors import WorldError
from app.world.faults import faultable


@faultable("orders.create")
def create(order_ref: str, sku: str, qty) -> dict:
    try:
        qty = int(qty)
    except (TypeError, ValueError):
        raise WorldError(f"qty must be a whole number, got {qty!r}")
    if qty <= 0:
        raise WorldError("qty must be positive")
    with connect() as conn, conn.transaction():
        existing = conn.execute("SELECT order_id, status FROM world.orders WHERE order_ref=%s", (order_ref,)).fetchone()
        if existing:
            return dict(existing)
        if conn.execute("SELECT 1 FROM world.stock WHERE sku=%s", (sku,)).fetchone() is None:
            raise WorldError(f"unknown sku '{sku}'")
        return dict(conn.execute(
            "INSERT INTO world.orders (order_ref, sku, qty) VALUES (%s,%s,%s) RETURNING order_id, status",
            (order_ref, sku, qty)).fetchone())


@faultable("orders.cancel")
def cancel(order_ref: str) -> dict:
    with connect() as conn:
        row = conn.execute("UPDATE world.orders SET status='canceled' WHERE order_ref=%s RETURNING status",
                           (order_ref,)).fetchone()
    if row is None:
        raise WorldError(f"unknown order '{order_ref}'")
    return {"status": row["status"]}


@faultable("orders.get")
def get(order_ref: str) -> dict:
    with connect() as conn:
        row = conn.execute("SELECT status FROM world.orders WHERE order_ref=%s", (order_ref,)).fetchone()
    return {"exists": False, "status": None} if row is None else {"exists": True, "status": row["status"]}
