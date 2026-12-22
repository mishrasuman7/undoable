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
MAIL = {"order_ref": ORDER, "to": "a@b.c", "subject": "Thanks"}
CONTRACTS = ("inventory_reserve.json", "payments_charge.json", "github_create_issue.json", "email_send.json",
             "customers_update_email.json")


@pytest.fixture()
def env(fake_github):
    try:
        reset_world(); reset_ledger(); reset_registry()
    except Exception as exc:
        pytest.skip(f"PostgreSQL not available: {type(exc).__name__}")
    store, ledger = ContractStore(), Ledger()
    for name in CONTRACTS:
        c = validated(name)
        store.save(c)
        store.approve(c.id, "tester")
    return store, ledger, Gateway(store, ledger), ledger.start_run("order 1"), fake_github


def engine_for(ledger, runner=run_operation, attempts=5):
    return RecoveryEngine(ledger, runner, settle_attempts=1, settle_delay=0, resolve_attempts=attempts,
                          resolve_delay=0, sleep=lambda s: None)


def count(table):
    with connect() as conn:
        return conn.execute(f"SELECT count(*) AS n FROM world.{table}").fetchone()["n"]


def stock():
    return run_operation("inventory.get_stock", {"sku": "WIDGET-1"})["available"]


# ---------- the key promise: a lost response never causes a second charge ----------
def test_a_lost_charge_response_is_settled_without_charging_twice(env):
    _, ledger, gateway, run, _ = env
    gateway.execute(run, "inventory.reserve", RESERVE)
    faults.arm("payments.charge", "lose_response")
    assert gateway.execute(run, "payments.charge", CHARGE).status == "unknown"
    assert count("charges") == 1

    calls = []

    def spy(op, params):
        calls.append((op, dict(params)))
        return run_operation(op, params)

    report = engine_for(ledger, spy).recover(run)

    assert count("charges") == 1                                   # still exactly one
    assert report.status == "recovered" and report.resolved[0]["outcome"] == "happened"
    assert report.resolved[0]["method"] == "safe repeat with the same key"
    effect = [e for e in ledger.effects_for_run(run) if e.operation == "payments.charge"][0]
    repeat = [p for op, p in calls if op == "payments.charge"]
    assert repeat and all(p["idempotency_key"] == effect.idempotency_key for p in repeat)
    charge = run_operation("payments.get_charge", {"order_ref": ORDER})
    assert effect.result["charge_id"] == charge["charge_id"] and charge["status"] == "refunded"
    assert stock() == 50 and effect.status == "undone"


def test_a_lost_response_for_an_action_that_cannot_be_repeated_is_found_by_its_marker(env):
    _, ledger, gateway, run, fake = env
    faults.arm("github.create_issue", "lose_response")
    assert gateway.execute(run, "github.create_issue", ISSUE).status == "unknown"
    report = engine_for(ledger).recover(run)
    assert report.status == "recovered" and report.resolved[0]["method"] == "read from the status check"
    assert len(fake.issues) == 1 and fake.issues[0]["state"] == "closed"  # no duplicate; the real one was closed


# ---------- 'not seen' is only believed after being patient ----------
def test_a_laggy_system_is_given_time_to_show_the_change(env):
    _, ledger, gateway, run, fake = env
    faults.arm("github.create_issue", "lose_response")
    gateway.execute(run, "github.create_issue", ISSUE)
    fake.hide_next_lists = 3          # GitHub's list does not show the issue for the next 3 reads
    report = engine_for(ledger, attempts=5).recover(run)
    assert report.resolved[0]["outcome"] == "happened" and report.resolved[0]["checks"] == 4
    assert fake.issues[0]["state"] == "closed"


def test_an_action_that_never_happened_is_settled_as_failed_after_several_checks(env):
    _, ledger, _, run, _ = env
    e = ledger.record_intent(run, "payments.charge", {"order_ref": ORDER, "amount": "2500", "idempotency_key": "k"},
                             contract_id="payments.charge", inputs=CHARGE, action_class="compensable",
                             contract_snapshot=_snapshot("payments_charge.json"))
    ledger.mark_unknown(e.effect_id, "timeout")
    report = engine_for(ledger, attempts=4).recover(run)
    assert report.resolved[0] == {**report.resolved[0], "outcome": "did_not_happen", "checks": 4}
    assert ledger.get_effect(e.effect_id).status == "failed" and count("charges") == 0
    assert report.status == "recovered"


def _snapshot(name):
    import json
    from app.contracts.models import ContractState
    c = validated(name).model_copy(update={"state": ContractState.APPROVED, "approved_by": "t"})
    return json.loads(c.model_dump_json())


# ---------- crashes ----------
def test_a_crash_before_the_call_leaves_nothing_to_undo(env):
    _, ledger, _, run, _ = env
    e = ledger.record_intent(run, "payments.charge", {"order_ref": ORDER, "amount": "2500",
                             "idempotency_key": "pending"}, contract_id="payments.charge", inputs=CHARGE,
                             action_class="compensable", contract_snapshot=_snapshot("payments_charge.json"))
    report = engine_for(ledger).recover(run)
    assert ledger.get_effect(e.effect_id).status == "failed" and report.status == "recovered"


def test_a_crash_after_the_call_but_before_it_was_recorded_is_still_undone(env):
    _, ledger, _, run, _ = env
    e = ledger.record_intent(run, "payments.charge", {"order_ref": ORDER, "amount": "2500",
                             "idempotency_key": "k1"}, contract_id="payments.charge", inputs=CHARGE,
                             action_class="compensable", contract_snapshot=_snapshot("payments_charge.json"))
    run_operation("payments.charge", {"order_ref": ORDER, "amount": "2500", "idempotency_key": "k1"})  # it ran
    report = engine_for(ledger).recover(run)                       # ...then the program died
    assert report.status == "recovered" and ledger.get_effect(e.effect_id).status == "undone"
    assert run_operation("payments.get_charge", {"order_ref": ORDER})["status"] == "refunded"


def test_an_unfinished_parameter_is_never_replayed(env):
    """If the idempotency key was never filled in, the call cannot have been made: do not repeat it."""
    _, ledger, _, run, _ = env
    e = ledger.record_intent(run, "payments.charge", {"order_ref": ORDER, "amount": "2500",
                             "idempotency_key": "pending"}, contract_id="payments.charge", inputs=CHARGE,
                             action_class="compensable", contract_snapshot=_snapshot("payments_charge.json"))
    run_operation("payments.charge", {"order_ref": ORDER, "amount": "2500", "idempotency_key": "other"})
    calls = []

    def spy(op, params):
        calls.append(op)
        return run_operation(op, params)

    engine_for(ledger, spy).recover(run)
    assert calls.count("payments.charge") == 0
    assert ledger.get_effect(e.effect_id).status == "undone"


# ---------- honesty about what cannot be known ----------
def test_a_lost_result_that_the_undo_needs_is_reported_not_invented(env):
    _, ledger, gateway, run, _ = env
    faults.arm("customers.update_email", "lose_response")
    r = gateway.execute(run, "customers.update_email", {"customer_id": "cust-1", "new_email": "new@example.com"})
    assert r.status == "unknown"
    report = engine_for(ledger).recover(run)
    assert report.status == "needs_human" and "previous_email" in report.failed[0]["reason"]
    assert run_operation("customers.get", {"customer_id": "cust-1"})["email"] == "new@example.com"  # left alone


def test_an_irreversible_action_with_a_lost_response_is_found_and_reported(env):
    _, ledger, gateway, run, _ = env
    faults.arm("email.send", "lose_response")
    assert gateway.execute(run, "email.send", MAIL, approved_by="Suman").status == "unknown"
    report = engine_for(ledger).recover(run)
    assert report.status == "needs_human" and [x["operation"] for x in report.left_in_place] == ["email.send"]


# ---------- the claim 'idempotent' is itself tested ----------
def test_idempotent_operations_really_are_idempotent(env):
    from app.contracts.operations import OPERATIONS
    calls = {
        "inventory.reserve": {"sku": "WIDGET-1", "qty": "2", "order_ref": "x"},
        "payments.charge": {"order_ref": "x", "amount": "100", "idempotency_key": "k"},
        "orders.create": {"order_ref": "x", "sku": "WIDGET-1", "qty": "1"},
        "loyalty.award_points": {"customer_id": "cust-1", "points": "5", "order_ref": "x"},
    }
    assert {n for n, s in OPERATIONS.items() if s.idempotent} == set(calls)
    for name, params in calls.items():
        first, second = run_operation(name, params), run_operation(name, params)
        assert first == second, name
    assert stock() == 48 and count("charges") == 1 and count("orders") == 1 and count("loyalty_awards") == 1
