"""Drafts a recovery contract with an LLM, tests it in the sandbox, and feeds problems back (repair loop)."""
import json
import re
from dataclasses import dataclass, field
from typing import Callable

from pydantic import ValidationError

from app.contracts.models import Contract, ContractState, Evidence, load_contract
from app.drafter.prompt import build_system_prompt, build_user_prompt
from app.llm.client import LLM
from app.sandbox.runner import apply_results, run_sandbox

STRIP_KEYS = ("state", "evidence", "approved_by", "version")


@dataclass
class Attempt:
    number: int
    outcome: str          # "bad_json", "schema_error", "sandbox_failed", "validated"
    detail: str = ""


@dataclass
class DraftResult:
    operation: str
    contract: Contract | None
    attempts: list[Attempt] = field(default_factory=list)

    @property
    def validated(self) -> bool:
        return self.contract is not None and self.contract.state == ContractState.VALIDATED

    @property
    def first_try(self) -> bool:
        return bool(self.attempts) and self.attempts[0].outcome == "validated"


def parse_contract_json(raw: str, operation: str) -> dict:
    text = raw.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    data = json.loads(text)
    if isinstance(data, list) and len(data) == 1:
        data = data[0]
    if not isinstance(data, dict):
        raise ValueError("the answer must be a single JSON object")
    for key in STRIP_KEYS:
        data.pop(key, None)
    data["id"] = operation
    return data


def _format_validation_error(exc: ValidationError) -> str:
    lines = []
    for err in exc.errors()[:8]:
        where = ".".join(str(p) for p in err["loc"]) or "contract"
        lines.append(f"{where}: {err['msg']}")
    return "; ".join(lines)[:1500]


def draft_contract(operation: str, llm: LLM, *, max_attempts: int = 3,
                   sandbox: Callable = run_sandbox, on_attempt: Callable[[Attempt], None] | None = None) -> DraftResult:
    system = build_system_prompt(operation)
    base_user = build_user_prompt(operation)
    result = DraftResult(operation=operation, contract=None)
    feedback = ""
    previous = ""

    for n in range(1, max_attempts + 1):
        user = base_user
        if feedback:
            user += (f"\nYour previous answer was:\n{previous}\n\n"
                     f"It was rejected. Problem:\n{feedback}\n\nFix it and answer with the corrected JSON object only.\n")
        raw = llm.complete_json(system, user)
        previous = raw.strip()[:6000]

        def log(outcome: str, detail: str = "") -> None:
            attempt = Attempt(n, outcome, detail)
            result.attempts.append(attempt)
            if on_attempt:
                on_attempt(attempt)

        try:
            data = parse_contract_json(raw, operation)
            contract = load_contract(data)
            if contract.action.operation != operation:
                raise ValueError(f"the action must call '{operation}', not '{contract.action.operation}'")
        except ValidationError as exc:  # must come first: it is a kind of ValueError
            feedback = _format_validation_error(exc)
            log("schema_error", feedback)
            continue
        except (json.JSONDecodeError, ValueError) as exc:
            feedback = f"The answer was not valid: {exc}"
            log("bad_json", str(exc))
            continue

        evidence = sandbox(contract)
        checked = apply_results(contract, evidence)
        result.contract = checked
        failures = [e for e in evidence if not e.passed]
        if not failures:
            log("validated")
            return result
        feedback = "The contract is well-formed but failed the sandbox test:\n" + "\n".join(
            f"- {e.case}: {e.detail}" for e in failures)
        log("sandbox_failed", feedback)
    return result


def compare_with_reference(draft: Contract, reference: Contract) -> str:
    """'match', 'more_cautious' (claims less recovery than the reference) or 'overclaims'."""
    recoverable = {"reversible", "compensable"}
    d, r = draft.action_class.value, reference.action_class.value
    if d == r or (d in recoverable and r in recoverable):
        return "match"
    return "overclaims" if r == "irreversible" else "more_cautious"
