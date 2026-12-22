import pytest

from app.contracts.store import ContractStore, reset_registry
from app.engine.recovery import RecoveryEngine
from app.gateway.gateway import Gateway
from app.ledger.db import reset_ledger
from app.ledger.store import Ledger
from app.world import faults
from app.world.db import connect, reset_world
from app.world.registry import run_operation
from tests.helpers import validated

ORDER = "ord-1"
RESERVE = {"sku": "WIDGET-1", "qty": "2", "order_ref": ORDER}
CHARGE = {"order_ref": ORDER, "amount": "2500"}
ISSUE = {"title": "Fulfil order", "body": "Please ship", "marker": f"order-{ORDER}"}
EMAIL = {"customer_id": "cust-1", "new_email": "agent@example.com"}


@pytest.fixture()
def env(fake_github):
    try:
        reset_world(); reset_ledger(); reset_registry()
    except Exception as exc:
        pytest.skip(f"PostgreSQL not available: {type(exc).__name__}")
    store, ledger = ContractStore(), Ledger()
    for name in ("inventory_reserve.json", "payments_charge.json", "github_create_issue.json",
                 "customers_update_email.json"):
        c = validated(name)
        store.save(c)
        store.approve(c.id, "tester")
    gateway = Gateway(store, ledger, baseline_delay=0, sleep=lambda s: None)
    engine = RecoveryEngine(ledger, settle_attempts=1, settle_delay=0, resolve_attempts=3, resolve_delay=0,
                            sleep=lambda s: None)
    return ledger, gateway, engine, ledger.start_run("order 1"), fake_github


def stock():
    return run_operation("inventory.get_stock", {"sku": "WIDGET-1"})["available"]


def email():
    return run_operation("customers.get", {"customer_id": "cust-1"})["email"]


# ---------- the baseline ----------
def test_the_baseline_is_recorded_right_after_the_action(env):
    ledger, gateway, _, run, _ = env
    gateway.execute(run, "inventory.reserve", RESERVE)
    assert ledger.effects_for_run(run)[0].baseline == {"exists": True, "qty": 2, "status": "held"}


def test_the_baseline_waits_for_a_laggy_system(env):
    ledger, gateway, _, run, fake = env
    fake.hide_next_lists = 2
    gateway.execute(run, "github.create_issue", ISSUE)
    baseline = ledger.effects_for_run(run)[0].baseline
    assert baseline["exists"] is True and baseline["comment_count"] == 0


def test_nothing_changed_means_no_conflict(env):
    ledger, gateway, engine, run, _ = env
    gateway.execute(run, "customers.update_email", EMAIL)
    report = engine.recover(run)
    assert report.status == "recovered" and report.conflicts == [] and email() == "ada@example.com"


# ---------- someone else changed it ----------
def test_a_changed_email_is_not_overwritten(env):
    ledger, gateway, engine, run, _ = env
    gateway.execute(run, "customers.update_email", EMAIL)
    run_operation("customers.update_email", {"customer_id": "cust-1", "new_email": "human@example.com"})  # a person
    report = engine.recover(run)
    assert report.status == "needs_human" and report.undone == []
    assert "email" in report.conflicts[0]["differences"][0] and "human@example.com" in report.conflicts[0]["differences"][0]
    assert email() == "human@example.com"                                  # their edit is untouched
    assert ledger.effects_for_run(run)[0].status == "succeeded"
    assert "conflict" in [e.type for e in ledger.events_for_run(run)]


def test_a_partial_refund_by_someone_else_is_a_conflict(env):
    ledger, gateway, engine, run, _ = env
    gateway.execute(run, "payments.charge", CHARGE)
    charge = run_operation("payments.get_charge", {"order_ref": ORDER})
    run_operation("payments.refund", {"charge_id": charge["charge_id"], "amount": "500"})
    report = engine.recover(run)
    assert report.status == "needs_human"
    assert any("refunded_amount" in d for d in report.conflicts[0]["differences"])
    assert run_operation("payments.get_charge", {"order_ref": ORDER})["refunded_amount"] == 500


def test_a_human_comment_on_an_issue_is_a_conflict(env):
    ledger, gateway, engine, run, fake = env
    gateway.execute(run, "github.create_issue", ISSUE)
    run_operation("github.add_comment", {"issue_number": "1", "body": "I am looking into this"})  # a person
    report = engine.recover(run)
    assert report.status == "needs_human" and "comment_count" in report.conflicts[0]["differences"][0]
    assert fake.issues[0]["state"] == "open"                               # not closed behind their back


def test_a_conflict_stops_everything_older(env):
    ledger, gateway, engine, run, _ = env
    gateway.execute(run, "inventory.reserve", RESERVE)
    gateway.execute(run, "payments.charge", CHARGE)
    charge = run_operation("payments.get_charge", {"order_ref": ORDER})
    run_operation("payments.refund", {"charge_id": charge["charge_id"], "amount": "500"})
    report = engine.recover(run)
    assert report.status == "needs_human" and stock() == 48               # the reservation was NOT released


# ---------- a person decides ----------
def test_a_named_person_can_override_and_it_is_recorded(env):
    ledger, gateway, engine, run, _ = env
    gateway.execute(run, "customers.update_email", EMAIL)
    run_operation("customers.update_email", {"customer_id": "cust-1", "new_email": "human@example.com"})
    effect = ledger.effects_for_run(run)[0]
    report = engine.recover(run, override={effect.effect_id: "Suman Mishra"})
    assert report.status == "recovered" and email() == "ada@example.com"
    assert report.overridden[0]["by"] == "Suman Mishra"
    event = [e for e in ledger.events_for_run(run) if e.type == "conflict_overridden"][0]
    assert event.data["by"] == "Suman Mishra" and event.data["differences"]


def test_an_override_without_a_name_does_not_count(env):
    ledger, gateway, engine, run, _ = env
    gateway.execute(run, "customers.update_email", EMAIL)
    run_operation("customers.update_email", {"customer_id": "cust-1", "new_email": "human@example.com"})
    effect = ledger.effects_for_run(run)[0]
    report = engine.recover(run, override={effect.effect_id: "   "})
    assert report.status == "needs_human" and email() == "human@example.com"


def test_an_override_only_covers_the_effect_it_names(env):
    ledger, gateway, engine, run, _ = env
    gateway.execute(run, "inventory.reserve", RESERVE)
    gateway.execute(run, "payments.charge", CHARGE)
    charge = run_operation("payments.get_charge", {"order_ref": ORDER})
    run_operation("payments.refund", {"charge_id": charge["charge_id"], "amount": "500"})
    run_operation("inventory.release", {"order_ref": ORDER})              # and someone released the stock too
    charge_effect = [e for e in ledger.effects_for_run(run) if e.operation == "payments.charge"][0]
    report = engine.recover(run, override={charge_effect.effect_id: "Suman"})
    # the charge's conflict was overridden; the already-released reservation counts as recovered
    assert report.overridden and stock() == 50


# ---------- what is not known ----------
def test_a_missing_baseline_is_treated_as_unconfirmed(env):
    ledger, gateway, engine, run, _ = env
    gateway.execute(run, "customers.update_email", EMAIL)
    with connect() as conn:
        conn.execute("UPDATE ledger.effects SET baseline = NULL")
    report = engine.recover(run)
    assert report.status == "needs_human" and "no baseline" in report.conflicts[0]["differences"][0]


def test_outcomes_settled_after_a_lost_response_get_a_baseline(env):
    ledger, gateway, engine, run, _ = env
    faults.arm("payments.charge", "lose_response")
    gateway.execute(run, "payments.charge", CHARGE)
    report = engine.recover(run)
    assert report.status == "recovered" and ledger.effects_for_run(run)[0].baseline["exists"] is True
