from dataclasses import dataclass, field


@dataclass
class Policy:
    """Rules the gateway enforces in code (never left to a model's judgement)."""
    # "operation.parameter": largest value allowed without a human approving
    numeric_limits: dict[str, int] = field(default_factory=lambda: {
        "payments.charge.amount": 100_000,     # cents
        "payments.refund.amount": 100_000,
        "loyalty.award_points.points": 1_000,
    })
    # once something irreversible has happened in a run, nothing after it could be rolled back with it
    block_after_irreversible: bool = True
