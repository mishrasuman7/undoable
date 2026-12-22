import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import pytest

from app.ledger.db import reset_ledger
from app.ledger.store import Ledger, LedgerError
from app.world.db import reset_world

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def ledger():
    try:
        reset_ledger()
    except Exception as exc:
        pytest.skip(f"PostgreSQL not available: {type(exc).__name__}")
    return Ledger()


def test_start_run_and_read_back(ledger):
    run_id = ledger.start_run("fulfil order 42")
    run = ledger.get_run(run_id)
    assert run.task == "fulfil order 42" and run.status == "running"


def test_unknown_run_is_an_error(ledger):
    with pytest.raises(LedgerError):
        ledger.get_run("nope")
    with pytest.raises(LedgerError):
        ledger.record_intent("nope", "payments.charge", {})


def test_intents_get_increasing_seq_and_stable_idempotency_keys(ledger):
    run_id = ledger.start_run("t", run_id="r1")
    a = ledger.record_intent(run_id, "inventory.reserve", {"sku": "W"})
    b = ledger.record_intent(run_id, "payments.charge", {"amount": "5"}, contract_id="payments.charge",
                             inputs={"order_ref": "o1"})
    assert (a.seq, b.seq) == (1, 2)
    assert (a.idempotency_key, b.idempotency_key) == ("r1:1", "r1:2")
    assert a.status == "intended" and b.contract_id == "payments.charge" and b.inputs == {"order_ref": "o1"}


def test_the_intent_is_on_record_before_anything_else_happens(ledger):
    run_id = ledger.start_run("t")
    ledger.record_intent(run_id, "payments.charge", {"amount": "5"})
    fresh = Ledger()  # a different object, a different connection
    assert [e.status for e in fresh.effects_for_run(run_id)] == ["intended"]


def test_success_path_and_event_history(ledger):
    run_id = ledger.start_run("t")
    e = ledger.record_intent(run_id, "payments.charge", {"amount": "5"})
    ledger.mark_succeeded(e.effect_id, {"charge_id": "ch_1"})
    ledger.mark_undone(e.effect_id, {"refund_id": "re_1"})
    done = ledger.get_effect(e.effect_id)
    assert done.status == "undone" and done.result["charge_id"] == "ch_1" and done.result["undo"]["refund_id"] == "re_1"
    assert [ev.type for ev in ledger.events_for_run(run_id)] == ["run_started", "intent", "succeeded", "undone"]


@pytest.mark.parametrize("start,illegal", [
    ("succeeded", "mark_failed"), ("succeeded", "mark_unknown"), ("failed", "mark_succeeded"),
    ("undone", "mark_succeeded"), ("undone", "mark_undo_failed"),
])
def test_impossible_status_changes_are_refused(ledger, start, illegal):
    run_id = ledger.start_run("t")
    e = ledger.record_intent(run_id, "x.y", {})
    if start == "succeeded":
        ledger.mark_succeeded(e.effect_id)
    elif start == "failed":
        ledger.mark_failed(e.effect_id, "boom")
    elif start == "undone":
        ledger.mark_succeeded(e.effect_id)
        ledger.mark_undone(e.effect_id)
    with pytest.raises(LedgerError):
        getattr(ledger, illegal)(e.effect_id, *(["why"] if illegal != "mark_succeeded" else []))


def test_unknown_can_be_settled_either_way(ledger):
    run_id = ledger.start_run("t")
    a = ledger.record_intent(run_id, "x.y", {})
    b = ledger.record_intent(run_id, "x.y", {})
    ledger.mark_unknown(a.effect_id, "timeout")
    ledger.mark_unknown(b.effect_id, "timeout")
    assert [e.seq for e in ledger.unresolved_effects(run_id)] == [1, 2]
    ledger.mark_succeeded(a.effect_id)
    ledger.mark_failed(b.effect_id, "status check says it never happened")
    assert ledger.unresolved_effects(run_id) == []


def test_effects_to_undo_are_newest_first_and_only_real_ones(ledger):
    run_id = ledger.start_run("t")
    ids = [ledger.record_intent(run_id, f"op.{i}", {}).effect_id for i in range(1, 6)]
    ledger.mark_succeeded(ids[0])
    ledger.mark_succeeded(ids[1])
    ledger.mark_failed(ids[2], "boom")
    ledger.mark_succeeded(ids[3])
    ledger.mark_undone(ids[3])
    # ids[4] is still only 'intended'
    assert [e.operation for e in ledger.effects_to_undo(run_id)] == ["op.2", "op.1"]
    assert [e.operation for e in ledger.unresolved_effects(run_id)] == ["op.5"]


def test_a_failed_undo_can_be_retried(ledger):
    run_id = ledger.start_run("t")
    e = ledger.record_intent(run_id, "x.y", {})
    ledger.mark_succeeded(e.effect_id)
    ledger.mark_undo_failed(e.effect_id, "refund endpoint down")
    assert [x.effect_id for x in ledger.effects_to_undo(run_id)] == [e.effect_id]
    ledger.mark_undone(e.effect_id)
    assert ledger.effects_to_undo(run_id) == []


def test_run_status_and_unfinished_runs(ledger):
    a, b, c = (ledger.start_run(t) for t in "abc")
    ledger.set_run_status(b, "completed")
    ledger.set_run_status(c, "recovering")
    assert {r.run_id for r in ledger.unfinished_runs()} == {a, c}
    with pytest.raises(LedgerError):
        ledger.set_run_status(a, "dancing")


def test_checkpoint_round_trip(ledger):
    run_id = ledger.start_run("t")
    assert ledger.load_checkpoint(run_id) is None
    ledger.checkpoint(run_id, {"next_step": 3, "plan": ["a", "b", "c"]})
    assert ledger.load_checkpoint(run_id) == {"next_step": 3, "plan": ["a", "b", "c"]}


def test_unusual_json_values_are_stored(ledger):
    run_id = ledger.start_run("t")
    e = ledger.record_intent(run_id, "x.y", {"note": "caf\u00e9 \u2713", "when": datetime(2026, 12, 21, 9, 0)})
    assert ledger.get_effect(e.effect_id).params["note"] == "caf\u00e9 \u2713"
    assert "2026-12-21" in ledger.get_effect(e.effect_id).params["when"]


def test_custom_events_are_kept_in_order(ledger):
    run_id = ledger.start_run("t")
    e = ledger.record_intent(run_id, "x.y", {})
    ledger.record_event(run_id, "undo_intent", {"step": 1}, effect_id=e.effect_id)
    assert [ev.type for ev in ledger.events_for_run(run_id)][-1] == "undo_intent"


def test_parallel_writers_never_share_a_sequence_number(ledger):
    run_id = ledger.start_run("t")
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda i: ledger.record_intent(run_id, "x.y", {"i": i}), range(24)))
    assert sorted(e.seq for e in ledger.effects_for_run(run_id)) == list(range(1, 25))


def test_resetting_the_demo_world_does_not_erase_the_ledger(ledger):
    run_id = ledger.start_run("t")
    ledger.record_intent(run_id, "x.y", {})
    reset_world()
    assert len(ledger.effects_for_run(run_id)) == 1


def test_a_crashed_program_leaves_its_intent_behind(ledger):
    code = ("import os\nfrom app.ledger.store import Ledger\nl = Ledger()\n"
            "l.start_run('t', run_id='crash-run')\n"
            "l.record_intent('crash-run', 'payments.charge', {'amount': '5'})\nos._exit(1)\n")
    proc = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert proc.returncode == 1
    assert [r.run_id for r in ledger.unfinished_runs()] == ["crash-run"]
    assert [e.status for e in ledger.unresolved_effects("crash-run")] == ["intended"]
