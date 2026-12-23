import pytest

from app.contracts.store import ContractStore, reset_registry
from app.ledger.db import reset_ledger
from app.ledger.store import Ledger
from app.scenarios import SCENARIOS, Demo, MissingContracts, require_contracts, run_scenario
from app.world import faults
from app.world.db import reset_world
from tests.helpers import validated

CONTRACTS = ("inventory_reserve.json", "payments_charge.json", "github_create_issue.json", "email_send.json")


@pytest.fixture()
def demo(fake_github):
    try:
        reset_world(); reset_ledger(); reset_registry()
    except Exception as exc:
        pytest.skip(f"PostgreSQL not available: {type(exc).__name__}")
    store = ContractStore()
    for name in CONTRACTS:
        c = validated(name)
        store.save(c)
        store.approve(c.id, "tester")
    yield Demo(store, Ledger(), fast=True)
    faults.disable_persistent()


def explain(result):
    return [(c["name"], c["detail"]) for c in result.checks if not c["passed"]]


@pytest.mark.parametrize("name", ["happy", "failure", "lost_response", "conflict"])
def test_scenario_passes_with_github(demo, name):
    result = run_scenario(name, demo)
    assert result.passed, explain(result)
    assert result.run_id and result.order


def test_the_worker_crash_scenario_with_real_processes(demo):
    result = run_scenario("worker_crash", demo, include_github=False)
    assert result.passed, explain(result)
    assert result.recovery["fully_recovered"] and result.recovery["headline"].startswith("RECOVERED")


@pytest.mark.parametrize("name", ["happy", "failure", "lost_response"])
def test_scenarios_also_work_without_github(demo, name):
    assert run_scenario(name, demo, include_github=False).passed


def test_the_conflict_scenario_needs_github(demo):
    with pytest.raises(MissingContracts):
        run_scenario("conflict", demo, include_github=False)


def test_scenarios_can_be_run_again_and_again(demo):
    for _ in range(3):
        assert run_scenario("failure", demo).passed


def test_a_scenario_leaves_no_fault_armed_behind(demo):
    run_scenario("failure", demo)
    assert faults._armed == {} and faults.list_persistent() == []


def test_unknown_scenario_is_a_clear_error(demo):
    with pytest.raises(KeyError):
        run_scenario("nope", demo)


def test_missing_contracts_are_reported_with_the_fix(demo):
    demo.store.save(validated("email_send.json"))   # approval withdrawn
    with pytest.raises(MissingContracts) as exc:
        require_contracts(demo.store)
    assert "email.send" in str(exc.value) and "bootstrap_demo" in str(exc.value)


def test_the_text_version_is_readable(demo):
    text = run_scenario("failure", demo).text()
    assert "== failure" in text and "RECOVERED" in text and "PASS" in text


def test_all_five_scenarios_exist():
    assert list(SCENARIOS) == ["happy", "failure", "lost_response", "conflict", "worker_crash"]
