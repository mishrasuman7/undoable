"""Tests and self-checks run in a separate scratch database (<name>_test) so they can
reset things freely without touching your real contracts, approvals and ledger."""
import os
from urllib.parse import urlparse

import psycopg

from app.config import settings


def scratch_url(url: str) -> str:
    parts = urlparse(url)
    name = parts.path.lstrip("/") or "postgres"
    if not name.endswith("_test"):
        name += "_test"
    return parts._replace(path="/" + name).geturl()


def use_scratch_database() -> str:
    """Point this process (and any child process it starts) at the scratch database,
    creating it if it does not exist yet. Returns the scratch database URL."""
    target = scratch_url(settings.database_url)
    try:
        psycopg.connect(target, connect_timeout=3).close()
    except psycopg.OperationalError:
        parts = urlparse(target)
        name = parts.path.lstrip("/")
        try:
            with psycopg.connect(parts._replace(path="/postgres").geturl(), autocommit=True, connect_timeout=3) as conn:
                conn.execute(f'CREATE DATABASE "{name}"')
        except psycopg.Error:
            pass  # database not running; the tests will skip themselves
    settings.database_url = target
    os.environ["DATABASE_URL"] = target
    return target
