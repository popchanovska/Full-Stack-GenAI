import os
from pathlib import Path

import pytest

# The unit tests must not need a database, so stop the app migrating on startup
# before any settings are read.
os.environ.setdefault("RUN_MIGRATIONS_ON_STARTUP", "false")

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "db" / "migrations"


@pytest.fixture(scope="session", autouse=True)
def _schema() -> None:
    """Applies the migrations once, when a test database is configured.

    Without this the integration tests rely on pytest's alphabetical file
    order: test_ingest_integration.py runs before
    test_migrations_integration.py, which was the only thing creating the
    schema. That passes against a developer's already-migrated database and
    fails against a bare CI container — exactly the wrong way round, since
    the green run is the one that proves nothing.

    Applying twice is a no-op, so this costs the migrations tests nothing.
    """
    url = os.environ.get("TRIAGEBOT_TEST_DATABASE_URL")

    if not url:
        return

    from triagebot_ai.migrations import apply_all

    apply_all(url, MIGRATIONS_DIR)
