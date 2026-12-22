"""Where contracts live, with their state. Kept in its own schema so that resetting the
ledger never erases approvals.

A contract only becomes 'approved' through approve(), which requires it to be 'validated'
(sandbox-tested) first. save() refuses an approved contract, and saving a new version of
an operation's contract replaces the old one, so an edited contract must be re-validated
and re-approved before the gateway will use it.
"""
import json

from psycopg.types.json import Jsonb

from app.contracts.models import Contract, ContractState, load_contract, transition
from app.world.db import connect

REGISTRY_SCHEMA = """
CREATE SCHEMA IF NOT EXISTS registry;
CREATE TABLE IF NOT EXISTS registry.contracts (
    contract_id text PRIMARY KEY,
    state text NOT NULL,
    body jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
"""


class ContractStoreError(Exception):
    pass


def init_registry() -> None:
    with connect() as conn:
        conn.execute(REGISTRY_SCHEMA)


def reset_registry() -> None:
    """Delete every stored contract. For tests only."""
    with connect() as conn:
        conn.execute("DROP SCHEMA IF EXISTS registry CASCADE")
    init_registry()


class ContractStore:
    def __init__(self):
        init_registry()

    def _write(self, contract: Contract) -> None:
        body = Jsonb(json.loads(contract.model_dump_json()))
        with connect() as conn:
            conn.execute(
                "INSERT INTO registry.contracts (contract_id, state, body) VALUES (%s,%s,%s) "
                "ON CONFLICT (contract_id) DO UPDATE SET state=EXCLUDED.state, body=EXCLUDED.body, updated_at=now()",
                (contract.id, contract.state.value, body),
            )

    def save(self, contract: Contract) -> None:
        if contract.state == ContractState.APPROVED:
            raise ContractStoreError("a contract cannot be saved as approved; use approve()")
        self._write(contract)

    def get(self, operation: str) -> Contract | None:
        with connect() as conn:
            row = conn.execute("SELECT body FROM registry.contracts WHERE contract_id=%s", (operation,)).fetchone()
        return None if row is None else load_contract(row["body"])

    def list(self) -> list[Contract]:
        with connect() as conn:
            rows = conn.execute("SELECT body FROM registry.contracts ORDER BY contract_id").fetchall()
        return [load_contract(r["body"]) for r in rows]

    def approve(self, operation: str, approved_by: str) -> Contract:
        contract = self.get(operation)
        if contract is None:
            raise ContractStoreError(f"no contract for '{operation}'")
        if not approved_by.strip():
            raise ContractStoreError("approved_by must name a person")
        try:
            approved = transition(contract, ContractState.APPROVED, approved_by=approved_by.strip())
        except ValueError as exc:
            raise ContractStoreError(f"cannot approve '{operation}': {exc}") from exc
        self._write(approved)
        return approved

    def reject(self, operation: str) -> Contract:
        contract = self.get(operation)
        if contract is None:
            raise ContractStoreError(f"no contract for '{operation}'")
        try:
            rejected = transition(contract, ContractState.REJECTED)
        except ValueError as exc:
            raise ContractStoreError(f"cannot reject '{operation}': {exc}") from exc
        self._write(rejected)
        return rejected
