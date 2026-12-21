from app.world.db import connect
from app.world.errors import WorldError
from app.world.faults import faultable


@faultable("customers.update_email")
def update_email(customer_id: str, new_email: str) -> dict:
    with connect() as conn, conn.transaction():
        row = conn.execute("SELECT email FROM world.customers WHERE customer_id=%s FOR UPDATE",
                           (customer_id,)).fetchone()
        if row is None:
            raise WorldError(f"unknown customer '{customer_id}'")
        conn.execute("UPDATE world.customers SET email=%s WHERE customer_id=%s", (new_email, customer_id))
        return {"customer_id": customer_id, "previous_email": row["email"], "email": new_email}


@faultable("customers.get")
def get(customer_id: str) -> dict:
    with connect() as conn:
        row = conn.execute("SELECT email FROM world.customers WHERE customer_id=%s", (customer_id,)).fetchone()
    return {"exists": False, "email": None} if row is None else {"exists": True, "email": row["email"]}
