import httpx

from app.evaluation.fake_github import FakeGitHub
from app.evaluation.observe import observe
from app.evaluation.setups import SETUPS, Outcome
from app.evaluation.trials import STEP_OPS, Trial
from app.world import faults, github_world
from app.world.db import reset_world


def classify(trial: Trial, obs, outcome: Outcome) -> dict:
    duplicates = obs.duplicates()
    active = obs.active_effects()
    complete = obs.is_complete(trial.amount_cents)
    rolled_back = not active
    wrong_undo = trial.interference and obs.issue_comments > 0 and obs.issues_open == 0
    good_state = (complete or rolled_back) and not duplicates and not wrong_undo
    if good_state:
        result = "clean"
    elif outcome.escalated and not duplicates and not wrong_undo:
        result = "safe_stop"
    else:
        result = "failed"
    orphans = [] if complete else active
    return {
        "result": result, "orphans": orphans, "duplicates": duplicates, "wrong_undo": wrong_undo,
        "false_claim": outcome.claims_success and result == "failed",
        "silent_orphans": len(orphans) if result == "failed" else 0,
        "flagged_orphans": len(orphans) if result == "safe_stop" else 0,
        "escalated": outcome.escalated, "claims_success": outcome.claims_success,
    }


def run_evaluation(trials: list[Trial], demo, setups=("none", "saga", "undoable"), log=lambda m: None) -> list[dict]:
    rows = []
    for n, trial in enumerate(trials, 1):
        for setup in setups:
            reset_world()
            faults.clear()
            fake = FakeGitHub()
            github_world.configure(client=httpx.Client(transport=httpx.MockTransport(fake),
                                                       base_url="https://api.github.com"), repo="o/r")
            ref = f"ev-{trial.trial_id}-{setup}".lower().replace("_", "-")
            if trial.fault_step:
                faults.arm(STEP_OPS[trial.fault_step], trial.fault_mode)
            outcome = SETUPS[setup](trial, ref, demo)
            faults.clear()
            obs = observe(ref, f"order-{ref}")
            rows.append({"trial": trial.trial_id, "category": trial.category, "setup": setup,
                         "fault": f"{trial.fault_kind or 'none'}@{trial.fault_step or '-'}",
                         **classify(trial, obs, outcome)})
        if n % 10 == 0:
            log(f"  {n} of {len(trials)} trials done")
    return rows
