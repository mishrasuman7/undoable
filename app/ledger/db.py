from app.world.db import connect

LEDGER_SCHEMA = """
CREATE SCHEMA IF NOT EXISTS ledger;

CREATE TABLE IF NOT EXISTS ledger.runs (
    run_id text PRIMARY KEY,
    task text NOT NULL,
    status text NOT NULL DEFAULT 'running',
    checkpoint jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ledger.effects (
    effect_id serial PRIMARY KEY,
    run_id text NOT NULL REFERENCES ledger.runs(run_id),
    seq int NOT NULL,
    operation text NOT NULL,
    contract_id text,
    params jsonb NOT NULL,
    inputs jsonb,
    idempotency_key text NOT NULL,
    status text NOT NULL DEFAULT 'intended',
    result jsonb,
    error text,
    intent_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    UNIQUE (run_id, seq)
);

ALTER TABLE ledger.effects ADD COLUMN IF NOT EXISTS action_class text;
ALTER TABLE ledger.effects ADD COLUMN IF NOT EXISTS contract_snapshot jsonb;
ALTER TABLE ledger.effects ADD COLUMN IF NOT EXISTS baseline jsonb;

CREATE TABLE IF NOT EXISTS ledger.events (
    event_id bigserial PRIMARY KEY,
    run_id text NOT NULL REFERENCES ledger.runs(run_id),
    effect_id int,
    type text NOT NULL,
    data jsonb,
    at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS events_by_run ON ledger.events (run_id, event_id);

CREATE TABLE IF NOT EXISTS ledger.faults (
    fault_id serial PRIMARY KEY,
    operation text NOT NULL,
    mode text NOT NULL,
    remaining int NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
"""


def init_ledger() -> None:
    """Create the ledger tables if they do not exist. Safe to call every start-up; never deletes data."""
    with connect() as conn:
        conn.execute(LEDGER_SCHEMA)


def reset_ledger() -> None:
    """Delete ALL ledger data and recreate it empty. For tests and demos only."""
    with connect() as conn:
        conn.execute("DROP SCHEMA IF EXISTS ledger CASCADE")
    init_ledger()
