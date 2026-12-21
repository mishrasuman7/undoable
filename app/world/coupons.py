from app.world.db import connect
from app.world.errors import WorldError
from app.world.faults import faultable

VALID_CODES = {"WELCOME10", "SAVE5"}


@faultable("coupons.apply")
def apply(order_ref: str, code: str) -> dict:
    if code not in VALID_CODES:
        raise WorldError(f"unknown coupon code '{code}'")
    with connect() as conn, conn.transaction():
        if conn.execute("SELECT 1 FROM world.coupons WHERE order_ref=%s", (order_ref,)).fetchone():
            raise WorldError(f"order '{order_ref}' already has a coupon")
        conn.execute("INSERT INTO world.coupons VALUES (%s,%s)", (order_ref, code))
    return {"code": code}


@faultable("coupons.remove")
def remove(order_ref: str) -> dict:
    with connect() as conn:
        cur = conn.execute("DELETE FROM world.coupons WHERE order_ref=%s", (order_ref,))
    return {"removed": cur.rowcount}


@faultable("coupons.get")
def get(order_ref: str) -> dict:
    with connect() as conn:
        row = conn.execute("SELECT code FROM world.coupons WHERE order_ref=%s", (order_ref,)).fetchone()
    return {"exists": False, "code": None} if row is None else {"exists": True, "code": row["code"]}
