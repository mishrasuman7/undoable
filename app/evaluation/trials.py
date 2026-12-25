"""The set of failures every setup is tested against. Seeded, so anyone can reproduce the exact same trials."""
import random
from dataclasses import dataclass

STEP_OPS = {"charge": "payments.charge", "issue": "github.create_issue", "email": "email.send"}
CATEGORY_TITLES = {
    "control": "No fault (control)",
    "clean_failure": "A step fails cleanly",
    "lost_response": "A reply is lost (the action happened)",
    "outside_change": "A person changes something before recovery",
    "crash_in_recovery": "The recovery process dies halfway",
}


@dataclass(frozen=True)
class Trial:
    trial_id: str
    category: str
    fault_step: str | None = None      # charge | issue | email
    fault_kind: str | None = None      # fail | lost
    interference: bool = False         # a person comments on the ticket after the failure
    crash_in_recovery: bool = False    # the recovery process dies right after its first undo
    qty: int = 2
    amount_cents: int = 2500

    @property
    def fault_mode(self) -> str | None:
        return {"fail": "fail_before", "lost": "lose_response"}.get(self.fault_kind or "")


def build_trials(scale: int = 1, seed: int = 7) -> list[Trial]:
    """scale=1 gives 60 trials (10 + 10 + 10 + 15 + 15). Every category cycles through the steps so none is favoured."""
    rng = random.Random(seed)
    trials: list[Trial] = []

    def cycle(category: str, count: int, kind: str) -> None:
        for i in range(count * scale):
            trials.append(Trial(f"{category}-{i + 1:02d}", category, ["charge", "issue", "email"][i % 3], kind,
                                qty=rng.randint(1, 5), amount_cents=rng.choice([1500, 2500, 4000, 9900])))

    for i in range(10 * scale):
        trials.append(Trial(f"control-{i + 1:02d}", "control", qty=rng.randint(1, 5),
                            amount_cents=rng.choice([1500, 2500, 4000, 9900])))
    cycle("clean_failure", 10, "fail")
    cycle("lost_response", 10, "lost")
    for i in range(15 * scale):
        trials.append(Trial(f"outside_change-{i + 1:02d}", "outside_change", "email", "fail", interference=True,
                            qty=rng.randint(1, 5), amount_cents=rng.choice([1500, 2500, 4000, 9900])))
    for i in range(15 * scale):
        trials.append(Trial(f"crash_in_recovery-{i + 1:02d}", "crash_in_recovery", "email", "fail",
                            crash_in_recovery=True, qty=rng.randint(1, 5),
                            amount_cents=rng.choice([1500, 2500, 4000, 9900])))
    return trials
