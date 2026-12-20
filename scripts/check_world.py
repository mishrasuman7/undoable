"""Step 2 check: runs every demo-world operation for real, then undoes it by hand.

Run from the project root:  python -m scripts.check_world
It resets ONLY the `world` schema in your local database, and creates then closes
one issue in your GitHub sandbox repository.
"""
import sys
import uuid

from app.world.db import reset_world
from app.world.registry import run_operation as op


def step(name: str, fn) -> bool:
    try:
        fn()
        print(f"PASS  {name}")
        return True
    except Exception as exc:
        print(f"FAIL  {name}: {type(exc).__name__}: {exc}")
        return False


def inventory_round_trip():
    op("inventory.reserve", {"sku": "WIDGET-1", "qty": "2", "order_ref": "live-1"})
    assert op("inventory.get_stock", {"sku": "WIDGET-1"})["available"] == 48
    op("inventory.release", {"order_ref": "live-1"})
    assert op("inventory.get_stock", {"sku": "WIDGET-1"})["available"] == 50


def payments_round_trip():
    c = op("payments.charge", {"order_ref": "live-1", "amount": "2500", "idempotency_key": "live-key"})
    again = op("payments.charge", {"order_ref": "live-1", "amount": "2500", "idempotency_key": "live-key"})
    assert c["charge_id"] == again["charge_id"], "idempotency failed"
    op("payments.refund", {"charge_id": c["charge_id"], "amount": "2500"})
    assert op("payments.get_charge", {"order_ref": "live-1"})["status"] == "refunded"


def email_round_trip():
    op("email.send", {"order_ref": "live-1", "to": "test@example.com", "subject": "Test"})
    assert op("email.get_status", {"order_ref": "live-1"})["status"] == "sent"


def github_round_trip():
    marker = "live-" + uuid.uuid4().hex[:8]
    created = op("github.create_issue", {"title": "Undoable live check", "body": "Safe to delete.", "marker": marker})
    found = op("github.find_issue_by_marker", {"marker": marker})
    assert found["exists"] and found["issue_number"] == created["issue_number"]
    op("github.close_issue", {"issue_number": str(created["issue_number"])})
    assert op("github.find_issue_by_marker", {"marker": marker})["state"] == "closed"


def main() -> int:
    reset_world()
    results = [
        step("inventory: reserve, then release", inventory_round_trip),
        step("payments: charge, repeat safely, then refund", payments_round_trip),
        step("email: send and check status", email_round_trip),
        step("github: create issue, find it, then close it", github_round_trip),
    ]
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
