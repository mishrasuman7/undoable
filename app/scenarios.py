"""The five demo scenarios. Each one runs a real order through the real system, makes something go wrong
in a specific way, and checks that the right thing happens. They are the demo and the acceptance test in one."""
import os
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from app.agent.order_agent import OrderAgent, OrderOutcome
from app.agent.request import OrderRequest
from app.contracts.store import ContractStore
from app.engine.recovery import RecoveryEngine, RecoveryReport
from app.engine.report import render_text
from app.gateway.gateway import Gateway
from app.ledger.store import Ledger
from app.world import faults
from app.world.db import connect
from app.world.registry import run_operation

ROOT = Path(__file__).resolve().parent.parent
REQUIRED_CONTRACTS = ["inventory.reserve", "payments.charge", "github.create_issue", "email.send"]
APPROVER = "Demo Approver"


@dataclass
class ScenarioResult:
    name: str
    title: str
    story: list[str]
    run_id: str | None = None
    order: dict | None = None
    recovery: dict | None = None
    checks: list[dict] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(c["passed"] for c in self.checks)

    def text(self) -> str:
        lines = [f"== {self.name}: {self.title}", *[f"   {s}" for s in self.story]]
        if self.recovery:
            lines += ["", render_text(self.recovery), ""]
        lines += [f"   {'PASS' if c['passed'] else 'FAIL'}  {c['name']}" + (f": {c['detail']}" if c["detail"] else "")
                  for c in self.checks]
        return "\n".join(lines)


class MissingContracts(Exception):
    pass


def require_contracts(store: ContractStore) -> None:
    missing = []
    for op in REQUIRED_CONTRACTS:
        c = store.get(op)
        if c is None or c.state.value != "approved":
            missing.append(op)
    if missing:
        raise MissingContracts("these contracts are not approved yet: " + ", ".join(missing) +
                               '. Run: python -m scripts.bootstrap_demo --by "Your Name"')


class Demo:
    """Wires the whole system together."""

    def __init__(self, store: ContractStore | None = None, ledger: Ledger | None = None, *, fast: bool = False):
        self.store = store or ContractStore()
        self.ledger = ledger or Ledger()
        slow = dict(baseline_delay=0, sleep=lambda s: None) if fast else {}
        self.gateway = Gateway(self.store, self.ledger, **slow)
        engine_args = dict(settle_attempts=1, settle_delay=0, resolve_attempts=3, resolve_delay=0,
                           sleep=lambda s: None) if fast else {}
        self.engine = RecoveryEngine(self.ledger, **engine_args)
        self.agent = OrderAgent(self.gateway, self.ledger, self.store)

    def new_request(self, name: str, include_github: bool = True, **overrides) -> OrderRequest:
        data = dict(order_ref=f"demo-{name.replace('_', '-')}-{uuid.uuid4().hex[:5]}", sku="WIDGET-1", qty=2,
                    amount_cents=2500, customer_email="ada@example.com", notes="demo order",
                    create_issue=include_github, notify_customer=True, approved_by=APPROVER)
        return OrderRequest(**{**data, **overrides})


# ---------- reading the real systems ----------
def _stock(sku="WIDGET-1") -> int:
    return run_operation("inventory.get_stock", {"sku": sku})["available"]


def _charge(ref: str) -> dict:
    return run_operation("payments.get_charge", {"order_ref": ref})


def _issue(ref: str) -> dict:
    return run_operation("github.find_issue_by_marker", {"marker": f"order-{ref}"})


def _email(ref: str) -> bool:
    return run_operation("email.get_status", {"order_ref": ref})["exists"]


def _charge_rows(ref: str) -> int:
    with connect() as conn:
        return conn.execute("SELECT count(*) AS n FROM world.charges WHERE order_ref=%s", (ref,)).fetchone()["n"]


class _Checks:
    def __init__(self, result: ScenarioResult):
        self.result = result

    def __call__(self, name: str, passed: bool, detail: str = "") -> None:
        self.result.checks.append({"name": name, "passed": bool(passed), "detail": detail})


def _finish(result: ScenarioResult, outcome: OrderOutcome | None, report: RecoveryReport | None) -> ScenarioResult:
    result.run_id = outcome.run_id if outcome else None
    result.order = {"status": outcome.status, "steps": outcome.steps, "message": outcome.message} if outcome else None
    result.recovery = report.document if report else None
    return result


# ---------- the scenarios ----------
def happy(demo: Demo, include_github: bool = True) -> ScenarioResult:
    r = ScenarioResult("happy", "Everything works", [
        "An order is reserved, charged, ticketed and confirmed by email.",
        "Nothing goes wrong, so nothing is undone: this is what normal looks like."])
    check = _Checks(r)
    req, before = demo.new_request("happy", include_github), _stock()
    out = demo.agent.start(req)
    check("the order completed", out.status == "completed", out.message)
    check("stock was reserved", _stock() == before - req.qty)
    check("the customer was charged once", _charge(req.order_ref)["status"] == "succeeded" and _charge_rows(req.order_ref) == 1)
    if include_github:
        check("the fulfilment ticket is open", _issue(req.order_ref)["state"] == "open")
    check("the confirmation email was sent", _email(req.order_ref))
    check("the run is marked completed", demo.ledger.get_run(out.run_id).status == "completed")
    return _finish(r, out, None)


def failure(demo: Demo, include_github: bool = True) -> ScenarioResult:
    step = "github.create_issue" if include_github else "email.send"
    r = ScenarioResult("failure", "A step fails halfway", [
        f"The order reserves stock and takes payment, then {step} fails.",
        "Recovery undoes the earlier steps, newest first, and checks the real systems afterwards."])
    check = _Checks(r)
    req, before = demo.new_request("failure", include_github), _stock()
    faults.arm(step, "fail_before")
    out = demo.agent.start(req, auto_recover=False)
    check("the agent stopped at the failing step", out.status == "failed" and step in out.message, out.message)
    check("money was taken and stock held (the problem is real)",
          _charge(req.order_ref)["status"] == "succeeded" and _stock() == before - req.qty)
    rep = demo.engine.recover(out.run_id)
    check("recovery finished and was verified", rep.status == "recovered" and rep.document["fully_recovered"])
    check("stock is back", _stock() == before)
    check("the customer was refunded", _charge(req.order_ref)["status"] == "refunded")
    check("no email was sent", not _email(req.order_ref))
    if include_github:
        check("no ticket was left behind", _issue(req.order_ref)["exists"] is False)
    return _finish(r, out, rep)


def lost_response(demo: Demo, include_github: bool = True) -> ScenarioResult:
    r = ScenarioResult("lost_response", "A payment response is lost", [
        "The payment goes through, but the reply never arrives: nobody knows if the customer was charged.",
        "Recovery checks the real system first, and never charges a second time."])
    check = _Checks(r)
    req, before = demo.new_request("lost-response", include_github), _stock()
    faults.arm("payments.charge", "lose_response")
    out = demo.agent.start(req, auto_recover=False)
    check("the agent stopped, unsure about the charge", out.status == "failed" and "unknown" in out.message, out.message)
    check("the customer WAS charged (exactly once)", _charge_rows(req.order_ref) == 1)
    rep = demo.engine.recover(out.run_id)
    check("recovery settled the unknown outcome and finished", rep.status == "recovered")
    check("it settled it with a safe repeat of the same request",
          any("safe repeat" in x.get("method", "") for x in rep.resolved), str([x.get("method") for x in rep.resolved]))
    check("still exactly one charge, never a second", _charge_rows(req.order_ref) == 1)
    check("the customer was refunded and stock is back", _charge(req.order_ref)["status"] == "refunded" and _stock() == before)
    return _finish(r, out, rep)


def conflict(demo: Demo, include_github: bool = True) -> ScenarioResult:
    if not include_github:
        raise MissingContracts("the conflict scenario needs GitHub (a person comments on the ticket)")
    r = ScenarioResult("conflict", "A person changes something", [
        "The order fails at the last step. Meanwhile a person comments on the fulfilment ticket.",
        "Recovery refuses to close it behind their back, and waits for a named person to decide."])
    check = _Checks(r)
    req, before = demo.new_request("conflict"), _stock()
    faults.arm("email.send", "fail_before")
    out = demo.agent.start(req, auto_recover=False)
    check("the order failed at the email step", out.status == "failed", out.message)
    run_operation("github.add_comment", {"issue_number": str(_issue(req.order_ref)["issue_number"]),
                                         "body": "A person is looking into this - please leave it open."})
    first = demo.engine.recover(out.run_id)
    check("recovery stopped and asked", first.status == "needs_human" and bool(first.conflicts),
          first.conflicts[0]["differences"][0] if first.conflicts else "")
    check("the ticket was left open and nothing older was touched",
          _issue(req.order_ref)["state"] == "open" and _stock() == before - req.qty)
    effect_id = first.conflicts[0]["effect_id"]
    demo.ledger.grant_override(out.run_id, effect_id, APPROVER)
    second = demo.engine.recover(out.run_id, override=demo.ledger.overrides_for_run(out.run_id))
    check("after a named person approved, recovery finished", second.status == "recovered", f"approved by {APPROVER}")
    check("the ticket is closed and everything is restored",
          _issue(req.order_ref)["state"] == "closed" and _stock() == before and _charge(req.order_ref)["status"] == "refunded")
    return _finish(r, out, second)


def worker_crash(demo: Demo, include_github: bool = True, python: str = sys.executable,
                 external_worker: Callable[[], dict] | None = None, wait_seconds: float = 90) -> ScenarioResult:
    """external_worker: when a background worker is already running (the deployed app), use it instead of
    starting worker processes here. It must return {"restarts": <how many times it has been restarted>}."""
    r = ScenarioResult("worker_crash", "The recovery worker is killed", [
        "The order fails. The background worker starts undoing it, and is killed right after issuing the refund.",
        "A new worker takes over, notices the refund already happened, and finishes the job."])
    check = _Checks(r)
    req, before = demo.new_request("worker-crash", include_github), _stock()
    faults.arm("email.send", "fail_before")
    restarts_before = external_worker()["restarts"] if external_worker else 0

    faults.arm_persistent("payments.refund", "crash_after")
    out = demo.agent.start(req)
    check("the order failed", out.status == "failed", out.message)

    if external_worker:
        deadline = time.time() + wait_seconds
        while time.time() < deadline and demo.ledger.get_run(out.run_id).status != "recovered":
            time.sleep(0.5)
        check("the worker was killed and restarted", external_worker()["restarts"] > restarts_before)
        check("the replacement worker finished the job", demo.ledger.get_run(out.run_id).status == "recovered")
    else:
        def worker() -> subprocess.CompletedProcess:
            env = {**os.environ, "PYTHONPATH": str(ROOT)}
            env.pop("UNDOABLE_FAULTS", None)
            return subprocess.run([python, "-m", "app.worker", "--once"], cwd=ROOT, env=env,
                                  capture_output=True, text=True, timeout=180)

        first = worker()
        check("worker 1 was killed in the middle of the job", first.returncode == 137, f"exit code {first.returncode}")
        check("the refund had happened but was never written down",
              _charge(req.order_ref)["status"] == "refunded" and demo.ledger.get_run(out.run_id).status == "recovering")
        second = worker()
        check("worker 2 finished the job", second.returncode == 0 and demo.ledger.get_run(out.run_id).status == "recovered",
              (second.stdout + second.stderr).strip()[-200:])
    check("the customer was refunded exactly once", _charge(req.order_ref)["refunded_amount"] == req.amount_cents)
    check("stock is back", _stock() == before)
    from app.engine.report import latest_report
    return _finish(r, out, _Report(latest_report(demo.ledger, out.run_id)))


class _Report:
    def __init__(self, document):
        self.document = document


SCENARIOS: dict[str, Callable] = {"happy": happy, "failure": failure, "lost_response": lost_response,
                                  "conflict": conflict, "worker_crash": worker_crash}


def run_scenario(name: str, demo: Demo, **kwargs) -> ScenarioResult:
    if name not in SCENARIOS:
        raise KeyError(f"unknown scenario '{name}'. Choose from: {', '.join(SCENARIOS)}")
    faults.clear()
    faults.clear_persistent()
    try:
        return SCENARIOS[name](demo, **kwargs)
    finally:
        faults.clear()
        faults.clear_persistent()
