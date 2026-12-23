import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from app.contracts.store import ContractStore, reset_registry
from app.engine.recovery import RecoveryEngine
from app.gateway.gateway import Gateway
from app.ledger.db import reset_ledger
from app.ledger.store import Ledger, LedgerError
from app.world import faults
from app.world.db import connect, reset_world
from app.world.registry import run_operation
from app.worker.worker import Worker
from tests.helpers import validated

ROOT = Path(__file__).resolve().parent.parent
ORDER = "ord-1"
RESERVE = {"sku": "WIDGET-1", "qty": "2", "order_ref": ORDER}
CHARGE = {"order_ref": ORDER, "amount": "2500"}
EMAIL = {"customer_id": "cust-1", "new_email": "agent@example.com"}


@pytest.fixture()
def env(fake_github):
    try:
        reset_world(); reset_ledger(); reset_registry()
    except Exception as exc:
        pytest.skip(f"PostgreSQL not available: {type(exc).__name__}")
    store, ledger = ContractStore(), Ledger()
    for name in ("inventory_reserve.json", "payments_charge.json", "customers_update_email.json"):
        c = validated(name)
        store.save(c)
        store.approve(c.id, "tester")
    gateway = Gateway(store, ledger, baseline_delay=0, sleep=lambda s: None)
    engine = RecoveryEngine(ledger, settle_attempts=1, settle_delay=0, resolve_attempts=2, resolve_delay=0,
                            sleep=lambda s: None)
    return ledger, gateway, Worker(ledger, engine, log=lambda m: None, stale_after=60), ledger.start_run("order")


def stock():
    return run_operation("inventory.get_stock", {"sku": "WIDGET-1"})["available"]


def charge():
    return run_operation("payments.get_charge", {"order_ref": ORDER})


def failed_order(ledger, gateway, run):
    gateway.execute(run, "inventory.reserve", RESERVE)
    gateway.execute(run, "payments.charge", CHARGE)
    ledger.set_run_status(run, "failed")


def age(run_id, seconds=3600):
    with connect() as conn:
        conn.execute("UPDATE ledger.runs SET updated_at = now() - make_interval(secs => %s) WHERE run_id=%s",
                     (seconds, run_id))


# ---------- which runs it picks up ----------
def test_it_recovers_a_failed_run(env):
    ledger, gateway, worker, run = env
    failed_order(ledger, gateway, run)
    results = worker.run_once()
    assert [r["status"] for r in results] == ["recovered"] and stock() == 50 and charge()["status"] == "refunded"


def test_it_ignores_runs_that_do_not_need_it(env):
    ledger, gateway, worker, run = env
    gateway.execute(run, "inventory.reserve", RESERVE)                  # still running, just now
    done = ledger.start_run("done"); ledger.set_run_status(done, "completed")
    waiting = ledger.start_run("waiting"); ledger.set_run_status(waiting, "needs_human")
    assert worker.run_once() == [] and stock() == 48


def test_it_recovers_a_run_whose_agent_died_between_writing_its_intent_and_acting(env):
    import json
    from app.contracts.models import ContractState
    ledger, gateway, worker, run = env
    gateway.execute(run, "inventory.reserve", RESERVE)
    pinned = validated("payments_charge.json").model_copy(update={"state": ContractState.APPROVED, "approved_by": "t"})
    ledger.record_intent(run, "payments.charge", {"order_ref": ORDER, "amount": "2500", "idempotency_key": "pending"},
                         contract_id="payments.charge", inputs=CHARGE, action_class="compensable",
                         contract_snapshot=json.loads(pinned.model_dump_json()))  # ...and the agent died here
    age(run)
    assert [r["status"] for r in worker.run_once()] == ["recovered"]
    assert stock() == 50 and charge()["exists"] is False
    assert {e.operation: e.status for e in ledger.effects_for_run(run)} == {
        "inventory.reserve": "undone", "payments.charge": "failed"}


def test_a_silent_agent_with_a_clean_trail_is_fully_recovered(env):
    ledger, gateway, worker, run = env
    gateway.execute(run, "inventory.reserve", RESERVE)
    gateway.execute(run, "payments.charge", CHARGE)
    age(run)                                                              # no more news from the agent
    assert [r["status"] for r in worker.run_once()] == ["recovered"] and stock() == 50


def test_a_finished_recovery_is_not_repeated(env):
    ledger, gateway, worker, run = env
    failed_order(ledger, gateway, run)
    worker.run_once()
    assert worker.run_once() == []


# ---------- sharing and failing ----------
def test_a_run_being_recovered_elsewhere_is_skipped(env):
    ledger, gateway, worker, run = env
    failed_order(ledger, gateway, run)
    other = connect()
    try:
        other.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (f"recover:{run}",))
        assert worker.run_once() == [] and stock() == 48
    finally:
        other.close()
    assert [r["status"] for r in worker.run_once()] == ["recovered"]


def test_a_crashing_recovery_does_not_stop_the_worker_and_is_given_up_on(env):
    ledger, gateway, worker, run = env
    failed_order(ledger, gateway, run)
    good = ledger.start_run("another"); ledger.set_run_status(good, "completed")

    class Broken:
        def recover(self, run_id, override=None):
            raise RuntimeError("boom")

    worker.engine = Broken()
    for _ in range(3):
        worker.run_once()
    assert ledger.get_run(run).status == "needs_human"
    assert [e.type for e in ledger.events_for_run(run)].count("worker_error") == 3
    assert "gave_up" in [e.type for e in ledger.events_for_run(run)]
    assert worker.run_once() == []                                        # no more retries


def test_run_forever_stops_when_asked(env):
    ledger, gateway, worker, run = env
    failed_order(ledger, gateway, run)
    worker.poll_interval = 0.01
    stop = threading.Event()
    thread = threading.Thread(target=worker.run_forever, args=(stop,))
    thread.start()
    for _ in range(200):
        if ledger.get_run(run).status == "recovered":
            break
        stop.wait(0.05)
    stop.set(); thread.join(timeout=5)
    assert not thread.is_alive() and ledger.get_run(run).status == "recovered"


# ---------- a person's decision reaches the worker ----------
def test_an_override_is_picked_up_by_the_worker(env):
    ledger, gateway, worker, run = env
    gateway.execute(run, "customers.update_email", EMAIL)
    run_operation("customers.update_email", {"customer_id": "cust-1", "new_email": "human@example.com"})
    ledger.set_run_status(run, "failed")
    assert [r["status"] for r in worker.run_once()] == ["needs_human"]    # conflict: it asks
    assert worker.run_once() == []                                        # and waits
    effect = ledger.effects_for_run(run)[0]
    ledger.grant_override(run, effect.effect_id, "Suman Mishra")
    assert [r["status"] for r in worker.run_once()] == ["recovered"]
    assert run_operation("customers.get", {"customer_id": "cust-1"})["email"] == "ada@example.com"


def test_an_override_needs_a_name_and_the_right_run(env):
    ledger, gateway, worker, run = env
    gateway.execute(run, "customers.update_email", EMAIL)
    effect = ledger.effects_for_run(run)[0]
    with pytest.raises(LedgerError):
        ledger.grant_override(run, effect.effect_id, "  ")
    other = ledger.start_run("other")
    with pytest.raises(LedgerError):
        ledger.grant_override(other, effect.effect_id, "Suman")


# ---------- the real thing: a separate worker process that is killed ----------
def worker_process(faults_spec=None):
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    env.pop("UNDOABLE_FAULTS", None)
    if faults_spec:
        env["UNDOABLE_FAULTS"] = faults_spec
    return subprocess.run([sys.executable, "-m", "app.worker", "--once"], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=120)


@pytest.mark.parametrize("crash_point", ["payments.refund=crash_before", "payments.refund=crash_after",
                                         "inventory.release=crash_after"])
def test_a_killed_worker_is_resumed_and_ends_in_full_recovery(env, crash_point):
    ledger, gateway, _, run = env
    failed_order(ledger, gateway, run)

    crashed = worker_process(crash_point)
    assert crashed.returncode == 137, crashed.stdout + crashed.stderr    # it really died, mid-recovery
    assert ledger.get_run(run).status == "recovering"                     # and left a trail
    assert ledger.effects_to_undo(run)                                    # work was left unfinished

    resumed = worker_process()
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert ledger.get_run(run).status == "recovered"
    assert stock() == 50
    assert charge()["status"] == "refunded" and charge()["refunded_amount"] == 2500   # refunded exactly once
    assert {e.status for e in ledger.effects_for_run(run)} == {"undone"}


def test_the_resumed_worker_does_not_repeat_a_step_that_already_ran(env):
    ledger, gateway, _, run = env
    failed_order(ledger, gateway, run)
    assert worker_process("payments.refund=crash_after").returncode == 137
    worker_process()
    assert "already_recovered" in [e.type for e in ledger.events_for_run(run)]


def test_fault_environment_variable_is_parsed(monkeypatch):
    monkeypatch.setenv("UNDOABLE_FAULTS", "email.send=fail_before:2, payments.refund=lose_response")
    assert faults.arm_from_env() == ["email.send=fail_before:2", "payments.refund=lose_response"]
    with pytest.raises(ValueError):
        monkeypatch.setenv("UNDOABLE_FAULTS", "email.send=explode")
        faults.arm_from_env()
