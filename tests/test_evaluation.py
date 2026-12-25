import pytest

from app.bootstrap import bootstrap_contracts
from app.contracts.store import ContractStore, reset_registry
from app.evaluation.observe import Observation, observe
from app.evaluation.report import render_markdown, summarise, wilson
from app.evaluation.runner import classify, run_evaluation
from app.evaluation.setups import Outcome
from app.evaluation.trials import Trial, build_trials
from app.ledger.db import reset_ledger
from app.ledger.store import Ledger
from app.scenarios import Demo
from app.world import faults, github_world
from app.world.db import reset_world
from app.world.registry import run_operation


# ---------- the trials ----------
def test_the_trial_set_has_the_promised_shape():
    trials = build_trials(1)
    counts = {}
    for t in trials:
        counts[t.category] = counts.get(t.category, 0) + 1
    assert counts == {"control": 10, "clean_failure": 10, "lost_response": 10, "outside_change": 15, "crash_in_recovery": 15}
    assert len(build_trials(2)) == 120


def test_the_trials_are_reproducible_and_the_seed_matters():
    assert build_trials(1, seed=7) == build_trials(1, seed=7)
    assert build_trials(1, seed=7) != build_trials(1, seed=8)


def test_every_step_is_tested_equally_often():
    for category in ("clean_failure", "lost_response"):
        steps = [t.fault_step for t in build_trials(3) if t.category == category]
        assert {s: steps.count(s) for s in set(steps)} == {"charge": 10, "issue": 10, "email": 10}


# ---------- reading the real world ----------
@pytest.fixture()
def world(fake_github):
    try:
        reset_world()
    except Exception as exc:
        pytest.skip(f"PostgreSQL not available: {type(exc).__name__}")
    return fake_github


def test_the_observer_sees_effects_and_duplicates(world):
    ref, marker = "o-1", "order-o-1"
    run_operation("inventory.reserve", {"sku": "WIDGET-1", "qty": "2", "order_ref": ref})
    charge = run_operation("payments.charge", {"order_ref": ref, "amount": "2500", "idempotency_key": "k"})
    run_operation("github.create_issue", {"title": "t", "body": "b", "marker": marker})
    run_operation("email.send", {"order_ref": ref, "to": "a@b.c", "subject": "s"})
    obs = observe(ref, marker)
    assert obs.is_complete(2500) and obs.duplicates() == []

    run_operation("github.create_issue", {"title": "again", "body": "b", "marker": marker})
    run_operation("email.send", {"order_ref": ref, "to": "a@b.c", "subject": "s"})
    obs = observe(ref, marker)
    assert obs.duplicates() == ["2 emails", "2 tickets"] and not obs.is_complete(2500)

    run_operation("payments.refund", {"charge_id": charge["charge_id"], "amount": "2500"})
    run_operation("inventory.release", {"order_ref": ref})
    assert "money still taken" not in observe(ref, marker).active_effects()
    assert "stock still held" not in observe(ref, marker).active_effects()


# ---------- the verdicts ----------
def obs(**kw) -> Observation:
    base = dict(reservations_held=0, charges=0, net_charged=0, emails=0, issues_total=0, issues_open=0, issue_comments=0)
    return Observation(**{**base, **kw})


TRIAL = Trial("t", "control")
COMPLETE = obs(reservations_held=1, charges=1, net_charged=2500, emails=1, issues_total=1, issues_open=1)


def test_a_finished_order_is_clean():
    assert classify(TRIAL, COMPLETE, Outcome(True))["result"] == "clean"


def test_a_fully_rolled_back_order_is_clean_even_if_a_closed_ticket_remains():
    rolled = obs(charges=1, net_charged=0, issues_total=1, issues_open=0)
    assert classify(TRIAL, rolled, Outcome(True))["result"] == "clean"


def test_leftovers_nobody_flagged_are_a_failure_and_a_false_claim_if_it_said_recovered():
    left = obs(reservations_held=1, charges=1, net_charged=2500)
    v = classify(TRIAL, left, Outcome(claims_success=True))
    assert v["result"] == "failed" and v["silent_orphans"] == 2 and v["false_claim"] is True
    assert classify(TRIAL, left, Outcome(claims_success=False))["false_claim"] is False


def test_leftovers_that_were_flagged_to_a_person_are_a_safe_stop():
    left = obs(reservations_held=1, charges=1, net_charged=2500)
    v = classify(TRIAL, left, Outcome(claims_success=False, escalated=True))
    assert v["result"] == "safe_stop" and v["flagged_orphans"] == 2 and v["silent_orphans"] == 0


def test_duplicates_are_a_failure_even_when_a_person_was_told():
    dup = obs(charges=1, net_charged=0, emails=2)
    assert classify(TRIAL, dup, Outcome(False, escalated=True))["result"] == "failed"


def test_closing_a_ticket_a_person_commented_on_is_a_wrong_undo():
    trial = Trial("t", "outside_change", "email", "fail", interference=True)
    closed = obs(charges=1, net_charged=0, issues_total=1, issues_open=0, issue_comments=1)
    v = classify(trial, closed, Outcome(True))
    assert v["wrong_undo"] is True and v["result"] == "failed"
    left_open = obs(reservations_held=1, charges=1, net_charged=2500, issues_total=1, issues_open=1, issue_comments=1)
    assert classify(trial, left_open, Outcome(False, escalated=True))["result"] == "safe_stop"


# ---------- the statistics ----------
def test_wilson_interval_behaves():
    assert wilson(0, 0) == (0.0, 0.0)
    low, high = wilson(10, 10)
    assert 0.7 < low < 0.75 and high == 1.0
    low, high = wilson(0, 60)
    assert low == 0.0 and 0.05 < high < 0.07            # zero failures in 60 does not prove "never"
    low, high = wilson(30, 60)
    assert low < 0.5 < high and 0 <= low and high <= 1


def test_the_report_states_its_limits_and_every_number():
    rows = [{"setup": s, "category": "control", "result": r, "silent_orphans": 0, "flagged_orphans": 0, "duplicates": [],
             "wrong_undo": False, "false_claim": False} for s, r in [("none", "clean"), ("saga", "clean"), ("undoable", "clean")]]
    text = render_markdown(summarise(rows), seed=7, scale=1)
    for needle in ("Headline results", "By kind of fault", "GitHub is simulated", "written by the author",
                   "No recovery", "Hand-written saga", "Undoable", "confidence interval"):
        assert needle in text


# ---------- the whole comparison, in miniature ----------
def test_the_three_setups_behave_as_designed(world):
    reset_ledger(); reset_registry()
    store = ContractStore()
    assert bootstrap_contracts(store, "test", log=lambda m: None)
    demo = Demo(store, Ledger(), fast=True)
    trials = [Trial("control", "control"),
              Trial("fail-charge", "clean_failure", "charge", "fail"),
              Trial("lost-issue", "lost_response", "issue", "lost"),
              Trial("person", "outside_change", "email", "fail", interference=True),
              Trial("crash", "crash_in_recovery", "email", "fail", crash_in_recovery=True)]
    rows = run_evaluation(trials, demo)
    got = {(r["trial"], r["setup"]): r for r in rows}

    expected = {
        "none": {"control": "clean", "fail-charge": "failed", "lost-issue": "failed", "person": "failed", "crash": "failed"},
        "saga": {"control": "clean", "fail-charge": "clean", "lost-issue": "failed", "person": "failed", "crash": "failed"},
        "undoable": {"control": "clean", "fail-charge": "clean", "lost-issue": "clean", "person": "safe_stop", "crash": "clean"},
    }
    for setup, trials_expected in expected.items():
        for trial, result in trials_expected.items():
            assert got[(trial, setup)]["result"] == result, (setup, trial, got[(trial, setup)])

    assert got[("lost-issue", "saga")]["duplicates"] == ["2 tickets"]          # a retry made a second ticket
    assert got[("person", "saga")]["wrong_undo"] is True                       # it closed the ticket anyway
    assert got[("person", "undoable")]["wrong_undo"] is False and got[("person", "undoable")]["silent_orphans"] == 0
    assert all(r["silent_orphans"] == 0 and not r["duplicates"] and not r["false_claim"]
               for r in rows if r["setup"] == "undoable")
    faults.clear()


def test_running_the_same_trials_twice_gives_the_same_answers(world):
    reset_ledger(); reset_registry()
    store = ContractStore()
    bootstrap_contracts(store, "test", log=lambda m: None)
    demo = Demo(store, Ledger(), fast=True)
    trials = [Trial("a", "clean_failure", "issue", "fail"), Trial("b", "lost_response", "email", "lost")]
    first = [(r["trial"], r["setup"], r["result"]) for r in run_evaluation(trials, demo)]
    second = [(r["trial"], r["setup"], r["result"]) for r in run_evaluation(trials, demo)]
    assert first == second
