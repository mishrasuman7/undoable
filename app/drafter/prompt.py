import json
from pathlib import Path

from app.contracts.models import load_contract
from app.contracts.operations import OPERATIONS, OperationSpec
from app.sandbox.fixtures import FIXTURES

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "contracts" / "examples"

SYSTEM_RULES = """You write RECOVERY CONTRACTS for an AI-agent safety system. A contract describes ONE forward action
and exactly how to recover from it, using only the operations in the catalog below. Contracts are data, never code.
Your contract will be TESTED automatically against a real sandbox, so it must be correct, not just plausible.

Answer with ONE JSON object and nothing else (no markdown, no commentary).

FIELDS
- "id": the operation name you are writing the contract for.
- "description": one sentence, including why the action is reversible, compensable or irreversible.
- "action": {"operation": <the operation>, "params": {<every parameter of the operation>: <value>}}
- "inputs": list of input names your contract uses (only from the AVAILABLE INPUTS you are given).
- "action_class": "reversible" (an exact undo exists), "compensable" (the effect can be offset but not erased), or "irreversible" (no catalog operation can take it back).
- "preconditions": optional list of checks that must hold before the action.
- "status_check": a check that tells whether the action happened, using ONLY inputs (never ${result...}).
- "undo": list of operation calls that recover from the action. Only operations marked undo-capable may be used. Empty for irreversible.
- "invariants": list of checks that must hold AFTER recovery.

A CHECK is {"read": {"operation": <a read operation>, "params": {...}}, "expect": {"path": <a field that read operation returns>, "op": "eq"|"ne"|"gte"|"lte"|"exists"|"not_exists", "value": <literal or reference>}}.
"value" is omitted for exists / not_exists.

REFERENCES. A parameter or expected value is either a literal or a reference:
- "${input.NAME}" refers to a declared input.
- "${result.FIELD}" refers to a field the ACTION returned (see its "returns" in the catalog). Allowed in "undo" and "invariants" only.

HARD RULES
1. Every operation call must pass exactly the parameters listed for that operation, no more and no fewer.
2. The action must be a write operation. Preconditions, status_check and invariants must use read operations. Undo steps must use undo-capable write operations.
3. Recoverable contracts (reversible or compensable) need a status_check, at least one undo step and at least one invariant. Irreversible contracts have no undo and no invariants.
4. Invariants are tested twice: they must be FALSE right after the action and TRUE after the undo. An invariant that is already true before the undo proves nothing and will fail the test.
5. If the undo needs a value the action overwrote or created, use ${result.FIELD}; only fields the action returns exist.
6. If no catalog operation can reverse the action, say "irreversible". Never invent an operation or claim a recovery you cannot perform.
7. Do not include "state", "evidence", "version" or "approved_by".
"""


def _op_line(spec: OperationSpec) -> str:
    flags = spec.kind + (", undo-capable" if spec.undo_capable else "")
    returns = f" -> returns {list(spec.returns)}" if spec.returns else ""
    return f"- {spec.name} [{flags}] params {list(spec.params)}{returns}: {spec.description}"


def operation_catalog() -> str:
    return "\n".join(_op_line(s) for s in OPERATIONS.values())


def example_contracts(exclude_operation: str | None = None) -> list[str]:
    out = []
    for path in sorted(EXAMPLES_DIR.glob("*.json")):
        contract = load_contract(path.read_text())
        if contract.action.operation != exclude_operation:
            out.append(json.dumps(json.loads(path.read_text()), indent=1))
    return out


def build_system_prompt(target_operation: str) -> str:
    examples = "\n\n".join(f"EXAMPLE {i + 1}:\n{ex}" for i, ex in enumerate(example_contracts(target_operation)))
    return f"{SYSTEM_RULES}\nOPERATION CATALOG\n{operation_catalog()}\n\nWORKED EXAMPLES (for other operations)\n{examples}\n"


def build_user_prompt(target_operation: str) -> str:
    spec = OPERATIONS[target_operation]
    fixture = FIXTURES.get(target_operation)
    available = sorted(fixture.inputs) if fixture else list(spec.params)
    return (
        f"Write the recovery contract for the operation: {spec.name}\n"
        f"Description: {spec.description}\n"
        f"Parameters: {list(spec.params)}\n"
        f"Returns: {list(spec.returns)}\n"
        f"AVAILABLE INPUTS (values the calling agent supplies; use only these names): {available}\n"
    )
