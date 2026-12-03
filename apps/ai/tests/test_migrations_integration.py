"""Applies the real migrations against a live Postgres and asserts the schema.

Skipped unless TRIAGEBOT_TEST_DATABASE_URL is set. CI sets it against a
pgvector service container, which is what makes the migrations job a real test
rather than a smoke screen.
"""

from __future__ import annotations

import os
from pathlib import Path

import psycopg
import pytest

from triagebot_ai.migrations import apply_all

DATABASE_URL = os.environ.get("TRIAGEBOT_TEST_DATABASE_URL", "")
MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "db" / "migrations"

EXPECTED_TABLES = {
    "repositories",
    "issues",
    "webhook_deliveries",
    "chunks",
    "triage_runs",
}

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not DATABASE_URL, reason="TRIAGEBOT_TEST_DATABASE_URL is not set"),
]


@pytest.fixture(scope="module")
def applied() -> list[str]:
    return apply_all(DATABASE_URL, MIGRATIONS_DIR)


def test_records_the_initial_migration(applied: list[str]) -> None:
    """Asserts the end state, not who got there first.

    Against a fresh database this call applies 0001. Against one the service has
    already booted against, it was applied then. Both are correct, so asserting
    `"0001_init" in applied` would fail for the wrong reason.
    """
    with psycopg.connect(DATABASE_URL) as conn, conn.cursor() as cur:
        cur.execute("SELECT version FROM schema_migrations")
        versions = {row[0] for row in cur.fetchall()}

    assert "0001_init" in versions


def test_creates_the_expected_tables(applied: list[str]) -> None:
    with psycopg.connect(DATABASE_URL) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
        )
        tables = {row[0] for row in cur.fetchall()}

    assert tables >= EXPECTED_TABLES


def test_installs_pgvector(applied: list[str]) -> None:
    with psycopg.connect(DATABASE_URL) as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        assert cur.fetchone() is not None


def test_embedding_column_is_384_dimensions(applied: list[str]) -> None:
    with psycopg.connect(DATABASE_URL) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
            "WHERE attrelid = 'chunks'::regclass AND attname = 'embedding'"
        )
        row = cur.fetchone()

    assert row is not None
    assert row[0] == "vector(384)"


def test_embedding_index_uses_hnsw(applied: list[str]) -> None:
    with psycopg.connect(DATABASE_URL) as conn, conn.cursor() as cur:
        cur.execute("SELECT indexdef FROM pg_indexes WHERE indexname = 'chunks_embedding_idx'")
        row = cur.fetchone()

    assert row is not None
    assert "hnsw" in row[0].lower()


def test_reapplying_is_a_no_op(applied: list[str]) -> None:
    """Startup runs migrations every boot, so the second run must change nothing."""
    assert apply_all(DATABASE_URL, MIGRATIONS_DIR) == []
