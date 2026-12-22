import httpx
import pytest

from app.contracts.models import ContractState, load_contract
from app.contracts.store import ContractStore, reset_registry
from app.gateway.gateway import Gateway, classify_exception
from app.gateway.policy import Policy
from app.ledger.db import reset_ledger
from app.ledger.store import Ledger, LedgerError
from app.world import faults
from app.world.db import connect, reset_world
from app.world.registry import run_operation
from tests.helpers import validated

RESERVE = {"sku": "WIDGET-1", "qty": "2", "order_ref": "o1"}


@pytest.fixture()
def env():
    try:
        reset_world(); reset_ledger(); reset_registry()
    except Exception as exc:
        pytest.skip(f"PostgreSQL not available: {type(exc).__name__}")
    store, ledger = ContractStore(), Ledger()
    gateway = Gateway(store, ledger)
    run_id = ledger.start_run("test run")
    return store, ledger, gateway, run_id


def approve(store, filename: str):
    c = validated(filename)
    store.save(c)
    store.approve(c.id, "tester")


def stock(sku="WIDGET-1") -> int:
    return run_operation("inventory.get_stock", {"sku": sku})["available"]


def count(table: str) -> int:
    with connect() as conn:
        return conn.execute(f"SELECT count(*) AS n FROM world.{table}").fetchone()["n"]


# ---------- blocking ----------
def test_no_contract_is_blocked(env):
    store, ledger, gateway, run = env
    r = gateway.execute(run, "inventory.reserve", RESERVE)
    assert r.status == "blocked" and "no contract" in r.reason
    assert stock() == 50 and ledger.effects_for_run(run) == []
    assert [e.type for e in ledger.events_for_run(run)][-1] == "blocked"


@pytest.mark.parametrize("state", ["validated", "rejected"])
def test_unapproved_contract_is_blocked(env, state):
    store, ledger, gateway, run = env
    store.save(validated("inventory_reserve.json"))
    if state == "rejected":
        store.reject("inventory.reserve")
    r = gateway.execute(run, "inventory.reserve", RESERVE)
    assert r.status == "blocked" and "not approved" in r.reason and stock() == 50


def test_a_draft_contract_is_blocked(env):
    store, ledger, gateway, run = env
    data = validated("inventory_reserve.json").model_dump()
    data.update(state=ContractState.DRAFT, evidence=[])
    store.save(load_contract(data))
    assert gateway.execute(run, "inventory.reserve", RESERVE).status == "blocked"


def test_unknown_operation_is_blocked(env):
    _, _, gateway, run = env
    r = gateway.execute(run, "database.drop_everything", {})
    assert r.status == "blocked" and "unknown operation" in r.reason


def test_unknown_run_is_an_error(env):
    _, _, gateway, _ = env
    with pytest.raises(LedgerError):
        gateway.execute("no-such-run", "inventory.get_stock", {"sku": "WIDGET-1"})


def test_missing_and_extra_inputs_are_blocked(env):
    store, _, gateway, run = env
    approve(store, "inventory_reserve.json")
    assert gateway.execute(run, "inventory.reserve", {"sku": "WIDGET-1", "qty": "2"}).status == "blocked"
    assert gateway.execute(run, "inventory.reserve", {**RESERVE, "extra": "x"}).status == "blocked"
    assert stock() == 50


# ---------- allowing ----------
def test_reads_need_no_contract_and_leave_no_effect(env):
    _, ledger, gateway, run = env
    r = gateway.execute(run, "inventory.get_stock", {"sku": "WIDGET-1"})
    assert r.status == "done" and r.result["available"] == 50
    assert ledger.effects_for_run(run) == []


def test_approved_contract_runs_and_is_recorded(env):
    store, ledger, gateway, run = env
    approve(store, "inventory_reserve.json")
    r = gateway.execute(run, "inventory.reserve", RESERVE)
    assert r.status == "done" and stock() == 48
    e = ledger.effects_for_run(run)[0]
    assert (e.status, e.contract_id, e.action_class) == ("succeeded", "inventory.reserve", "reversible")
    assert e.params == RESERVE and e.result["qty"] == 2


def test_the_idempotency_key_comes_from_the_ledger(env):
    store, ledger, gateway, run = env
    approve(store, "payments_charge.json")
    r = gateway.execute(run, "payments.charge", {"order_ref": "o1", "amount": "500"})
    assert r.status == "done"
    e = ledger.effects_for_run(run)[0]
    assert e.params["idempotency_key"] == e.idempotency_key == f"{run}:1"


# ---------- approval rules ----------
def test_irreversible_actions_need_a_named_approver(env):
    store, ledger, gateway, run = env
    approve(store, "email_send.json")
    mail = {"order_ref": "o1", "to": "a@b.c", "subject": "Hi"}
    assert gateway.execute(run, "email.send", mail).status == "needs_approval"
    assert gateway.execute(run, "email.send", mail, approved_by="  ").status == "needs_approval"
    assert count("emails") == 0 and ledger.effects_for_run(run) == []
    r = gateway.execute(run, "email.send", mail, approved_by="Suman")
    assert r.status == "done" and count("emails") == 1
    assert ledger.effects_for_run(run)[0].action_class == "irreversible"
    types = [e.type for e in ledger.events_for_run(run)]
    assert "approval_requested" in types and "approval_granted" in types


def test_large_amounts_need_approval(env):
    store, _, gateway, run = env
    approve(store, "payments_charge.json")
    big = {"order_ref": "o1", "amount": "200000"}
    r = gateway.execute(run, "payments.charge", big)
    assert r.status == "needs_approval" and "over the limit" in r.reason and count("charges") == 0
    assert gateway.execute(run, "payments.charge", big, approved_by="Suman").status == "done"


def test_the_limit_can_be_changed(env):
    store, ledger, _, run = env
    approve(store, "payments_charge.json")
    strict = Gateway(store, ledger, Policy(numeric_limits={"payments.charge.amount": 100}))
    assert strict.execute(run, "payments.charge", {"order_ref": "o1", "amount": "500"}).status == "needs_approval"


def test_nothing_may_follow_an_irreversible_action(env):
    store, ledger, gateway, run = env
    approve(store, "email_send.json")
    approve(store, "inventory_reserve.json")
    gateway.execute(run, "email.send", {"order_ref": "o1", "to": "a@b.c", "subject": "Hi"}, approved_by="Suman")
    r = gateway.execute(run, "inventory.reserve", RESERVE)
    assert r.status == "blocked" and "irreversible" in r.reason and stock() == 50


def test_that_rule_can_be_turned_off(env):
    store, ledger, _, run = env
    approve(store, "email_send.json")
    approve(store, "inventory_reserve.json")
    relaxed = Gateway(store, ledger, Policy(block_after_irreversible=False))
    relaxed.execute(run, "email.send", {"order_ref": "o1", "to": "a@b.c", "subject": "Hi"}, approved_by="Suman")
    assert relaxed.execute(run, "inventory.reserve", RESERVE).status == "done"


# ---------- what happens when the call goes wrong ----------
def test_a_clean_failure_is_recorded_as_failed(env):
    store, ledger, gateway, run = env
    approve(store, "inventory_reserve.json")
    faults.arm("inventory.reserve", "fail_before")
    r = gateway.execute(run, "inventory.reserve", RESERVE)
    assert r.status == "failed" and ledger.effects_for_run(run)[0].status == "failed" and stock() == 50


def test_a_business_error_is_recorded_as_failed(env):
    store, ledger, gateway, run = env
    approve(store, "inventory_reserve.json")
    r = gateway.execute(run, "inventory.reserve", {**RESERVE, "qty": "999"})
    assert r.status == "failed" and "insufficient stock" in r.reason


def test_a_lost_response_is_recorded_as_unknown_and_a_retry_is_safe(env):
    store, ledger, gateway, run = env
    approve(store, "payments_charge.json")
    faults.arm("payments.charge", "lose_response")
    r = gateway.execute(run, "payments.charge", {"order_ref": "o1", "amount": "500"})
    assert r.status == "unknown" and count("charges") == 1  # it did happen
    e = ledger.effects_for_run(run)[0]
    assert e.status == "unknown" and e.params["idempotency_key"] == f"{run}:1"
    again = run_operation("payments.charge", e.params)       # the retry the engine will make
    assert count("charges") == 1 and again["amount"] == 500


def test_the_intent_is_written_before_the_call(env):
    store, ledger, _, run = env
    approve(store, "inventory_reserve.json")
    seen = []

    def spy(operation, params):
        if operation == "inventory.reserve":
            seen.append([e.status for e in ledger.effects_for_run(run)])
        return run_operation(operation, params)

    Gateway(store, ledger, runner=spy).execute(run, "inventory.reserve", RESERVE)
    assert seen == [["intended"]]


@pytest.mark.parametrize("exc,expected", [
    (faults.InjectedTimeout("x"), "unknown"),
    (faults.InjectedFailure("x"), "failed"),
    (httpx.ReadTimeout("x"), "unknown"),
    (httpx.ConnectError("x"), "unknown"),
    (ValueError("x"), "failed"),
])
def test_exception_classification(exc, expected):
    assert classify_exception(exc) == expected


def test_server_errors_are_unknown_client_errors_are_failed():
    def status(code):
        req = httpx.Request("POST", "https://x")
        return httpx.HTTPStatusError("x", request=req, response=httpx.Response(code, request=req))
    assert classify_exception(status(503)) == "unknown"
    assert classify_exception(status(404)) == "failed"
