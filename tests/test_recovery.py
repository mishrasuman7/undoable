import pytest

from app.contracts.store import ContractStore, reset_registry
from app.engine.recovery import RecoveryBusy, RecoveryEngine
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
MAIL = {"order_ref": ORDER, "to": "a@b.c", "subject": "Thanks"}


@pytest.fixture()
def env(fake_github):
    try:
        reset_world(); reset_ledger(); reset_registry()
    except Exception as exc:
        pytest.skip(f"PostgreSQL not available: {type(exc).__name__}")
    store, ledger = ContractStore(), Ledger()
    for name in ("inventory_reserve.json", "payments_charge.json", "github_create_issue.json", "email_send.json"):
        c = validated(name)
        store.save(c)
        store.approve(c.id, "tester")
    gateway = Gateway(store, ledger)
    engine = RecoveryEngine(ledger, settle_attempts=1, settle_delay=0, sleep=lambda s: None)
    return store, ledger, gateway, engine, ledger.start_run("order 1")


def stock() -> int:
    return run_operation("inventory.get_stock", {"sku": "WIDGET-1"})["available"]


def charge() -> dict:
    return run_operation("payments.get_charge", {"order_ref": ORDER})


def statuses(ledger, run):
    return {e.operation: e.status for e in ledger.effects_for_run(run)}


def partial_order(gateway, run, *, with_issue=True):
    assert gateway.execute(run, "inventory.reserve", RESERVE).status == "done"
    assert gateway.execute(run, "payments.charge", CHARGE).status == "done"
    if with_issue:
        assert gateway.execute(run, "github.create_issue", ISSUE).status == "done"


# ---------- the main scenario ----------
def test_a_failed_step_is_fully_recovered(env):
    store, ledger, gateway, engine, run = env
    gateway.execute(run, "inventory.reserve", RESERVE)
    gateway.execute(run, "payments.charge", CHARGE)
    faults.arm("github.create_issue", "fail_before")
    assert gateway.execute(run, "github.create_issue", ISSUE).status == "failed"
    assert stock() == 48 and charge()["status"] == "succeeded"

    report = engine.recover(run)

    assert report.status == "recovered" and [u["operation"] for u in report.undone] == ["payments.charge", "inventory.reserve"]
    assert stock() == 50
    assert charge()["status"] == "refunded" and charge()["refunded_amount"] == 2500
    assert statuses(ledger, run) == {"inventory.reserve": "undone", "payments.charge": "undone",
                                     "github.create_issue": "failed"}
    assert ledger.get_run(run).status == "recovered"


def test_undo_runs_newest_first_and_each_step_is_announced(env):
    _, ledger, gateway, engine, run = env
    partial_order(gateway, run)
    engine.recover(run)
    announced = [e.data["operation"] for e in ledger.events_for_run(run) if e.type == "undo_intent"]
    assert announced == ["github.create_issue", "payments.charge", "inventory.reserve"]


def test_a_failed_email_rolls_back_everything_before_it(env):
    _, ledger, gateway, engine, run = env
    partial_order(gateway, run)
    faults.arm("email.send", "fail_before")
    assert gateway.execute(run, "email.send", MAIL, approved_by="Suman").status == "failed"
    report = engine.recover(run)
    assert report.status == "recovered" and len(report.undone) == 3
    found = run_operation("github.find_issue_by_marker", {"marker": ISSUE["marker"]})
    assert found["state"] == "closed" and stock() == 50 and charge()["status"] == "refunded"
    assert run_operation("email.get_status", {"order_ref": ORDER})["exists"] is False


# ---------- safety ----------
def test_recovering_twice_does_no_further_harm(env):
    _, ledger, gateway, engine, run = env
    partial_order(gateway, run, with_issue=False)
    engine.recover(run)
    again = engine.recover(run)
    assert again.status == "recovered" and again.undone == []
    assert charge()["refunded_amount"] == 2500 and stock() == 50


def test_something_already_recovered_is_not_undone_again(env):
    _, ledger, gateway, engine, run = env
    partial_order(gateway, run, with_issue=False)
    run_operation("payments.refund", {"charge_id": charge()["charge_id"], "amount": "2500"})  # done by hand
    calls = []

    def spy(op, params):
        calls.append(op)
        return run_operation(op, params)

    report = RecoveryEngine(ledger, spy, settle_attempts=1, settle_delay=0).recover(run)
    assert "payments.refund" not in calls and report.undone[0].get("already_recovered") is True
    assert charge()["refunded_amount"] == 2500


def test_a_failed_undo_stops_recovery_and_can_be_resumed(env):
    _, ledger, gateway, engine, run = env
    partial_order(gateway, run, with_issue=False)
    faults.arm("payments.refund", "fail_before")
    report = engine.recover(run)
    assert report.status == "needs_human" and "payments.refund" in report.failed[0]["reason"]
    assert statuses(ledger, run) == {"inventory.reserve": "succeeded", "payments.charge": "undo_failed"}
    assert stock() == 48  # the reservation was left alone: nothing was released while the money is still taken

    report = engine.recover(run)  # the problem has passed
    assert report.status == "recovered" and stock() == 50 and charge()["status"] == "refunded"


def test_undo_is_only_trusted_after_checking_the_real_state(env):
    _, ledger, gateway, _, run = env
    partial_order(gateway, run, with_issue=False)

    def liar(op, params):  # claims the refund worked but does nothing
        return {"refund_id": "re_fake", "amount": params["amount"]} if op == "payments.refund" else run_operation(op, params)

    report = RecoveryEngine(ledger, liar, settle_attempts=1, settle_delay=0).recover(run)
    assert report.status == "needs_human" and "not as required" in report.failed[0]["reason"]
    assert ledger.effects_for_run(run)[1].status == "undo_failed"


def test_irreversible_effects_are_left_alone_and_reported(env):
    _, ledger, gateway, engine, run = env
    partial_order(gateway, run, with_issue=False)
    gateway.execute(run, "email.send", MAIL, approved_by="Suman")
    report = engine.recover(run)
    assert report.status == "needs_human"
    assert [x["operation"] for x in report.left_in_place] == ["email.send"]
    assert stock() == 50 and charge()["status"] == "refunded"  # the rest was still undone
    assert run_operation("email.get_status", {"order_ref": ORDER})["exists"] is True


def test_an_outcome_that_cannot_be_settled_is_reported_not_guessed(env):
    _, ledger, gateway, engine, run = env
    gateway.execute(run, "inventory.reserve", RESERVE)
    mystery = ledger.record_intent(run, "payments.charge", {"amount": "5"})  # no contract was ever pinned to it
    ledger.mark_unknown(mystery.effect_id, "timeout")
    report = engine.recover(run)
    assert report.status == "needs_human" and [u["operation"] for u in report.unresolved] == ["payments.charge"]
    assert stock() == 50  # everything that is certain was still undone


def test_recovery_uses_the_contract_that_authorised_the_action(env):
    store, ledger, gateway, engine, run = env
    partial_order(gateway, run, with_issue=False)
    store.save(validated("inventory_reserve.json"))  # approval withdrawn after the fact
    assert engine.recover(run).status == "recovered" and stock() == 50


def test_a_tampered_snapshot_is_refused(env):
    _, ledger, gateway, engine, run = env
    partial_order(gateway, run, with_issue=False)
    with connect() as conn:
        conn.execute("UPDATE ledger.effects SET contract_snapshot = jsonb_set(contract_snapshot, '{state}', '\"draft\"') "
                     "WHERE operation='payments.charge'")
    report = engine.recover(run)
    assert report.status == "needs_human" and "no approved contract" in report.failed[0]["reason"] and charge()["status"] == "succeeded"


def test_two_recoveries_cannot_run_at_once(env):
    _, ledger, gateway, engine, run = env
    partial_order(gateway, run, with_issue=False)
    other = connect()
    try:
        other.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (f"recover:{run}",))
        with pytest.raises(RecoveryBusy):
            engine.recover(run)
    finally:
        other.close()
    assert engine.recover(run).status == "recovered"
