"""Test data for the sandbox tester: how to prepare the world for each operation.

Fixtures contain NO recovery logic. They only say how to set up prerequisites,
which sample inputs to use, and which reads must be identical before the action
and after the undo (to catch an undo that changes the wrong thing).

Strings may contain ${unique} (a fresh id per test run) and
${setup.<name>.<field>} (a value returned by a setup step).
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Step:
    bind: str
    operation: str
    params: dict


@dataclass(frozen=True)
class Read:
    operation: str
    params: dict
    fields: tuple[str, ...]


@dataclass(frozen=True)
class Fixture:
    inputs: dict
    setup: tuple[Step, ...] = ()
    unchanged: tuple[Read, ...] = ()
    cleanup: tuple[Step, ...] = ()


_ISSUE = Step("issue", "github.create_issue",
              {"title": "Undoable sandbox test", "body": "Safe to delete.", "marker": "m-${unique}"})
_ISSUE_NO = "${setup.issue.issue_number}"
_CLOSE_ISSUE = Step("", "github.close_issue", {"issue_number": _ISSUE_NO})
_ISSUE_STATE = Read("github.get_issue", {"issue_number": _ISSUE_NO}, ("exists", "state"))

FIXTURES: dict[str, Fixture] = {
    "inventory.reserve": Fixture(
        inputs={"sku": "WIDGET-1", "qty": "2", "order_ref": "ord-${unique}"},
        setup=(Step("by", "inventory.reserve", {"sku": "GADGET-2", "qty": "1", "order_ref": "by-${unique}"}),),
        unchanged=(
            Read("inventory.get_reservation", {"order_ref": "by-${unique}"}, ("exists", "qty", "status")),
            Read("inventory.get_stock", {"sku": "GADGET-2"}, ("available",)),
            Read("inventory.get_stock", {"sku": "WIDGET-1"}, ("available",)),
        ),
    ),
    "payments.charge": Fixture(
        inputs={"order_ref": "ord-${unique}", "amount": "1000", "idempotency_key": "key-${unique}"},
        setup=(Step("by", "payments.charge",
                    {"order_ref": "by-${unique}", "amount": "700", "idempotency_key": "bykey-${unique}"}),),
        unchanged=(Read("payments.get_charge", {"order_ref": "by-${unique}"}, ("exists", "amount", "status")),),
    ),
    "payments.refund": Fixture(
        inputs={"charge_id": "${setup.charge.charge_id}", "amount": "1000", "order_ref": "ord-${unique}"},
        setup=(Step("charge", "payments.charge",
                    {"order_ref": "ord-${unique}", "amount": "5000", "idempotency_key": "key-${unique}"}),),
    ),
    "email.send": Fixture(
        inputs={"order_ref": "ord-${unique}", "to": "test@example.com", "subject": "Sandbox test"},
    ),
    "github.create_issue": Fixture(
        inputs={"title": "Undoable sandbox test", "body": "Safe to delete.", "marker": "m-${unique}"},
    ),
    "github.close_issue": Fixture(
        inputs={"issue_number": _ISSUE_NO}, setup=(_ISSUE,), cleanup=(_CLOSE_ISSUE,),
    ),
    "github.add_label": Fixture(
        inputs={"issue_number": _ISSUE_NO, "label": "sandbox-test"}, setup=(_ISSUE,),
        cleanup=(_CLOSE_ISSUE,), unchanged=(_ISSUE_STATE,),
    ),
    "github.add_comment": Fixture(
        inputs={"issue_number": _ISSUE_NO, "body": "sandbox comment"}, setup=(_ISSUE,),
        cleanup=(_CLOSE_ISSUE,), unchanged=(_ISSUE_STATE,),
    ),
    "orders.create": Fixture(
        inputs={"order_ref": "ord-${unique}", "sku": "WIDGET-1", "qty": "1"},
        setup=(Step("by", "orders.create", {"order_ref": "by-${unique}", "sku": "GADGET-2", "qty": "1"}),),
        unchanged=(Read("orders.get", {"order_ref": "by-${unique}"}, ("exists", "status")),),
    ),
    "customers.update_email": Fixture(
        inputs={"customer_id": "cust-1", "new_email": "new-${unique}@example.com"},
        unchanged=(
            Read("customers.get", {"customer_id": "cust-1"}, ("email",)),
            Read("customers.get", {"customer_id": "cust-2"}, ("email",)),
        ),
    ),
    "coupons.apply": Fixture(
        inputs={"order_ref": "ord-${unique}", "code": "WELCOME10"},
        setup=(Step("by", "coupons.apply", {"order_ref": "by-${unique}", "code": "SAVE5"}),),
        unchanged=(Read("coupons.get", {"order_ref": "by-${unique}"}, ("exists", "code")),),
    ),
    "loyalty.award_points": Fixture(
        inputs={"customer_id": "cust-1", "points": "25", "order_ref": "ord-${unique}"},
        unchanged=(
            Read("loyalty.get_points", {"customer_id": "cust-1"}, ("points",)),
            Read("loyalty.get_points", {"customer_id": "cust-2"}, ("points",)),
        ),
    ),
}
