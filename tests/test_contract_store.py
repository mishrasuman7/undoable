import pytest

from app.contracts.models import ContractState
from app.contracts.store import ContractStore, ContractStoreError, reset_registry
from tests.helpers import validated


@pytest.fixture()
def store():
    try:
        reset_registry()
    except Exception as exc:
        pytest.skip(f"PostgreSQL not available: {type(exc).__name__}")
    return ContractStore()


def test_round_trip(store):
    c = validated("inventory_reserve.json")
    store.save(c)
    got = store.get("inventory.reserve")
    assert got == c and got.state == ContractState.VALIDATED


def test_missing_contract_is_none(store):
    assert store.get("nope") is None


def test_approve_needs_a_validated_contract(store):
    data = validated("inventory_reserve.json").model_dump()
    data.update(state=ContractState.DRAFT, evidence=[])
    from app.contracts.models import load_contract
    store.save(load_contract(data))
    with pytest.raises(ContractStoreError):
        store.approve("inventory.reserve", "me")


def test_approve_records_who(store):
    store.save(validated("inventory_reserve.json"))
    approved = store.approve("inventory.reserve", "  Suman  ")
    assert approved.state == ContractState.APPROVED and approved.approved_by == "Suman"
    assert store.get("inventory.reserve").approved_by == "Suman"


def test_approval_needs_a_name(store):
    store.save(validated("inventory_reserve.json"))
    with pytest.raises(ContractStoreError):
        store.approve("inventory.reserve", "   ")


def test_cannot_save_an_approved_contract_directly(store):
    store.save(validated("inventory_reserve.json"))
    approved = store.approve("inventory.reserve", "me")
    with pytest.raises(ContractStoreError):
        store.save(approved)


def test_saving_a_new_version_withdraws_the_approval(store):
    store.save(validated("inventory_reserve.json"))
    store.approve("inventory.reserve", "me")
    store.save(validated("inventory_reserve.json"))  # re-imported after an edit
    assert store.get("inventory.reserve").state == ContractState.VALIDATED


def test_reject(store):
    store.save(validated("inventory_reserve.json"))
    assert store.reject("inventory.reserve").state == ContractState.REJECTED
    with pytest.raises(ContractStoreError):
        store.approve("inventory.reserve", "me")


def test_unknown_operation_errors(store):
    with pytest.raises(ContractStoreError):
        store.approve("nope", "me")
    with pytest.raises(ContractStoreError):
        store.reject("nope")


def test_list_is_sorted(store):
    store.save(validated("payments_charge.json"))
    store.save(validated("coupons_apply.json"))
    assert [c.id for c in store.list()] == ["coupons.apply", "payments.charge"]
