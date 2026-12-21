import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.contracts.models import ContractState, load_contract, transition

EXAMPLES = Path(__file__).parent.parent / "app" / "contracts" / "examples"


def raw(name: str) -> dict:
    return json.loads((EXAMPLES / name).read_text())


def passing_evidence():
    return [{"case": "success path", "passed": True}, {"case": "timeout", "passed": True}]


@pytest.mark.parametrize("name", ["payments_charge.json", "github_create_issue.json", "email_send.json"])
def test_example_contracts_load(name):
    assert load_contract((EXAMPLES / name).read_text()).state == ContractState.DRAFT


def mutate(name, fn):
    data = copy.deepcopy(raw(name))
    fn(data)
    with pytest.raises(ValidationError):
        load_contract(data)


def test_unknown_operation_rejected():
    mutate("payments_charge.json", lambda d: d["action"].update(operation="payments.steal"))


def test_missing_param_rejected():
    mutate("payments_charge.json", lambda d: d["action"]["params"].pop("amount"))


def test_unexpected_param_rejected():
    mutate("payments_charge.json", lambda d: d["action"]["params"].update(extra="x"))


def test_undeclared_input_rejected():
    mutate("payments_charge.json", lambda d: d["inputs"].remove("amount"))


def test_bad_result_reference_rejected():
    mutate("payments_charge.json", lambda d: d["undo"][0]["params"].update(charge_id="${result.nope}"))


def test_result_reference_not_allowed_in_preconditions():
    mutate("payments_charge.json",
           lambda d: d["preconditions"][0]["read"]["params"].update(order_ref="${result.charge_id}"))


def test_malformed_reference_rejected():
    mutate("payments_charge.json", lambda d: d["action"]["params"].update(amount="${input.amount"))


def test_undo_cannot_use_read_operation():
    mutate("payments_charge.json", lambda d: d["undo"].__setitem__(
        0, {"operation": "payments.get_charge", "params": {"order_ref": "${input.order_ref}"}}))


def test_undo_cannot_use_non_undo_write():
    mutate("payments_charge.json", lambda d: d["undo"].__setitem__(
        0, {"operation": "payments.charge",
            "params": {"order_ref": "${input.order_ref}", "amount": "${input.amount}",
                       "idempotency_key": "${input.idempotency_key}"}}))


def test_action_must_be_write():
    mutate("payments_charge.json", lambda d: d["action"].update(
        operation="payments.get_charge", params={"order_ref": "${input.order_ref}"}))


def test_irreversible_cannot_have_undo():
    mutate("email_send.json", lambda d: d.update(undo=[{"operation": "payments.refund",
           "params": {"charge_id": "x", "amount": "1"}}]))


def test_recoverable_needs_undo():
    mutate("payments_charge.json", lambda d: d.update(undo=[]))


def test_recoverable_needs_invariant():
    mutate("payments_charge.json", lambda d: d.update(invariants=[]))


def test_recoverable_needs_status_check():
    mutate("payments_charge.json", lambda d: d.pop("status_check"))


def test_expectation_path_must_exist():
    mutate("payments_charge.json", lambda d: d["invariants"][0]["expect"].update(path="nonsense"))


def test_unknown_field_rejected():
    mutate("payments_charge.json", lambda d: d.update(surprise=1))


def test_validated_needs_evidence():
    mutate("payments_charge.json", lambda d: d.update(state="validated"))


def test_validated_with_failed_evidence_rejected():
    mutate("payments_charge.json", lambda d: d.update(
        state="validated", evidence=[{"case": "timeout", "passed": False}]))


def test_approved_needs_approver():
    mutate("payments_charge.json", lambda d: d.update(state="approved", evidence=passing_evidence()))


def test_full_lifecycle():
    c = load_contract(raw("payments_charge.json"))
    data = c.model_dump()
    data["evidence"] = passing_evidence()
    c = load_contract(data)
    c = transition(c, ContractState.VALIDATED)
    c = transition(c, ContractState.APPROVED, approved_by="suman")
    assert c.state == ContractState.APPROVED and c.approved_by == "suman"


def test_cannot_skip_to_approved():
    c = load_contract(raw("payments_charge.json"))
    with pytest.raises(ValueError):
        transition(c, ContractState.APPROVED, approved_by="suman")


def test_validated_without_evidence_cannot_transition():
    c = load_contract(raw("payments_charge.json"))
    with pytest.raises(ValidationError):
        transition(c, ContractState.VALIDATED)


def test_bad_reference_in_expectation_value_rejected():
    mutate("payments_charge.json", lambda d: d["invariants"][0]["expect"].update(value="${input.missing}"))


def test_result_reference_in_expectation_not_allowed_in_status_check():
    mutate("payments_charge.json", lambda d: d["status_check"]["expect"].update(op="eq", value="${result.charge_id}"))


def test_unknown_result_field_in_expectation_rejected():
    mutate("payments_charge.json", lambda d: d["invariants"][0]["expect"].update(value="${result.nope}"))
