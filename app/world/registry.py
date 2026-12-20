"""Connects each operation name in a contract to the code that performs it."""
from typing import Callable

from app.contracts.operations import OPERATIONS
from app.world import email_outbox, github_world, inventory, payments

IMPLEMENTATIONS: dict[str, Callable] = {
    "inventory.reserve": inventory.reserve,
    "inventory.release": inventory.release,
    "inventory.get_reservation": inventory.get_reservation,
    "inventory.get_stock": inventory.get_stock,
    "payments.charge": payments.charge,
    "payments.refund": payments.refund,
    "payments.get_charge": payments.get_charge,
    "github.create_issue": github_world.create_issue,
    "github.close_issue": github_world.close_issue,
    "github.get_issue": github_world.get_issue,
    "github.find_issue_by_marker": github_world.find_issue_by_marker,
    "email.send": email_outbox.send,
    "email.get_status": email_outbox.get_status,
}


def run_operation(name: str, params: dict) -> dict:
    spec = OPERATIONS.get(name)
    if spec is None or name not in IMPLEMENTATIONS:
        raise KeyError(f"operation '{name}' is not available")
    if set(params) != set(spec.params):
        raise ValueError(f"'{name}' expects parameters {sorted(spec.params)}, got {sorted(params)}")
    return IMPLEMENTATIONS[name](**params)
