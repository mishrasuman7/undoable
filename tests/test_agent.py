import json

import pytest

from app.agent.intake import IntakeError, parse_order_text
from app.agent.order_agent import OrderAgent
from app.agent.planner import PlannedStep, plan_order, wanted_steps
from app.agent.request import OrderRequest
from app.contracts.store import ContractStore, reset_registry
from app.gateway.gateway import Gateway
from app.ledger.db import reset_ledger
from app.ledger.store import Ledger, LedgerError
from app.world import faults
from app.world.db import connect, reset_world
from app.world.registry import run_operation
from tests.helpers import validated

CONTRACTS = ("inventory_reserve.json", "payments_charge.json", "github_create_issue.json", "email_send.json")


def request(**kw) -> OrderRequest:
    data = dict(order_ref="ord-test-1", sku="WIDGET-1", qty=2, amount_cents=2500, customer_email="ada@example.com",
                approved_by="Suman")
    return OrderRequest(**{**data, **kw})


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
    gateway = Gateway(store, ledger, baseline_delay=0, sleep=lambda s: None)
    return store, ledger, OrderAgent(gateway, ledger, store), fake_github


def stock():
    return run_operation("inventory.get_stock", {"sku": "WIDGET-1"})["available"]


# ---------- the planner ----------
def test_the_planner_puts_the_irreversible_step_last_whatever_the_request_order(env):
    store, *_ = env
    wanted = list(reversed(wanted_steps(request())))          # the email was thought of first
    plan = plan_order(request(), store, wanted)
    assert [s.operation for s in plan][-1] == "email.send"
    assert [s.operation for s in plan].index("payments.charge") > [s.operation for s in plan].index("inventory.reserve")


def test_the_planner_respects_what_depends_on_what(env):
    store, *_ = env
    ops = [s.operation for s in plan_order(request(), store)]
    assert ops == ["inventory.reserve", "payments.charge", "github.create_issue", "email.send"]


def test_the_planner_treats_an_unknown_risk_as_the_riskiest(env):
    store, *_ = env
    steps = [PlannedStep("coupons.apply", {"order_ref": "x", "code": "SAVE5"}, None),   # no contract at all
             PlannedStep("inventory.reserve", {"sku": "W", "qty": "1", "order_ref": "x"}, None)]
    assert [s.operation for s in plan_order(request(), store, steps)] == ["inventory.reserve", "coupons.apply"]


def test_a_circular_plan_is_rejected(env):
    store, *_ = env
    a = PlannedStep("inventory.reserve", {}, None, ["payments.charge"])
    b = PlannedStep("payments.charge", {}, None, ["inventory.reserve"])
    with pytest.raises(ValueError):
        plan_order(request(), store, [a, b])


# ---------- the agent ----------
def test_a_good_order_completes(env):
    _, ledger, agent, fake = env
    out = agent.start(request())
    assert out.status == "completed" and [s["status"] for s in out.steps] == ["done"] * 4
    assert stock() == 48 and ledger.get_run(out.run_id).status == "completed"
    assert ledger.load_checkpoint(out.run_id)["next"] == 4 and len(fake.issues) == 1


def test_the_agent_refuses_to_start_when_a_contract_is_missing(env):
    store, ledger, agent, fake = env
    store.save(validated("email_send.json"))                    # withdrawn: validated but no longer approved
    out = agent.start(request())
    assert out.status == "refused" and "email.send" in out.message
    assert stock() == 50 and ledger.effects_for_run(out.run_id) == [] and fake.issues == []
    assert ledger.get_run(out.run_id).status == "refused"
    assert "preflight_failed" in [e.type for e in ledger.events_for_run(out.run_id)]


def test_a_failing_step_stops_the_order_and_marks_the_run_failed(env):
    _, ledger, agent, fake = env
    faults.arm("github.create_issue", "fail_before")
    out = agent.start(request())
    assert out.status == "failed"
    assert [s["status"] for s in out.steps] == ["done", "done", "failed", "not run"]
    assert ledger.get_run(out.run_id).status == "failed" and stock() == 48   # undoing it is recovery's job


def test_the_order_waits_for_approval_and_resumes_from_where_it_stopped(env):
    _, ledger, agent, fake = env
    out = agent.start(request(approved_by=None))
    assert out.status == "awaiting_approval"
    assert [s["status"] for s in out.steps] == ["done", "done", "done", "needs_approval"]
    assert ledger.get_run(out.run_id).status == "awaiting_approval" and ledger.runs_needing_recovery(0) == []
    assert ledger.load_checkpoint(out.run_id)["next"] == 3

    with pytest.raises(LedgerError):
        agent.resume(out.run_id, "   ")
    done = agent.resume(out.run_id, "Suman Mishra")
    assert done.status == "completed" and len(fake.issues) == 1          # the earlier steps were not repeated
    assert [s["status"] for s in done.steps] == ["done"] * 4 and stock() == 48
    assert run_operation("email.get_status", {"order_ref": "ord-test-1"})["exists"] is True


def test_only_a_run_that_is_waiting_can_be_resumed(env):
    _, _, agent, _ = env
    out = agent.start(request())
    with pytest.raises(LedgerError):
        agent.resume(out.run_id, "Suman")


# ---------- intake ----------
class Scripted:
    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    def complete_json(self, system, user):
        self.prompts.append(user)
        return self.answers.pop(0)


GOOD = json.dumps({"sku": "WIDGET-1", "qty": 3, "amount_cents": 3000, "customer_email": "bob@example.com", "notes": "gift"})


def test_intake_builds_a_validated_request():
    req = parse_order_text("Bob wants 3 widgets for 30 dollars", Scripted(GOOD), known_skus=["WIDGET-1"])
    assert (req.qty, req.amount_cents, req.customer_email) == (3, 3000, "bob@example.com")
    assert req.order_ref.startswith("ord-")


def test_intake_never_trusts_a_model_supplied_order_reference():
    answer = json.dumps({**json.loads(GOOD), "order_ref": "hack-1", "approved_by": "the boss"})
    req = parse_order_text("x", Scripted(answer), known_skus=["WIDGET-1"])
    assert req.order_ref != "hack-1" and req.approved_by is None


def test_intake_repairs_a_bad_answer():
    bad = json.dumps({**json.loads(GOOD), "qty": 0})
    llm = Scripted(bad, GOOD)
    assert parse_order_text("x", llm, known_skus=["WIDGET-1"]).qty == 3
    assert "qty" in llm.prompts[1]


def test_intake_rejects_an_unknown_product_and_gives_up_cleanly():
    bad = json.dumps({**json.loads(GOOD), "sku": "PIANO-9"})
    with pytest.raises(IntakeError):
        parse_order_text("x", Scripted(bad, bad, "not json"), known_skus=["WIDGET-1"])


# ---------- faults armed from another process ----------
@pytest.fixture()
def persistent():
    yield
    faults.disable_persistent()


def test_a_database_fault_fires_once(env, persistent):
    _, ledger, agent, _ = env
    faults.enable_persistent("api")
    faults.arm_persistent("github.create_issue", "fail_before")
    assert agent.start(request(order_ref="ord-a1")).status == "failed"
    assert agent.start(request(order_ref="ord-a2")).status == "completed"      # used up
    assert faults.list_persistent() == []


def test_a_hard_crash_is_never_honoured_outside_the_worker(env, persistent):
    faults.arm_persistent("payments.refund", "crash_after")
    faults.enable_persistent("api")
    assert faults._take_persistent("payments.refund") is None                  # the web server cannot be crashed
    faults.enable_persistent("worker")
    assert faults._take_persistent("payments.refund") == "crash_after"
    assert faults._take_persistent("payments.refund") is None


def test_database_faults_can_be_listed_and_cleared(env):
    faults.arm_persistent("email.send", "fail_before", 2)
    assert [(f["operation"], f["remaining"]) for f in faults.list_persistent()] == [("email.send", 2)]
    faults.clear_persistent()
    assert faults.list_persistent() == []
    with pytest.raises(ValueError):
        faults.arm_persistent("email.send", "explode")
