"""Applies numbered SQL migrations from db/migrations.

Render's free tier gives no shell access, so migrations run as the service
boots. That makes two properties necessary rather than nice to have:

* **Safe to repeat.** Every boot runs this, and Render may restart a free
  service at any time.
* **Safe to run concurrently.** Briefly, two instances can overlap during a
  deploy. A Postgres advisory lock serialises them.

Each migration is applied in its own transaction and recorded in
``schema_migrations`` with a checksum, so editing an already-applied migration
is caught instead of silently diverging between environments.
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

import psycopg

logger = logging.getLogger(__name__)

# Arbitrary but stable, so every instance contends for the same lock.
_ADVISORY_LOCK_KEY = 0x7121AE60

_CREATE_TRACKING_TABLE = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    text        PRIMARY KEY,
    checksum   text        NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now()
)
"""


class MigrationError(RuntimeError):
    """A migration could not be applied, or an applied one has since changed."""


def discover(migrations_dir: Path) -> list[Path]:
    """Return the migration files in lexicographic order, hence the number prefixes."""
    if not migrations_dir.is_dir():
        raise MigrationError(f"migrations directory not found: {migrations_dir}")
    return sorted(path for path in migrations_dir.glob("*.sql") if path.is_file())


def checksum(sql: str) -> str:
    return hashlib.sha256(sql.encode("utf-8")).hexdigest()


def _applied_versions(conn: psycopg.Connection) -> dict[str, str]:
    with conn.cursor() as cur:
        cur.execute("SELECT version, checksum FROM schema_migrations")
        return {version: digest for version, digest in cur.fetchall()}


def apply_all(database_url: str, migrations_dir: Path) -> list[str]:
    """Apply every unapplied migration.

    Returns the versions applied by this call, oldest first. An empty list means
    the schema was already current.
    """
    files = discover(migrations_dir)
    applied: list[str] = []

    with psycopg.connect(database_url, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_lock(%s)", (_ADVISORY_LOCK_KEY,))
        try:
            with conn.cursor() as cur:
                cur.execute(_CREATE_TRACKING_TABLE)
            already = _applied_versions(conn)

            for path in files:
                version = path.stem
                sql = path.read_text(encoding="utf-8")
                digest = checksum(sql)

                if version in already:
                    if already[version] != digest:
                        raise MigrationError(
                            f"{version} has changed since it was applied; "
                            "add a new migration rather than editing this one"
                        )
                    continue

                logger.info("applying migration %s", version)
                with conn.transaction(), conn.cursor() as cur:
                    cur.execute(sql)
                    cur.execute(
                        "INSERT INTO schema_migrations (version, checksum) VALUES (%s, %s)",
                        (version, digest),
                    )
                applied.append(version)
        finally:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_advisory_unlock(%s)", (_ADVISORY_LOCK_KEY,))

    return applied


def main() -> None:
    """Entry point for `python -m triagebot_ai.migrations`, used by CI."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    from .config import get_settings

    settings = get_settings()
    applied = apply_all(settings.database_url, settings.migrations_dir)
    if applied:
        logger.info("applied %d migration(s): %s", len(applied), ", ".join(applied))
    else:
        logger.info("schema already up to date")


if __name__ == "__main__":
    main()
