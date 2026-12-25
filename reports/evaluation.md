# Evaluation: does recovery actually work?

Generated 2026-12-25 03:36 UTC. Seed 7, scale 2. Every number below comes from reading the real systems after each trial, not from what a setup reports about itself.

## What was compared

- **No recovery**: Calls each step in order. If one fails it stops. Nothing is undone.
- **Hand-written saga**: A competent hand-written saga: tries each step, retries a timed-out call once (reusing the idempotency key for the payment, which supports one), and on failure undoes the steps it KNOWS succeeded, newest first. It has no durable record, no status checks, no conflict detection, no verification and cannot resume if it dies.
- **Undoable**: The full system: gateway, ledger, recovery engine, verifier and worker.

All three get the same order (reserve stock, charge, open a ticket, send an email), the same injected fault at the same step, and the same real systems.

## Headline results

A trial is **clean** when the order ends fully completed or fully rolled back, with no duplicate effects and nothing a person changed being overwritten. It is a **safe stop** when the setup stopped and asked a person instead. Anything else is a **failure**.

| Setup | Trials | Clean | Safe stop | Failure | Silent leftovers | Duplicates | Overwrote a person | False "recovered" claims |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| No recovery | 120 | 26 (22%) | 0 | 94 | 254 | 0 | 0 | 0 |
| Hand-written saga | 120 | 47 (39%) | 0 | 73 | 112 | 13 | 30 | 43 |
| Undoable | 120 | 84 (70%) | 36 | 0 | 0 | 0 | 0 | 0 |

95% confidence interval for the clean rate: No recovery 15% to 30%; Hand-written saga 31% to 48%; Undoable 61% to 78%.
95% confidence interval for the failure rate: No recovery 70% to 85%; Hand-written saga 52% to 69%; Undoable 0% to 3%.

## By kind of fault

Each cell is clean / safe stop / failure out of the trials in that group.

| Fault | No recovery | Hand-written saga | Undoable |
| --- | --- | --- | --- |
| No fault (control) | 20 / 0 / 0 of 20 | 20 / 0 / 0 of 20 | 20 / 0 / 0 of 20 |
| A step fails cleanly | 0 / 0 / 20 of 20 | 20 / 0 / 0 of 20 | 20 / 0 / 0 of 20 |
| A reply is lost (the action happened) | 6 / 0 / 14 of 20 | 7 / 0 / 13 of 20 | 14 / 6 / 0 of 20 |
| A person changes something before recovery | 0 / 0 / 30 of 30 | 0 / 0 / 30 of 30 | 0 / 30 / 0 of 30 |
| The recovery process dies halfway | 0 / 0 / 30 of 30 | 0 / 0 / 30 of 30 | 30 / 0 / 0 of 30 |

## How to read the limits honestly

- GitHub is simulated in this evaluation (an in-memory copy, so a hundred trials do not flood a real repository). The database is real. The live demo runs the same scenarios against real GitHub.
- Payments are simulated everywhere, with the same idempotency behaviour a real payment API has.
- The baselines were written by the author of Undoable. They are deliberately competent, but a different team might write a better one. The code is in `app/evaluation/setups.py` so you can judge for yourself.
- The fault set is limited to four kinds. Real systems fail in more ways.
- The trials are fixed, repeatable scenarios, not a random sample of real traffic, so the confidence intervals are only a guide.
- A "safe stop" is not a win for free: it hands a decision to a person. It is counted separately on purpose.
- When the reply to the last step (the email) is lost, the email was sent but the order is rolled back, so Undoable stops and asks a person. It cannot yet finish the order forward instead.
