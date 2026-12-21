import copy
import json
from pathlib import Path

import pytest

from app.contracts.models import ContractState, load_contract
from app.sandbox.fixtures import FIXTURES, Fixture, Read, Step
from app.sandbox.runner import apply_results, run_sandbox
from app.world.db import connect, reset_world
from app.world.registry import run_operation

CONTRACTS = Path(__file__).parent.parent / "app" / "contracts"
FILES = sorted(list((CONTRACTS / "examples").glob("*.json")) + list((CONTRACTS / "reference").glob("*.json")))
FAST = dict(settle_attempts=1, settle_delay=0)


@pytest.fixture()
def world():
    try:
        reset_world()
    except Exception as exc:
        pytest.skip(f"PostgreSQL not available: {type(exc).__name__}")


def load(name: str) -> dict:
    path = next(p for p in FILES if p.name == name)
    return json.loads(path.read_text())


def failed(evidence) -> list[str]:
    return [e.case for e in evidence if not e.passed]


# ---------- the tester accepts every hand-written contract ----------
@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_reference_contracts_pass_the_sandbox(path, world, fake_github):
    contract = load_contract(path.read_text())
    evidence = run_sandbox(contract, **FAST)
    assert not failed(evidence), [(e.case, e.detail) for e in evidence if not e.passed]
    assert apply_results(contract, evidence).state == ContractState.VALIDATED


def test_every_operation_with_a_contract_has_a_fixture():
    for path in FILES:
        assert load_contract(path.read_text()).action.operation in FIXTURES


# ---------- the tester rejects bad contracts ----------
def test_undo_that_targets_the_wrong_thing_is_caught(world, fake_github):
    data = load("loyalty_award_points.json")
    data["undo"][0]["params"]["order_ref"] = "some-other-order"
    assert "invariants hold after undo" in failed(run_sandbox(load_contract(data), **FAST))


def test_vacuous_invariant_is_caught(world, fake_github):
    data = load("inventory_reserve.json")
    data["invariants"] = [data["status_check"]]  # already true before undo, proves nothing
    assert failed(run_sandbox(load_contract(data), **FAST)) == ["invariants fail before undo"]


def test_unmet_precondition_is_caught(world, fake_github):
    data = load("coupons_apply.json")
    data["preconditions"][0]["expect"]["value"] = True  # claims a coupon already exists
    assert failed(run_sandbox(load_contract(data), **FAST)) == ["preconditions hold"]


def test_failing_action_is_caught(world, fake_github):
    fixture = Fixture(inputs={"sku": "GIZMO-3", "qty": "99", "order_ref": "ord-${unique}"})
    evidence = run_sandbox(load_contract(load("inventory_reserve.json")), fixture, **FAST)
    assert failed(evidence) == ["action runs"]


def test_wrong_status_check_is_caught(world, fake_github):
    data = load("coupons_apply.json")
    data["status_check"]["expect"]["value"] = False
    assert "status check sees the effect" in failed(run_sandbox(load_contract(data), **FAST))


def test_undo_that_errors_is_caught(world, fake_github):
    data = load("orders_create.json")
    data["undo"][0]["params"]["order_ref"] = "does-not-exist"  # orders.cancel raises for unknown orders
    assert "undo runs" in failed(run_sandbox(load_contract(data), **FAST))


def test_collateral_damage_is_caught(world, fake_github):
    """An undo that also releases someone else's reservation must not pass."""
    data = load("inventory_reserve.json")
    data["undo"].append({"operation": "inventory.release", "params": {"order_ref": "bystander-fixed"}})
    fixture = Fixture(
        inputs={"sku": "WIDGET-1", "qty": "2", "order_ref": "ord-${unique}"},
        setup=(Step("by", "inventory.reserve", {"sku": "GADGET-2", "qty": "1", "order_ref": "bystander-fixed"}),),
        unchanged=(Read("inventory.get_reservation", {"order_ref": "bystander-fixed"}, ("status",)),),
    )
    assert failed(run_sandbox(load_contract(data), fixture, **FAST)) == ["no collateral changes"]


def test_missing_fixture_is_reported(world):
    data = load("inventory_reserve.json")
    data["action"] = {"operation": "inventory.release", "params": {"order_ref": "${input.order_ref}"}}
    data["inputs"] = ["order_ref"]
    data["action_class"] = "irreversible"
    for key in ("undo", "invariants", "status_check", "preconditions"):
        data.pop(key, None)
    evidence = run_sandbox(load_contract(data), **FAST)
    assert failed(evidence) == ["fixture available"]


def test_failed_run_stays_a_draft_with_the_evidence(world, fake_github):
    data = load("coupons_apply.json")
    data["undo"][0]["params"]["order_ref"] = "wrong"
    contract = load_contract(data)
    result = apply_results(contract, run_sandbox(contract, **FAST))
    assert result.state == ContractState.DRAFT
    assert any(not e.passed for e in result.evidence)


def test_sandbox_leaves_real_data_balanced(world, fake_github):
    """After a full sandbox run, stock is back where it started."""
    run_sandbox(load_contract(load("inventory_reserve.json")), **FAST)
    assert run_operation("inventory.get_stock", {"sku": "WIDGET-1"})["available"] == 50
