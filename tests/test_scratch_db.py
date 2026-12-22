import os

from app.config import settings
from app.scratch_db import scratch_url


def test_scratch_url_adds_a_suffix_once():
    assert scratch_url("postgresql://u:p@localhost:5432/undoable") == "postgresql://u:p@localhost:5432/undoable_test"
    assert scratch_url("postgresql://u:p@localhost:5432/undoable_test") == "postgresql://u:p@localhost:5432/undoable_test"


def test_tests_run_against_the_scratch_database():
    assert settings.database_url.endswith("_test") and os.environ["DATABASE_URL"].endswith("_test")
