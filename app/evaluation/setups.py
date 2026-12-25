"""The three setups that are compared. All three are given the same order, the same faults and the same
real systems. The two baselines are written to be reasonable, not to lose (see BASELINE_NOTES)."""
from dataclasses import dataclass

from app.agent.request import OrderRequest
from app.engine.recovery import RecoveryEngine
from app.evaluation.trials import Trial
from app.world.faults import InjectedTimeout
from app.world.registry import run_operation

BASELINE_NOTES = {
    "none": "Calls each step in order. If one fails it stops. Nothing is undone.",
    "saga": ("A competent hand-written saga: tries each step, retries a timed-out call once (reusing the "
             "idempotency key for the payment, which supports one), and on failure undoes the steps it KNOWS "
             "succeeded, newest first. It has no durable record, no status checks, no conflict detection, "
             "no verification and cannot resume if it dies."),
    "undoable": "The full system: gateway, ledger, recovery engine, verifier and worker.",
}
UNDO_OPS = {"payments.refund", "inventory.release", "github.close_issue"}


class SimulatedCrash(BaseException):
    """The process dies. (A BaseException, so no ordinary error handling can swallow it.)"""


@dataclass
class Outcome:
    claims_success: bool       # the setup says the order completed or was recovered
    escalated: bool = False    # the setup stopped and asked a person


def order_steps(trial: Trial, ref: str) -> list[tuple[str, str, dict]]:
    return [
        ("reserve", "inventory.reserve", {"sku": "WIDGET-1", "qty": str(trial.qty), "order_ref": ref}),
        ("charge", "payments.charge", {"order_ref": ref, "amount": str(trial.amount_cents),
                                       "idempotency_key": f"key-{ref}"}),
        ("issue", "github.create_issue", {"title": f"Fulfil order {ref}", "body": "Please ship",
                                          "marker": f"order-{ref}"}),
        ("email", "email.send", {"order_ref": ref, "to": "ada@example.com", "subject": f"Your order {ref}"}),
    ]


def human_comment(ref: str) -> None:
    """A person adds a note to the ticket (the 'outside change')."""
    found = run_operation("github.find_issue_by_marker", {"marker": f"order-{ref}"})
    if found["exists"]:
        run_operation("github.add_comment", {"issue_number": str(found["issue_number"]),
                                             "body": "I am working on this one, please leave it open."})


# ---------- A: nothing ----------
def run_none(trial: Trial, ref: str, demo=None) -> Outcome:
    try:
        for _, op, params in order_steps(trial, ref):
            run_operation(op, params)
    except Exception:
        if trial.interference:
            human_comment(ref)
        return Outcome(claims_success=False)
    return Outcome(claims_success=True)


# ---------- B: a hand-written saga ----------
def run_saga(trial: Trial, ref: str, demo=None) -> Outcome:
    done: list[tuple[str, dict]] = []
    try:
        for name, op, params in order_steps(trial, ref):
            try:
                result = run_operation(op, params)
            except InjectedTimeout:
                result = run_operation(op, params)          # one retry, same parameters
            done.append((name, result))
    except Exception:
        if trial.interference:
            human_comment(ref)
        undo = {
            "reserve": lambda r: run_operation("inventory.release", {"order_ref": ref}),
            "charge": lambda r: run_operation("payments.refund", {"charge_id": r["charge_id"], "amount": r["amount"]}),
            "issue": lambda r: run_operation("github.close_issue", {"issue_number": str(r["issue_number"])}),
        }
        for index, (name, result) in enumerate(reversed(done)):
            if name in undo:
                try:
                    undo[name](result)
                except Exception:
                    pass
            if trial.crash_in_recovery and index == 0:
                return Outcome(claims_success=False)         # the process died; nothing will resume it
        return Outcome(claims_success=True)                   # believes it rolled everything back
    return Outcome(claims_success=True)


# ---------- C: Undoable ----------
class CrashingRunner:
    """Behaves normally, then 'dies' right after the first undo action has taken effect."""

    def __init__(self):
        self.fired = False

    def __call__(self, op: str, params: dict) -> dict:
        result = run_operation(op, params)
        if op in UNDO_OPS and not self.fired:
            self.fired = True
            raise SimulatedCrash()
        return result


def run_undoable(trial: Trial, ref: str, demo) -> Outcome:
    req = OrderRequest(order_ref=ref, sku="WIDGET-1", qty=trial.qty, amount_cents=trial.amount_cents,
                       customer_email="ada@example.com", create_issue=True, notify_customer=True,
                       approved_by="evaluation harness")
    out = demo.agent.start(req, auto_recover=False)
    if out.status == "completed":
        return Outcome(claims_success=True)
    if trial.interference:
        human_comment(ref)
    engine = demo.engine
    if trial.crash_in_recovery:
        engine = RecoveryEngine(demo.ledger, CrashingRunner(), settle_attempts=1, settle_delay=0,
                                resolve_attempts=3, resolve_delay=0, sleep=lambda s: None)
    try:
        report = engine.recover(out.run_id)
    except SimulatedCrash:
        report = demo.engine.recover(out.run_id)               # a replacement worker takes over
    return Outcome(claims_success=report.status == "recovered", escalated=report.status == "needs_human")


SETUPS = {"none": run_none, "saga": run_saga, "undoable": run_undoable}
SETUP_TITLES = {"none": "No recovery", "saga": "Hand-written saga", "undoable": "Undoable"}
