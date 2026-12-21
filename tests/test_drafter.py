import json
from pathlib import Path

import pytest

from app.contracts.models import ContractState, load_contract
from app.contracts.operations import OPERATIONS
from app.drafter.drafter import compare_with_reference, draft_contract, parse_contract_json
from app.drafter.prompt import build_system_prompt, build_user_prompt
from app.sandbox.runner import run_sandbox
from app.world.db import reset_world

REFERENCE = Path(__file__).parent.parent / "app" / "contracts" / "reference"


class ScriptedLLM:
    """Stands in for the model: returns prepared answers and remembers the prompts."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts: list[tuple[str, str]] = []

    def complete_json(self, system, user):
        self.prompts.append((system, user))
        return self.answers.pop(0)


def ref(name: str) -> dict:
    return json.loads((REFERENCE / name).read_text())


@pytest.fixture()
def world():
    try:
        reset_world()
    except Exception as exc:
        pytest.skip(f"PostgreSQL not available: {type(exc).__name__}")


def fast(contract):
    return run_sandbox(contract, settle_attempts=1, settle_delay=0)


# ---------- prompt ----------
def test_prompt_lists_every_operation_and_hides_the_target_example():
    system = build_system_prompt("payments.charge")
    for name in OPERATIONS:
        assert name in system
    assert "EXAMPLE" in system
    # the worked example for the target operation itself is left out
    assert '"id": "payments.charge"' not in system
    assert '"id": "email.send"' in system


def test_user_prompt_names_available_inputs():
    prompt = build_user_prompt("payments.refund")
    assert "payments.refund" in prompt and "order_ref" in prompt and "charge_id" in prompt


def test_reference_contracts_are_never_shown_to_the_model():
    system = build_system_prompt("inventory.reserve")
    for path in REFERENCE.glob("*.json"):
        assert json.loads(path.read_text())["description"] not in system


# ---------- parsing ----------
def test_parse_handles_code_fences_and_strips_system_fields():
    data = parse_contract_json("```json\n" + json.dumps({**ref("coupons_apply.json"), "state": "approved",
                                                         "approved_by": "me"}) + "\n```", "coupons.apply")
    assert "state" not in data and "approved_by" not in data


def test_parse_rejects_non_objects():
    with pytest.raises(ValueError):
        parse_contract_json('"hello"', "coupons.apply")


# ---------- the repair loop ----------
def test_first_try_success(world):
    llm = ScriptedLLM(json.dumps(ref("inventory_reserve.json")))
    result = draft_contract("inventory.reserve", llm, sandbox=fast)
    assert result.validated and result.first_try and len(result.attempts) == 1
    assert result.contract.state == ContractState.VALIDATED and result.contract.evidence


def test_schema_error_is_fed_back_and_fixed(world):
    bad = ref("inventory_reserve.json")
    bad["undo"][0]["operation"] = "inventory.destroy_everything"
    llm = ScriptedLLM(json.dumps(bad), json.dumps(ref("inventory_reserve.json")))
    result = draft_contract("inventory.reserve", llm, sandbox=fast)
    assert result.validated and not result.first_try
    assert [a.outcome for a in result.attempts] == ["schema_error", "validated"]
    assert "inventory.destroy_everything" in llm.prompts[1][1]


def test_sandbox_failure_is_fed_back_and_fixed(world):
    bad = ref("loyalty_award_points.json")
    bad["undo"][0]["params"]["order_ref"] = "wrong-order"
    llm = ScriptedLLM(json.dumps(bad), json.dumps(ref("loyalty_award_points.json")))
    result = draft_contract("loyalty.award_points", llm, sandbox=fast)
    assert result.validated
    assert [a.outcome for a in result.attempts] == ["sandbox_failed", "validated"]
    assert "invariants hold after undo" in llm.prompts[1][1]


def test_invalid_json_is_fed_back(world):
    llm = ScriptedLLM("this is not json", json.dumps(ref("coupons_apply.json")))
    result = draft_contract("coupons.apply", llm, sandbox=fast)
    assert result.validated and result.attempts[0].outcome == "bad_json"


def test_wrong_operation_is_rejected(world):
    llm = ScriptedLLM(json.dumps(ref("coupons_apply.json")), json.dumps(ref("orders_create.json")))
    result = draft_contract("orders.create", llm, max_attempts=2, sandbox=fast)
    assert result.attempts[0].outcome == "bad_json" and result.validated


def test_gives_up_after_the_attempt_limit(world):
    bad = ref("loyalty_award_points.json")
    bad["undo"][0]["params"]["order_ref"] = "wrong-order"
    llm = ScriptedLLM(*[json.dumps(bad)] * 3)
    result = draft_contract("loyalty.award_points", llm, max_attempts=3, sandbox=fast)
    assert not result.validated and len(result.attempts) == 3
    assert result.contract is not None and result.contract.state == ContractState.DRAFT
    assert any(not e.passed for e in result.contract.evidence)


def test_nothing_usable_gives_no_contract(world):
    llm = ScriptedLLM("nope", "still nope")
    result = draft_contract("coupons.apply", llm, max_attempts=2, sandbox=fast)
    assert result.contract is None and not result.validated


# ---------- comparison with the reference ----------
def test_comparison_labels():
    rev = load_contract(json.dumps(ref("coupons_apply.json")))
    comp = load_contract(json.dumps(ref("orders_create.json")))
    irr = load_contract(json.dumps(ref("payments_refund.json")))
    assert compare_with_reference(rev, comp) == "match"       # reversible vs compensable: both recoverable
    assert compare_with_reference(rev, irr) == "overclaims"
    assert compare_with_reference(irr, rev) == "more_cautious"
    assert compare_with_reference(irr, irr) == "match"
