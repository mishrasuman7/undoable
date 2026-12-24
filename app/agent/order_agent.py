"""The demo order-fulfilment agent.

It plans an order, refuses to start if any step would be blocked (preflight), executes each step through
the gateway, saves a checkpoint after every step, and pauses (without being 'recovered') when a person's
approval is needed. When a step fails it stops and marks the run failed: undoing the earlier steps is
the recovery engine's job, not the agent's.
"""
from dataclasses import dataclass, field

from app.agent.planner import PlannedStep, plan_order
from app.agent.request import OrderRequest
from app.contracts.store import ContractStore
from app.gateway.gateway import Gateway
from app.ledger.store import Ledger, LedgerError


@dataclass
class OrderOutcome:
    run_id: str
    status: str            # completed | failed | awaiting_approval | refused
    steps: list[dict] = field(default_factory=list)
    message: str = ""


class OrderAgent:
    def __init__(self, gateway: Gateway, ledger: Ledger, store: ContractStore):
        self.gateway, self.ledger, self.store = gateway, ledger, store

    def start(self, req: OrderRequest, *, auto_recover: bool = True) -> OrderOutcome:
        """auto_recover=False leaves a failed run as 'failed_manual' so the background worker ignores it."""
        plan = plan_order(req, self.store)
        run_id = self.ledger.start_run(f"order {req.order_ref}")

        problems = []
        for step in plan:  # preflight: nothing runs if any step would be blocked
            decision = self.gateway.evaluate(run_id, step.operation, step.inputs)
            if decision.verdict == "block":
                problems.append(f"{step.operation}: {decision.reason}")
        if problems:
            self.ledger.record_event(run_id, "preflight_failed", {"problems": problems})
            self.ledger.set_run_status(run_id, "refused")
            return OrderOutcome(run_id, "refused", [], "nothing was done because: " + "; ".join(problems))

        self.ledger.checkpoint(run_id, {"request": req.model_dump(), "plan": [s.as_dict() for s in plan],
                                        "next": 0, "steps": []})
        return self._run(run_id, req, plan, 0, [], auto_recover)

    def resume(self, run_id: str, approved_by: str) -> OrderOutcome:
        """Continue an order that paused for approval."""
        if not approved_by or not approved_by.strip():
            raise LedgerError("an approval must name the person who gave it")
        if self.ledger.get_run(run_id).status != "awaiting_approval":
            raise LedgerError(f"run '{run_id}' is not waiting for approval")
        saved = self.ledger.load_checkpoint(run_id)
        req = OrderRequest.model_validate({**saved["request"], "approved_by": approved_by.strip()})
        plan = [PlannedStep(**s) for s in saved["plan"]]
        self.ledger.set_run_status(run_id, "running")
        return self._run(run_id, req, plan, saved["next"], saved["steps"], True)

    def _run(self, run_id: str, req: OrderRequest, plan: list[PlannedStep], start: int, done: list[dict],
             auto_recover: bool = True) -> OrderOutcome:
        steps = list(done)
        for i in range(start, len(plan)):
            step = plan[i]
            result = self.gateway.execute(run_id, step.operation, step.inputs,
                                          approved_by=req.approved_by if step.irreversible else None)
            steps.append({"operation": step.operation, "status": result.status, "reason": result.reason})
            if result.status == "done":
                self.ledger.checkpoint(run_id, {"request": req.model_dump(), "plan": [s.as_dict() for s in plan],
                                                "next": i + 1, "steps": steps})
                continue
            if result.status == "needs_approval":
                self.ledger.checkpoint(run_id, {"request": {**req.model_dump(), "approved_by": None},
                                                "plan": [s.as_dict() for s in plan], "next": i, "steps": steps[:-1]})
                self.ledger.set_run_status(run_id, "awaiting_approval")
                return OrderOutcome(run_id, "awaiting_approval", steps, f"waiting for a person to approve: {result.reason}")
            self.ledger.set_run_status(run_id, "failed" if auto_recover else "failed_manual")
            steps += [{"operation": s.operation, "status": "not run", "reason": ""} for s in plan[i + 1:]]
            return OrderOutcome(run_id, "failed", steps, f"{step.operation} {result.status}: {result.reason}")
        self.ledger.set_run_status(run_id, "completed")
        return OrderOutcome(run_id, "completed", steps, "the order was fulfilled")
