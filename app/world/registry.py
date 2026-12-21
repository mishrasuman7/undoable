"""Connects each operation name in a contract to the code that performs it."""
from typing import Callable

from app.contracts.operations import OPERATIONS
from app.world import coupons, customers, email_outbox, github_world, inventory, loyalty, orders, payments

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
    "github.reopen_issue": github_world.reopen_issue,
    "github.add_label": github_world.add_label,
    "github.remove_label": github_world.remove_label,
    "github.has_label": github_world.has_label,
    "github.add_comment": github_world.add_comment,
    "github.delete_comment": github_world.delete_comment,
    "github.get_comment": github_world.get_comment,
    "orders.create": orders.create,
    "orders.cancel": orders.cancel,
    "orders.get": orders.get,
    "customers.update_email": customers.update_email,
    "customers.get": customers.get,
    "coupons.apply": coupons.apply,
    "coupons.remove": coupons.remove,
    "coupons.get": coupons.get,
    "loyalty.award_points": loyalty.award_points,
    "loyalty.revoke_points": loyalty.revoke_points,
    "loyalty.get_award": loyalty.get_award,
    "loyalty.get_points": loyalty.get_points,
}


def run_operation(name: str, params: dict) -> dict:
    spec = OPERATIONS.get(name)
    if spec is None or name not in IMPLEMENTATIONS:
        raise KeyError(f"operation '{name}' is not available")
    if set(params) != set(spec.params):
        raise ValueError(f"'{name}' expects parameters {sorted(spec.params)}, got {sorted(params)}")
    return IMPLEMENTATIONS[name](**params)
