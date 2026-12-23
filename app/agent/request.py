import re
from pydantic import BaseModel, ConfigDict, Field


class OrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_ref: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{2,40}$")
    sku: str = Field(pattern=r"^[A-Z0-9-]{2,30}$")
    qty: int = Field(ge=1, le=100)
    amount_cents: int = Field(ge=1, le=10_000_000)
    customer_email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    notes: str = Field(default="", max_length=300)
    create_issue: bool = True        # open a fulfilment ticket on GitHub
    notify_customer: bool = True     # send the confirmation email (irreversible, so it needs approval)
    approved_by: str | None = None   # a person who pre-approves the irreversible step
