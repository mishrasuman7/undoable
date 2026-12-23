import json

import pytest

from app.contracts.evaluate import evaluate_check_detailed
from app.contracts.models import Check
from app.contracts.store import ContractStore, reset_registry
from app.engine.recovery import RecoveryEngine
from app.engine.report import latest_report, render_text
from app.engine.verify import Verifier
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
    gateway = Gateway(store, ledger, baseline_delay=0, sleep=lambda s: None)
    engine = RecoveryEngine(ledger, settle_attempts=1, settle_delay=0, resolve_attempts=2, resolve_delay=0,
                            sleep=lambda s: None)
    return ledger, gateway, engine, ledger.start_run("order 1")


def verifier(ledger, runner=run_operation):
    return Verifier(ledger, runner, attempts=1, delay=0, sleep=lambda s: None)


def three_steps(gateway, run):
    gateway.execute(run, "inventory.reserve", RESERVE)
    gateway.execute(run, "payments.charge", CHARGE)
    gateway.execute(run, "github.create_issue", ISSUE)


def row(report, operation):
    return next(e for e in report["effects"] if e["operation"] == operation)


# ---------- a clean recovery is verified ----------
def test_a_clean_recovery_is_verified_against_the_real_systems(env):
    ledger, gateway, engine, run = env
    three_steps(gateway, run)
    faults.arm("email.send", "fail_before")
    gateway.execute(run, "email.send", MAIL, approved_by="Suman")
    report = engine.recover(run)
    doc = report.document
    assert report.status == "recovered" and doc["fully_recovered"] and doc["consistent"]
    assert doc["headline"].startswith("RECOVERED")
    assert {e["verdict"] for e in doc["effects"]} == {"verified"}
    assert "'refunded'" in row(doc, "payments.charge")["summary"]
    assert any(c["observed"] == "refunded" for c in row(doc, "payments.charge")["checks"])
    assert "never happened" in row(doc, "email.send")["summary"]


def test_the_report_is_saved_and_can_be_read_back_as_json(env):
    ledger, gateway, engine, run = env
    three_steps(gateway, run)
    faults.arm("email.send", "fail_before")
    gateway.execute(run, "email.send", MAIL, approved_by="Suman")
    report = engine.recover(run)
    saved = latest_report(ledger, run)
    assert saved["headline"] == report.document["headline"]
    json.dumps(saved)  # plain data, ready for the dashboard


def test_the_text_report_lists_newest_first_and_says_what_it_verified(env):
    ledger, gateway, engine, run = env
    three_steps(gateway, run)
    text = render_text(engine.recover(run).document)
    assert text.index("#3 github.create_issue") < text.index("#2 payments.charge") < text.index("#1 inventory.reserve")
    assert "RECOVERED" in text and "verified undone" in text and "they agree on every action" in text


def test_the_timeline_shows_the_story(env):
    ledger, gateway, engine, run = env
    three_steps(gateway, run)
    types = [t["type"] for t in engine.recover(run).document["timeline"]]
    assert types[0] == "run_started" and types.count("intent") == 3 and types.count("undo_intent") == 3


# ---------- the ledger and the world disagree ----------
def test_a_fresh_check_notices_when_the_world_drifts_after_recovery(env):
    ledger, gateway, engine, run = env
    gateway.execute(run, "inventory.reserve", RESERVE)
    gateway.execute(run, "payments.charge", CHARGE)
    engine.recover(run)
    assert verifier(ledger).verify_run(run).fully_recovered
    with connect() as conn:  # someone un-refunds the charge behind everyone's back
        conn.execute("UPDATE world.charges SET status='succeeded', refunded_amount=0")
    verification = verifier(ledger).verify_run(run)
    assert not verification.consistent and not verification.fully_recovered
    assert [m.operation for m in verification.mismatches] == ["payments.charge"]
    assert "the ledger says undone, but the real state disagrees" in verification.mismatches[0].summary


def test_recovery_is_not_reported_as_complete_if_the_world_drifts_during_it(env):
    ledger, gateway, _, run = env
    gateway.execute(run, "inventory.reserve", RESERVE)
    gateway.execute(run, "payments.charge", CHARGE)

    def drifting(op, params):
        result = run_operation(op, params)
        if op == "inventory.release":  # right after the last undo, the refund is quietly reversed
            with connect() as conn:
                conn.execute("UPDATE world.charges SET status='succeeded', refunded_amount=0")
        return result

    report = RecoveryEngine(ledger, drifting, settle_attempts=1, settle_delay=0, sleep=lambda s: None).recover(run)
    assert report.status == "needs_human" and ledger.get_run(run).status == "needs_human"
    assert report.document["headline"].startswith("NEEDS ATTENTION") and report.document["mismatches"] == 1
    assert "verification_failed" in [e.type for e in ledger.events_for_run(run)]


def test_an_action_recorded_as_failed_that_really_happened_is_flagged(env):
    ledger, gateway, engine, run = env
    gateway.execute(run, "inventory.reserve", RESERVE)
    faults.arm("payments.charge", "lose_response")
    gateway.execute(run, "payments.charge", CHARGE)  # the charge DID happen; the ledger says 'unknown'
    effect = [e for e in ledger.effects_for_run(run) if e.operation == "payments.charge"][0]
    ledger.mark_failed(effect.effect_id, "wrongly recorded as failed")
    verification = verifier(ledger).verify_run(run)
    flagged = [m for m in verification.mismatches if m.operation == "payments.charge"]
    assert flagged and "never happened" in flagged[0].summary and "did" in flagged[0].summary


# ---------- honest about what is not recovered ----------
def test_an_irreversible_action_is_reported_as_outstanding_not_recovered(env):
    ledger, gateway, engine, run = env
    three_steps(gateway, run)
    gateway.execute(run, "email.send", MAIL, approved_by="Suman")
    doc = engine.recover(run).document
    assert doc["headline"].startswith("NEEDS A PERSON") and not doc["fully_recovered"] and doc["consistent"]
    assert row(doc, "email.send")["verdict"] == "outstanding"
    assert any("email.send" in item and "irreversible" in item for item in doc["needs_person"])


def test_an_action_without_a_pinned_contract_is_unverifiable(env):
    ledger, _, _, run = env
    e = ledger.record_intent(run, "payments.charge", {"amount": "5"})
    ledger.mark_succeeded(e.effect_id, {"charge_id": "x"})
    v = verifier(ledger).verify_run(run)
    assert v.effects[0].verdict == "unverifiable" and not v.fully_recovered


def test_a_conflict_appears_in_what_needs_a_person(env):
    ledger, gateway, engine, run = env
    gateway.execute(run, "payments.charge", CHARGE)
    charge = run_operation("payments.get_charge", {"order_ref": ORDER})
    run_operation("payments.refund", {"charge_id": charge["charge_id"], "amount": "500"})
    doc = engine.recover(run).document
    assert doc["headline"].startswith("NEEDS A PERSON")
    assert any("changed by someone else" in item and "refunded_amount" in item for item in doc["needs_person"])


# ---------- the shared checking code ----------
def test_a_check_reports_what_it_observed(env):
    chk = Check.model_validate({"read": {"operation": "inventory.get_stock", "params": {"sku": "WIDGET-1"}},
                                "expect": {"path": "available", "op": "gte", "value": 10}})
    ok, detail, observed = evaluate_check_detailed(chk, {"input": {}, "result": {}}, run_operation)
    assert ok and observed == 50 and detail == ""
