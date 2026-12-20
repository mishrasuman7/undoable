"""A fake email outbox. 'Sending' writes a row; nothing leaves the machine.
An email can never be recalled once sent, which is the point."""
from app.world.db import connect
from app.world.faults import faultable


@faultable("email.send")
def send(order_ref: str, to: str, subject: str) -> dict:
    with connect() as conn:
        row = conn.execute(
            "INSERT INTO world.emails (order_ref, to_addr, subject) VALUES (%s,%s,%s) RETURNING email_id, status",
            (order_ref, to, subject),
        ).fetchone()
    return dict(row)


@faultable("email.get_status")
def get_status(order_ref: str) -> dict:
    with connect() as conn:
        row = conn.execute(
            "SELECT email_id, status FROM world.emails WHERE order_ref=%s ORDER BY email_id DESC LIMIT 1",
            (order_ref,),
        ).fetchone()
    if row is None:
        return {"exists": False, "email_id": None, "status": None}
    return {"exists": True, **row}
