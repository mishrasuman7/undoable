import json
from pathlib import Path

from app.contracts.models import Contract, load_contract

CONTRACTS = Path(__file__).resolve().parent.parent / "app" / "contracts"


def validated(filename: str) -> Contract:
    """A hand-written contract with passing evidence attached, as if the sandbox had approved it."""
    folder = "examples" if (CONTRACTS / "examples" / filename).exists() else "reference"
    data = json.loads((CONTRACTS / folder / filename).read_text())
    data["evidence"] = [{"case": "sandbox", "passed": True}]
    data["state"] = "validated"
    return load_contract(data)
