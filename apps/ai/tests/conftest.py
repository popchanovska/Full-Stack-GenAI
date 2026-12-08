import os
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest

# The unit tests must not need a database, so stop the app migrating on startup
# before any settings are read.
os.environ.setdefault("TRIAGEBOT_RUN_MIGRATIONS_ON_STARTUP", "false")

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "db" / "migrations"

# The integration tests TRUNCATE every table between cases, so they refuse to
# touch a database that is not obviously disposable.
TEST_DATABASE_SUFFIX = "_test"


def require_test_database(url: str) -> str:
    """Returns the database name, or refuses if it is not a test database.

    This exists because the obvious thing to do — point the tests at the
    database Compose is already running — silently destroys whatever has been
    ingested into it. Losing a corpus to a test run is a bad way to learn that.
    """
    name = urlsplit(url).path.lstrip("/")

    if not name.endswith(TEST_DATABASE_SUFFIX):
        raise RuntimeError(
            f"TRIAGEBOT_TEST_DATABASE_URL points at the database {name!r}. These tests "
            f"TRUNCATE every table, so they only run against a database whose name ends "
            f"in {TEST_DATABASE_SUFFIX!r}. Use {name}{TEST_DATABASE_SUFFIX} instead — it "
            f"is created automatically if it does not exist."
        )

    return name


def _ensure_database(url: str) -> None:
    """Creates the test database if it is missing.

    Checked against pg_database rather than by connecting and interpreting the
    failure: psycopg reports both "no such database" and "wrong password" as an
    OperationalError with no sqlstate, so there is nothing reliable to match on.
    """
    import psycopg
    from psycopg import sql

    name = require_test_database(url)
    parts = urlsplit(url)
    admin_url = urlunsplit(parts._replace(path="/postgres"))

    try:
        with psycopg.connect(admin_url, autocommit=True, connect_timeout=5) as conn:
            if conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
                return

            # An identifier cannot be a query parameter, hence sql.Identifier
            # rather than an f-string.
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    except psycopg.OperationalError:
        # No maintenance database, or no rights to it. Leave the main
        # connection to fail with its own, more specific error.
        return


@pytest.fixture(scope="session", autouse=True)
def _schema() -> None:
    """Prepares the test database once, when one is configured.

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

    _ensure_database(url)
    apply_all(url, MIGRATIONS_DIR)
