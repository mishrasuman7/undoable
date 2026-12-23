"""The risk-aware planner.

It turns an order into steps, respects what depends on what (you do not ship before you are paid),
and among the steps that are ready it always picks the one that is easiest to take back first,
so anything that cannot be undone ends up last. It also asks the contract store what each step is.
"""
from dataclasses import dataclass, field

from app.agent.request import OrderRequest
from app.contracts.models import ActionClass, ContractState
from app.contracts.store import ContractStore

RANK = {ActionClass.REVERSIBLE.value: 0, ActionClass.COMPENSABLE.value: 1, ActionClass.IRREVERSIBLE.value: 2}


@dataclass
class PlannedStep:
    operation: str
    inputs: dict
    action_class: str | None
    depends_on: list[str] = field(default_factory=list)

    @property
    def irreversible(self) -> bool:
        return self.action_class == ActionClass.IRREVERSIBLE.value

    def as_dict(self) -> dict:
        return {"operation": self.operation, "inputs": self.inputs, "action_class": self.action_class,
                "depends_on": self.depends_on}


def wanted_steps(req: OrderRequest) -> list[PlannedStep]:
    """Everything the order needs, in whatever order they came to mind."""
    steps = [
        PlannedStep("inventory.reserve", {"sku": req.sku, "qty": str(req.qty), "order_ref": req.order_ref}, None),
        PlannedStep("payments.charge", {"order_ref": req.order_ref, "amount": str(req.amount_cents)}, None,
                    ["inventory.reserve"]),
    ]
    if req.create_issue:
        steps.append(PlannedStep(
            "github.create_issue",
            {"title": f"Fulfil order {req.order_ref}",
             "body": f"{req.qty} x {req.sku} for {req.customer_email}. {req.notes}".strip(),
             "marker": f"order-{req.order_ref}"}, None, ["payments.charge"]))
    if req.notify_customer:
        steps.append(PlannedStep(
            "email.send", {"order_ref": req.order_ref, "to": req.customer_email,
                           "subject": f"Your order {req.order_ref}"}, None,
            ["payments.charge"] + (["github.create_issue"] if req.create_issue else [])))
    return steps


def plan_order(req: OrderRequest, store: ContractStore, requested: list[PlannedStep] | None = None) -> list[PlannedStep]:
    steps = requested if requested is not None else wanted_steps(req)
    for step in steps:
        contract = store.get(step.operation)
        step.action_class = contract.action_class.value if contract and contract.state == ContractState.APPROVED else None

    ordered, remaining = [], list(steps)
    while remaining:
        done = {s.operation for s in ordered}
        ready = [s for s in remaining if all(d in done or d not in {r.operation for r in steps} for d in s.depends_on)]
        if not ready:
            raise ValueError("the steps depend on each other in a circle")
        pick = min(ready, key=lambda s: RANK.get(s.action_class, 3))  # unknown risk counts as the riskiest
        ordered.append(pick)
        remaining.remove(pick)
    return ordered
