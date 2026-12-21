import inspect

import pytest

from app.contracts.operations import OPERATIONS
from app.world import faults, github_world
from app.world.db import connect, reset_world
from app.world.errors import WorldError
from app.world.registry import IMPLEMENTATIONS, run_operation


@pytest.fixture()
def world():
    try:
        reset_world()
    except Exception as exc:  # database not running
        pytest.skip(f"PostgreSQL not available: {type(exc).__name__}")
    yield


def count(table: str, where: str = "true") -> int:
    with connect() as conn:
        return conn.execute(f"SELECT count(*) AS n FROM world.{table} WHERE {where}").fetchone()["n"]


# ---------- registry consistency (no database needed) ----------
def test_every_operation_has_an_implementation():
    assert set(OPERATIONS) == set(IMPLEMENTATIONS)


def test_implementation_parameters_match_the_registry():
    for name, spec in OPERATIONS.items():
        params = tuple(inspect.signature(IMPLEMENTATIONS[name]).parameters)
        assert params == spec.params, name


def test_run_operation_rejects_wrong_parameters():
    with pytest.raises(ValueError):
        run_operation("inventory.release", {"wrong": "x"})


# ---------- inventory ----------
def test_reserve_and_release(world):
    run_operation("inventory.reserve", {"sku": "WIDGET-1", "qty": "3", "order_ref": "o1"})
    assert run_operation("inventory.get_stock", {"sku": "WIDGET-1"})["available"] == 47
    assert run_operation("inventory.release", {"order_ref": "o1"})["released_qty"] == 3
    assert run_operation("inventory.get_stock", {"sku": "WIDGET-1"})["available"] == 50


def test_release_twice_is_harmless(world):
    run_operation("inventory.reserve", {"sku": "WIDGET-1", "qty": "3", "order_ref": "o1"})
    run_operation("inventory.release", {"order_ref": "o1"})
    assert run_operation("inventory.release", {"order_ref": "o1"})["released_qty"] == 0
    assert run_operation("inventory.get_stock", {"sku": "WIDGET-1"})["available"] == 50


def test_reserve_same_order_does_not_take_stock_twice(world):
    for _ in range(2):
        run_operation("inventory.reserve", {"sku": "GIZMO-3", "qty": "2", "order_ref": "o1"})
    assert run_operation("inventory.get_stock", {"sku": "GIZMO-3"})["available"] == 3


def test_reserve_insufficient_stock(world):
    with pytest.raises(WorldError):
        run_operation("inventory.reserve", {"sku": "GIZMO-3", "qty": "99", "order_ref": "o1"})
    assert run_operation("inventory.get_stock", {"sku": "GIZMO-3"})["available"] == 5


# ---------- payments ----------
def test_charge_and_full_refund(world):
    c = run_operation("payments.charge", {"order_ref": "o1", "amount": "2500", "idempotency_key": "k1"})
    r = run_operation("payments.refund", {"charge_id": c["charge_id"], "amount": "2500"})
    assert r["amount"] == 2500
    got = run_operation("payments.get_charge", {"order_ref": "o1"})
    assert got["status"] == "refunded" and got["refunded_amount"] == 2500


def test_same_idempotency_key_never_charges_twice(world):
    a = run_operation("payments.charge", {"order_ref": "o1", "amount": "2500", "idempotency_key": "k1"})
    b = run_operation("payments.charge", {"order_ref": "o1", "amount": "2500", "idempotency_key": "k1"})
    assert a["charge_id"] == b["charge_id"]
    assert count("charges") == 1


def test_second_charge_for_same_order_with_new_key_is_refused(world):
    run_operation("payments.charge", {"order_ref": "o1", "amount": "2500", "idempotency_key": "k1"})
    with pytest.raises(WorldError):
        run_operation("payments.charge", {"order_ref": "o1", "amount": "2500", "idempotency_key": "k2"})


def test_refund_cannot_exceed_charge(world):
    c = run_operation("payments.charge", {"order_ref": "o1", "amount": "1000", "idempotency_key": "k1"})
    run_operation("payments.refund", {"charge_id": c["charge_id"], "amount": "1000"})
    with pytest.raises(WorldError):
        run_operation("payments.refund", {"charge_id": c["charge_id"], "amount": "1"})


def test_partial_refund(world):
    c = run_operation("payments.charge", {"order_ref": "o1", "amount": "1000", "idempotency_key": "k1"})
    run_operation("payments.refund", {"charge_id": c["charge_id"], "amount": "400"})
    assert run_operation("payments.get_charge", {"order_ref": "o1"})["status"] == "partially_refunded"


def test_get_charge_when_missing(world):
    assert run_operation("payments.get_charge", {"order_ref": "nope"})["exists"] is False


# ---------- email ----------
def test_email_send_and_status(world):
    assert run_operation("email.get_status", {"order_ref": "o1"})["exists"] is False
    run_operation("email.send", {"order_ref": "o1", "to": "a@b.c", "subject": "Hi"})
    assert run_operation("email.get_status", {"order_ref": "o1"})["status"] == "sent"


# ---------- fault injection ----------
def test_fail_before_means_nothing_happened(world):
    faults.arm("payments.charge", "fail_before")
    with pytest.raises(faults.InjectedFailure):
        run_operation("payments.charge", {"order_ref": "o1", "amount": "1000", "idempotency_key": "k1"})
    assert count("charges") == 0


def test_lost_response_means_it_did_happen(world):
    faults.arm("payments.charge", "lose_response")
    with pytest.raises(faults.InjectedTimeout):
        run_operation("payments.charge", {"order_ref": "o1", "amount": "1000", "idempotency_key": "k1"})
    assert count("charges") == 1
    # a safe retry with the same key returns the original charge, no second one
    run_operation("payments.charge", {"order_ref": "o1", "amount": "1000", "idempotency_key": "k1"})
    assert count("charges") == 1


def test_fault_fires_only_once(world):
    faults.arm("email.send", "fail_before")
    with pytest.raises(faults.InjectedFailure):
        run_operation("email.send", {"order_ref": "o1", "to": "a@b.c", "subject": "Hi"})
    run_operation("email.send", {"order_ref": "o1", "to": "a@b.c", "subject": "Hi"})
    assert count("emails") == 1


# ---------- GitHub, against a fake GitHub ----------
def test_github_create_find_close(fake_github):
    created = run_operation("github.create_issue", {"title": "T", "body": "B", "marker": "order-1"})
    assert created["state"] == "open"
    found = run_operation("github.find_issue_by_marker", {"marker": "order-1"})
    assert found["exists"] and found["issue_number"] == created["issue_number"]
    run_operation("github.close_issue", {"issue_number": str(created["issue_number"])})
    assert run_operation("github.find_issue_by_marker", {"marker": "order-1"})["state"] == "closed"
    assert run_operation("github.get_issue", {"issue_number": str(created["issue_number"])})["exists"]


def test_github_create_waits_for_the_lagging_list(fake_github, monkeypatch):
    monkeypatch.setattr(github_world.time, "sleep", lambda _s: None)
    fake_github.hide_next_lists = 2
    run_operation("github.create_issue", {"title": "T", "body": "B", "marker": "order-9"})
    assert run_operation("github.find_issue_by_marker", {"marker": "order-9"})["exists"] is True


def test_github_find_when_missing(fake_github):
    assert run_operation("github.find_issue_by_marker", {"marker": "nope"})["exists"] is False


def test_github_get_missing_issue(fake_github):
    assert run_operation("github.get_issue", {"issue_number": "99"})["exists"] is False


def test_returned_fields_cover_the_registry(world, fake_github):
    """Every operation returns at least the fields the registry promises."""
    results = {
        "inventory.reserve": run_operation("inventory.reserve", {"sku": "WIDGET-1", "qty": "1", "order_ref": "o1"}),
        "inventory.get_reservation": run_operation("inventory.get_reservation", {"order_ref": "o1"}),
        "inventory.get_stock": run_operation("inventory.get_stock", {"sku": "WIDGET-1"}),
        "inventory.release": run_operation("inventory.release", {"order_ref": "o1"}),
    }
    c = run_operation("payments.charge", {"order_ref": "o1", "amount": "100", "idempotency_key": "k"})
    results["payments.charge"] = c
    results["payments.get_charge"] = run_operation("payments.get_charge", {"order_ref": "o1"})
    results["payments.refund"] = run_operation("payments.refund", {"charge_id": c["charge_id"], "amount": "100"})
    results["email.send"] = run_operation("email.send", {"order_ref": "o1", "to": "a@b.c", "subject": "s"})
    results["email.get_status"] = run_operation("email.get_status", {"order_ref": "o1"})
    issue = run_operation("github.create_issue", {"title": "T", "body": "B", "marker": "m"})
    results["github.create_issue"] = issue
    n = str(issue["issue_number"])
    results["github.get_issue"] = run_operation("github.get_issue", {"issue_number": n})
    results["github.find_issue_by_marker"] = run_operation("github.find_issue_by_marker", {"marker": "m"})
    results["github.close_issue"] = run_operation("github.close_issue", {"issue_number": n})
    n = str(issue["issue_number"])
    results["github.add_label"] = run_operation("github.add_label", {"issue_number": n, "label": "x"})
    results["github.has_label"] = run_operation("github.has_label", {"issue_number": n, "label": "x"})
    results["github.remove_label"] = run_operation("github.remove_label", {"issue_number": n, "label": "x"})
    cm = run_operation("github.add_comment", {"issue_number": n, "body": "hi"})
    results["github.add_comment"] = cm
    results["github.get_comment"] = run_operation("github.get_comment", {"comment_id": str(cm["comment_id"])})
    results["github.delete_comment"] = run_operation("github.delete_comment", {"comment_id": str(cm["comment_id"])})
    results["github.reopen_issue"] = run_operation("github.reopen_issue", {"issue_number": n})
    results["orders.create"] = run_operation("orders.create", {"order_ref": "o1", "sku": "WIDGET-1", "qty": "1"})
    results["orders.get"] = run_operation("orders.get", {"order_ref": "o1"})
    results["orders.cancel"] = run_operation("orders.cancel", {"order_ref": "o1"})
    results["customers.update_email"] = run_operation("customers.update_email", {"customer_id": "cust-1", "new_email": "n@e.c"})
    results["customers.get"] = run_operation("customers.get", {"customer_id": "cust-1"})
    results["coupons.apply"] = run_operation("coupons.apply", {"order_ref": "o1", "code": "SAVE5"})
    results["coupons.get"] = run_operation("coupons.get", {"order_ref": "o1"})
    results["coupons.remove"] = run_operation("coupons.remove", {"order_ref": "o1"})
    results["loyalty.award_points"] = run_operation("loyalty.award_points", {"customer_id": "cust-1", "points": "5", "order_ref": "o1"})
    results["loyalty.get_award"] = run_operation("loyalty.get_award", {"order_ref": "o1"})
    results["loyalty.get_points"] = run_operation("loyalty.get_points", {"customer_id": "cust-1"})
    results["loyalty.revoke_points"] = run_operation("loyalty.revoke_points", {"order_ref": "o1"})
    assert set(results) == set(OPERATIONS)
    for name, result in results.items():
        assert set(OPERATIONS[name].returns) <= set(result), name
