from app.world.db import connect
from app.world.errors import WorldError
from app.world.faults import faultable


@faultable("loyalty.award_points")
def award_points(customer_id: str, points, order_ref: str) -> dict:
    try:
        points = int(points)
    except (TypeError, ValueError):
        raise WorldError(f"points must be a whole number, got {points!r}")
    if points <= 0:
        raise WorldError("points must be positive")
    with connect() as conn, conn.transaction():
        existing = conn.execute("SELECT award_id, customer_id FROM world.loyalty_awards WHERE order_ref=%s",
                                (order_ref,)).fetchone()
        if existing:  # same order again: do not award twice
            total = conn.execute("SELECT points FROM world.loyalty WHERE customer_id=%s",
                                 (existing["customer_id"],)).fetchone()["points"]
            return {"award_id": existing["award_id"], "points_total": total}
        row = conn.execute("UPDATE world.loyalty SET points = points + %s WHERE customer_id=%s RETURNING points",
                           (points, customer_id)).fetchone()
        if row is None:
            raise WorldError(f"unknown customer '{customer_id}'")
        award = conn.execute(
            "INSERT INTO world.loyalty_awards (order_ref, customer_id, points) VALUES (%s,%s,%s) RETURNING award_id",
            (order_ref, customer_id, points)).fetchone()
        return {"award_id": award["award_id"], "points_total": row["points"]}


@faultable("loyalty.revoke_points")
def revoke_points(order_ref: str) -> dict:
    with connect() as conn, conn.transaction():
        row = conn.execute("SELECT award_id, customer_id, points FROM world.loyalty_awards "
                           "WHERE order_ref=%s AND NOT revoked FOR UPDATE", (order_ref,)).fetchone()
        if row is None:
            return {"revoked_points": 0}
        conn.execute("UPDATE world.loyalty SET points = points - %s WHERE customer_id=%s",
                     (row["points"], row["customer_id"]))
        conn.execute("UPDATE world.loyalty_awards SET revoked=true WHERE award_id=%s", (row["award_id"],))
        return {"revoked_points": row["points"]}


@faultable("loyalty.get_award")
def get_award(order_ref: str) -> dict:
    with connect() as conn:
        row = conn.execute("SELECT points, revoked FROM world.loyalty_awards WHERE order_ref=%s",
                           (order_ref,)).fetchone()
    return {"exists": False, "points": None, "revoked": None} if row is None else {"exists": True, **row}


@faultable("loyalty.get_points")
def get_points(customer_id: str) -> dict:
    with connect() as conn:
        row = conn.execute("SELECT points FROM world.loyalty WHERE customer_id=%s", (customer_id,)).fetchone()
    if row is None:
        raise WorldError(f"unknown customer '{customer_id}'")
    return {"points": row["points"]}
