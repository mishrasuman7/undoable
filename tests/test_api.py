import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.api.jobs import JobBusy, Jobs, RateLimiter
from app.api.server import create_app
from app.api.supervisor import WorkerSupervisor
from app.contracts.store import ContractStore, reset_registry
from app.ledger.db import reset_ledger
from app.ledger.store import Ledger
from app.scenarios import Demo
from app.world import faults
from app.world.db import reset_world
from app.world.registry import run_operation
from tests.helpers import validated

CONTRACTS = ("inventory_reserve.json", "payments_charge.json", "github_create_issue.json", "email_send.json")


class Scripted:
    def __init__(self, *answers):
        self.answers = list(answers)

    def complete_json(self, system, user):
        return self.answers.pop(0)


def build(fake_github, *, llm=None, rate_limit=(1000, 60)):
    try:
        reset_world(); reset_ledger(); reset_registry()
    except Exception as exc:
        pytest.skip(f"PostgreSQL not available: {type(exc).__name__}")
    store, ledger = ContractStore(), Ledger()
    for name in CONTRACTS:
        c = validated(name)
        store.save(c)
        store.approve(c.id, "tester")
    demo = Demo(store, ledger, fast=True)
    return create_app(demo_factory=lambda: demo, llm_factory=lambda: llm, supervise_worker=False,
                      rate_limit=rate_limit), demo


@pytest.fixture()
def client(fake_github):
    app, demo = build(fake_github)
    with TestClient(app) as c:
        c.demo = demo
        yield c
    faults.disable_persistent()


def wait(client, job, timeout=90):
    end = time.time() + timeout
    while time.time() < end:
        got = client.get(f"/api/jobs/{job['id']}").json()
        if got["status"] != "running":
            return got
        time.sleep(0.1)
    raise AssertionError("the job did not finish")


def order(client, **body):
    r = client.post("/api/orders", json=body)
    assert r.status_code == 200, r.text
    done = wait(client, r.json())
    assert done["status"] == "done", done
    return done["result"]


# ---------- the page and state ----------
def test_the_page_is_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "Undoable" in r.text and r.headers["content-type"].startswith("text/html")


def test_health_endpoints(client):
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/health/db").json() == {"status": "ok"}


def test_state_summarises_the_system(client):
    s = client.get("/api/state").json()
    assert s["contracts_ready"] is True and s["worker"] == {"supervised": False}
    assert {row["sku"] for row in s["world"]["stock"]} == {"WIDGET-1", "GADGET-2", "GIZMO-3"}
    assert s["scenarios"] == ["happy", "failure", "lost_response", "conflict", "worker_crash"]
    assert {c["id"] for c in s["contracts"]} == {"inventory.reserve", "payments.charge", "github.create_issue", "email.send"}


def test_unapproved_contracts_stop_the_demo_with_a_clear_message(client):
    client.demo.store.save(validated("email_send.json"))
    s = client.get("/api/state").json()
    assert s["contracts_ready"] is False
    r = client.post("/api/scenarios/happy/run")
    assert r.status_code == 409 and "bootstrap_demo" in r.json()["detail"]
    assert client.post("/api/orders", json={}).status_code == 409


# ---------- running a scenario from the page ----------
def test_a_stranger_can_run_a_scenario_and_read_the_result(client):
    r = client.post("/api/scenarios/failure/run")
    assert r.status_code == 200
    done = wait(client, r.json())
    assert done["status"] == "done" and done["result"]["passed"] is True
    recovery = done["result"]["recovery"]
    assert recovery["headline"].startswith("RECOVERED") and recovery["fully_recovered"]

    runs = client.get("/api/runs").json()
    assert [x["run_id"] for x in runs] == [done["result"]["run_id"]]
    detail = client.get(f"/api/runs/{runs[0]['run_id']}").json()
    assert detail["report"]["headline"].startswith("RECOVERED") and detail["run"]["status"] == "recovered"
    assert [e["operation"] for e in detail["effects"]][:2] == ["inventory.reserve", "payments.charge"]
    assert "undo_intent" in [e["type"] for e in detail["events"]]


def test_every_scenario_can_be_started(client):
    for name in ("happy", "lost_response", "conflict"):
        done = wait(client, client.post(f"/api/scenarios/{name}/run").json())
        assert done["result"]["passed"], (name, [c for c in done["result"]["checks"] if not c["passed"]])


def test_an_unknown_scenario_is_a_404(client):
    assert client.post("/api/scenarios/nope/run").status_code == 404


def test_the_report_names_the_people_who_decided(client):
    done = wait(client, client.post("/api/scenarios/conflict/run").json())
    decisions = done["result"]["recovery"]["decisions"]
    assert {d["by"] for d in decisions} == {"Demo Approver", "tester"}
    text = " ".join(d["what"] for d in decisions)
    assert "recovery contract" in text and "although someone else had changed it" in text and "approved running email.send" in text


# ---------- custom orders ----------
def test_a_good_custom_order_completes(client):
    result = order(client, pre_approve_by="Suman")
    assert result["status"] == "completed"
    assert client.get(f"/api/runs/{result['run_id']}").json()["run"]["status"] == "completed"


def test_an_order_that_needs_approval_waits_and_then_continues(client):
    result = order(client)                                              # nobody pre-approved the email
    assert result["status"] == "awaiting_approval"
    detail = client.get(f"/api/runs/{result['run_id']}").json()
    assert detail["awaiting_approval"] is True
    assert client.post(f"/api/runs/{result['run_id']}/approve", json={"by": ""}).status_code == 422
    done = client.post(f"/api/runs/{result['run_id']}/approve", json={"by": "Suman Mishra"})
    assert done.status_code == 200 and done.json()["status"] == "completed"
    assert client.post(f"/api/runs/{result['run_id']}/approve", json={"by": "Suman"}).status_code == 400


def test_an_order_can_be_made_to_go_wrong_and_the_worker_recovers_it(client):
    result = order(client, problem="email_fails", pre_approve_by="Suman", create_issue=False)
    assert result["status"] == "failed"
    ran = client.post("/api/worker/run-once").json()
    assert ran["exit_code"] == 0 and "recovered" in ran["output"]
    detail = client.get(f"/api/runs/{result['run_id']}").json()
    assert detail["run"]["status"] == "recovered" and detail["report"]["fully_recovered"]


def test_the_worker_can_be_killed_from_the_page_and_a_new_one_finishes(client):
    result = order(client, problem="email_fails_and_worker_killed", pre_approve_by="Suman", create_issue=False)
    assert [f["mode"] for f in client.get("/api/state").json()["faults"]] == ["fail_before", "crash_after"][1:] \
        or any(f["mode"] == "crash_after" for f in client.get("/api/state").json()["faults"])
    first = client.post("/api/worker/run-once").json()
    assert first["exit_code"] == 137                                   # killed in the middle of the job
    assert client.get(f"/api/runs/{result['run_id']}").json()["run"]["status"] == "recovering"
    second = client.post("/api/worker/run-once").json()
    assert second["exit_code"] == 0
    detail = client.get(f"/api/runs/{result['run_id']}").json()
    assert detail["run"]["status"] == "recovered"
    assert run_operation("payments.get_charge", {"order_ref": result["order_ref"]})["refunded_amount"] == 2500


def test_the_page_can_resolve_a_conflict_with_a_named_person(client):
    result = order(client, problem="email_fails", pre_approve_by="Suman")
    run_id = result["run_id"]
    run_operation("github.add_comment", {"issue_number": "1", "body": "I am on it"})
    assert client.demo.engine.recover(run_id).status == "needs_human"
    pending = client.get(f"/api/runs/{run_id}").json()["pending_conflicts"]
    assert len(pending) == 1 and "comment_count" in pending[0]["differences"][0]

    assert client.post(f"/api/runs/{run_id}/override", json={"by": "", "effect_id": pending[0]["effect_id"]}).status_code == 422
    ok = client.post(f"/api/runs/{run_id}/override", json={"by": "Suman Mishra", "effect_id": pending[0]["effect_id"]})
    assert ok.status_code == 200
    assert client.get(f"/api/runs/{run_id}").json()["pending_conflicts"] == []
    assert client.demo.engine.recover(run_id, override=client.demo.ledger.overrides_for_run(run_id)).status == "recovered"


def test_a_fresh_verification_can_be_requested(client):
    result = order(client, problem="email_fails", pre_approve_by="Suman", create_issue=False)
    client.demo.engine.recover(result["run_id"])
    fresh = client.post(f"/api/runs/{result['run_id']}/verify").json()
    assert fresh["consistent"] and fresh["fully_recovered"]
    assert client.post("/api/runs/nope/verify").status_code == 404
    assert client.get("/api/runs/nope").status_code == 404


def test_an_unknown_product_is_refused(client):
    assert client.post("/api/orders", json={"sku": "PIANO-9"}).status_code == 400


# ---------- faults, intake, reset, limits ----------
def test_faults_can_be_armed_listed_and_cleared(client):
    r = client.post("/api/faults", json={"operation": "email.send", "mode": "fail_before", "times": 2})
    assert r.json()["faults"][0]["remaining"] == 2
    assert client.get("/api/state").json()["faults"][0]["operation"] == "email.send"
    assert client.post("/api/faults", json={"operation": "nope.nope", "mode": "fail_before"}).status_code == 400
    assert client.post("/api/faults", json={"operation": "email.send", "mode": "explode"}).status_code == 422
    assert client.delete("/api/faults").json() == {"faults": []}


def test_a_hard_crash_armed_on_the_page_cannot_crash_the_server(client):
    client.post("/api/faults", json={"operation": "payments.refund", "mode": "crash_after"})
    result = order(client, problem="email_fails", pre_approve_by="Suman", create_issue=False)
    client.demo.engine.recover(result["run_id"])  # runs the refund in THIS process: the crash fault is ignored here
    assert client.get("/api/runs").json()[0]["status"] == "recovered"
    assert any(f["mode"] == "crash_after" for f in client.get("/api/state").json()["faults"])


def test_reset_restores_the_demo(client):
    wait(client, client.post("/api/scenarios/failure/run").json())
    order(client, pre_approve_by="Suman")
    assert client.post("/api/reset").json() == {"reset": True}
    assert client.get("/api/runs").json() == []
    assert {r["sku"]: r["available"] for r in client.get("/api/state").json()["world"]["stock"]}["WIDGET-1"] == 50
    assert client.get("/api/state").json()["contracts_ready"] is True      # approvals survive a reset


def test_reset_can_be_protected_by_a_token(client, monkeypatch):
    monkeypatch.setenv("DEMO_ADMIN_TOKEN", "s3cret")
    assert client.post("/api/reset").status_code == 403
    assert client.post("/api/reset", headers={"x-admin-token": "wrong"}).status_code == 403
    assert client.post("/api/reset", headers={"x-admin-token": "s3cret"}).status_code == 200


def test_plain_language_orders(fake_github):
    answer = json.dumps({"sku": "GADGET-2", "qty": 3, "amount_cents": 4500, "customer_email": "bob@example.com", "notes": "gift"})
    app, _ = build(fake_github, llm=Scripted(answer))
    with TestClient(app) as c:
        assert c.get("/api/state").json()["intake_available"] is True
        r = c.post("/api/intake", json={"text": "Bob would like three gadgets, 45 dollars"})
        assert r.status_code == 200 and r.json()["qty"] == 3 and "order_ref" not in r.json()


def test_plain_language_orders_need_a_model(client):
    assert client.get("/api/state").json()["intake_available"] is False
    assert client.post("/api/intake", json={"text": "three widgets please"}).status_code == 503


def test_a_confusing_plain_language_order_is_explained(fake_github):
    app, _ = build(fake_github, llm=Scripted("nope", "nope", "nope"))
    with TestClient(app) as c:
        assert c.post("/api/intake", json={"text": "gibberish"}).status_code == 422


def test_requests_are_rate_limited(fake_github):
    app, _ = build(fake_github, rate_limit=(2, 60))
    with TestClient(app) as c:
        assert c.delete("/api/faults").status_code == 200
        assert c.delete("/api/faults").status_code == 200
        r = c.delete("/api/faults")
        assert r.status_code == 429 and "Wait" in r.json()["detail"]


# ---------- the background pieces ----------
def test_jobs_report_results_errors_and_busyness():
    jobs, gate = Jobs(), threading.Event()
    slow = jobs.submit("slow", lambda: (gate.wait(5), {"ok": 1})[1])
    assert jobs.busy() and jobs.get(slow["id"])["status"] == "running"
    with pytest.raises(JobBusy):
        jobs.submit("second", lambda: {})
    gate.set()
    for _ in range(100):
        if jobs.get(slow["id"])["status"] != "running":
            break
        time.sleep(0.02)
    assert jobs.get(slow["id"])["status"] == "done" and jobs.get(slow["id"])["result"] == {"ok": 1}
    failing = jobs.submit("bad", lambda: 1 / 0)
    for _ in range(100):
        if jobs.get(failing["id"])["status"] != "running":
            break
        time.sleep(0.02)
    assert jobs.get(failing["id"])["status"] == "error" and "ZeroDivisionError" in jobs.get(failing["id"])["error"]
    assert jobs.get("nope") is None


def test_the_rate_limiter_forgets_old_requests(monkeypatch):
    limiter = RateLimiter(2, 10)
    now = [1000.0]
    monkeypatch.setattr("app.api.jobs.time.time", lambda: now[0])
    assert limiter.allow("a") and limiter.allow("a") and not limiter.allow("a") and limiter.allow("b")
    now[0] += 11
    assert limiter.allow("a")


def test_the_supervisor_restarts_a_worker_that_dies():
    import sys
    sup = WorkerSupervisor([sys.executable, "-c", "import sys, time; time.sleep(0.2); sys.exit(7)"], restart_delay=0.05)
    sup.start()
    try:
        for _ in range(100):
            if sup.status()["restarts"] >= 2:
                break
            time.sleep(0.05)
        status = sup.status()
        assert status["restarts"] >= 2 and status["last_exit_code"] == 7
    finally:
        sup.stop()


def test_the_supervisor_keeps_a_healthy_worker_running_and_stops_it_on_request():
    import sys
    sup = WorkerSupervisor([sys.executable, "-c", "import time; time.sleep(60)"], restart_delay=0.05)
    sup.start()
    try:
        for _ in range(100):
            if sup.status()["running"]:
                break
            time.sleep(0.05)
        assert sup.status()["running"] and sup.status()["pid"]
    finally:
        sup.stop()
    assert sup.status()["running"] is False
