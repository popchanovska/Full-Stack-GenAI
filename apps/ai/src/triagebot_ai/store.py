"""Writing the corpus into Postgres.

Two tables are touched. `chunks` holds the embedded text. `issues` holds the
corpus repository's issues themselves, so that day 5 can name a duplicate it
has retrieved rather than handing back an anonymous block of text — a chunk's
`source_ref` is the issue number, and the join needs a row to land on.

That overlaps slightly with the gateway, which upserts issues it receives by
webhook. The overlap is real but narrow: the gateway mirrors repositories
TriageBot is installed on, and this mirrors a read-only corpus repository that
has no installation at all.

Vectors go over the wire as pgvector's text format with an explicit ::vector
cast. It needs no extra adapter package and makes the conversion visible at
the call site rather than hidden in a driver hook.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass

from psycopg import Connection

from .github import Issue

logger = logging.getLogger(__name__)

# float32 needs nine significant decimal digits to survive a round trip.
_VECTOR_PRECISION = 9


@dataclass(frozen=True)
class ChunkRow:
    index: int
    content: str
    token_count: int
    embedding: Sequence[float]


def _vector_literal(values: Sequence[float]) -> str:
    return "[" + ",".join(f"{value:.{_VECTOR_PRECISION}g}" for value in values) + "]"


def upsert_repository(conn: Connection, owner: str, name: str) -> int:
    """Returns the repository id, creating the row if this is a first ingest.

    installation_id stays NULL: a corpus repository is read over the public
    API and has no GitHub App installed on it.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO repositories (owner, name)
            VALUES (%s, %s)
            ON CONFLICT (owner, name) DO UPDATE SET owner = EXCLUDED.owner
            RETURNING id
            """,
            (owner, name),
        )
        row = cur.fetchone()

    if row is None:
        raise RuntimeError(f"repository upsert returned no row for {owner}/{name}")

    return int(row[0])


def find_repository(conn: Connection, owner: str, name: str) -> int | None:
    """Returns the repository id, or None if it has never been ingested.

    Separate from upsert_repository because searching must not create
    anything: a typo in --repo should report an empty corpus, not quietly
    register a new repository and return no results.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id FROM repositories WHERE owner = %s AND name = %s",
            (owner, name),
        )
        row = cur.fetchone()

    return None if row is None else int(row[0])


def upsert_issue(conn: Connection, repository_id: int, issue: Issue) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO issues (repository_id, issue_number, github_node_id, title, body,
                                author, state, labels, github_created_at, github_updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (repository_id, issue_number) DO UPDATE
               SET github_node_id    = EXCLUDED.github_node_id,
                   title             = EXCLUDED.title,
                   body              = EXCLUDED.body,
                   -- COALESCE, not a plain overwrite: the list endpoint can
                   -- report a null user for a deleted account, and an ingest
                   -- must not blank out an author the webhook already stored.
                   author            = COALESCE(EXCLUDED.author, issues.author),
                   state             = EXCLUDED.state,
                   labels            = EXCLUDED.labels,
                   github_created_at = EXCLUDED.github_created_at,
                   github_updated_at = EXCLUDED.github_updated_at,
                   ingested_at       = now()
            """,
            (
                repository_id,
                issue.number,
                issue.node_id,
                issue.title,
                issue.body or None,
                issue.author,
                issue.state,
                list(issue.labels),
                issue.created_at or None,
                issue.updated_at or None,
            ),
        )


def replace_chunks(
    conn: Connection,
    repository_id: int,
    source_type: str,
    source_ref: str,
    rows: Sequence[ChunkRow],
) -> int:
    """Upserts this source's chunks and removes any the new version no longer has.

    The delete is the part that is easy to leave out. Re-ingesting a document
    that got shorter would otherwise leave its old tail chunks in place, still
    indexed and still answering queries, with nothing pointing at them.
    """
    with conn.cursor() as cur:
        if rows:
            cur.executemany(
                """
                INSERT INTO chunks (repository_id, source_type, source_ref, chunk_index,
                                    content, token_count, embedding)
                VALUES (%s, %s, %s, %s, %s, %s, %s::vector)
                ON CONFLICT (repository_id, source_type, source_ref, chunk_index) DO UPDATE
                   SET content     = EXCLUDED.content,
                       token_count = EXCLUDED.token_count,
                       embedding   = EXCLUDED.embedding,
                       created_at  = now()
                """,
                [
                    (
                        repository_id,
                        source_type,
                        source_ref,
                        row.index,
                        row.content,
                        row.token_count,
                        _vector_literal(row.embedding),
                    )
                    for row in rows
                ],
            )

        cur.execute(
            """
            DELETE FROM chunks
             WHERE repository_id = %s
               AND source_type = %s
               AND source_ref = %s
               AND chunk_index >= %s
            """,
            (repository_id, source_type, source_ref, len(rows)),
        )

    return len(rows)


def count_source_chunks(
    conn: Connection,
    repository_id: int,
    source_type: str,
    source_ref: str,
) -> int:
    """How many chunks one source has stored right now.

    Narrower than count_chunks because dropping a source from the ingest needs
    to report what it removed, and "nothing stored" has to be told apart from
    "cleared something".
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT count(*)
              FROM chunks
             WHERE repository_id = %s
               AND source_type = %s
               AND source_ref = %s
            """,
            (repository_id, source_type, source_ref),
        )
        row = cur.fetchone()

    return int(row[0]) if row else 0


def count_chunks(conn: Connection, repository_id: int, source_type: str | None = None) -> int:
    with conn.cursor() as cur:
        if source_type is None:
            cur.execute("SELECT count(*) FROM chunks WHERE repository_id = %s", (repository_id,))
        else:
            cur.execute(
                "SELECT count(*) FROM chunks WHERE repository_id = %s AND source_type = %s",
                (repository_id, source_type),
            )
        row = cur.fetchone()

    return int(row[0]) if row else 0
