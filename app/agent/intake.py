"""Turns a plain-language order into a validated OrderRequest, using a model with a repair loop.
The model only extracts details; the order reference and every limit are enforced by code."""
import json
import uuid

from pydantic import ValidationError

from app.agent.request import OrderRequest
from app.llm.client import LLM

SYSTEM = """You extract a customer order from a message. Answer with ONE JSON object and nothing else:
{"sku": <one of the known SKUs>, "qty": <whole number 1-100>, "amount_cents": <total price in cents, whole number>,
 "customer_email": <email address>, "notes": <short free text, may be empty>}
Known SKUs: %s
If the price is given in dollars or another unit, convert to whole cents (25.00 -> 2500).
Never invent details that are not in the message."""


class IntakeError(Exception):
    pass


def parse_order_text(text: str, llm: LLM, *, known_skus: list[str], max_attempts: int = 3) -> OrderRequest:
    system = SYSTEM % ", ".join(known_skus)
    feedback = ""
    for _ in range(max_attempts):
        raw = llm.complete_json(system, text + feedback).strip()
        try:
            data = json.loads(raw.removeprefix("```json").removesuffix("```").strip())
            if not isinstance(data, dict):
                raise ValueError("the answer must be a single JSON object")
            data = {k: data[k] for k in ("sku", "qty", "amount_cents", "customer_email", "notes") if k in data}
            if data.get("sku") not in known_skus:
                raise ValueError(f"sku must be one of {known_skus}")
            return OrderRequest(order_ref="ord-" + uuid.uuid4().hex[:8], **data)
        except ValidationError as exc:
            problem = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:6])
        except (json.JSONDecodeError, ValueError) as exc:
            problem = str(exc)
        feedback = f"\n\nYour previous answer was rejected: {problem}. Answer again with corrected JSON only."
    raise IntakeError(f"could not understand the order after {max_attempts} tries: {problem}")
