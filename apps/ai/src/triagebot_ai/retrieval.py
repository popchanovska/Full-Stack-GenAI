"""Searching the corpus.

Day 3 filled `chunks` with embedded text. This is the other half: given an
issue's text, find the stored pieces closest to it in meaning.

Two questions get asked of this corpus, and they are not the same shape:

* **"What documentation covers this?"** A short issue against long reference
  prose. Asymmetric — the query and the target look nothing alike.
* **"Has this been reported before?"** An issue against other issues.
  Symmetric — both sides are the same kind of text.

bge-small-en-v1.5 is trained with that distinction in mind: a short query
searching long passages is meant to carry an instruction prefix, while
like-against-like comparison is not. BAAI's own note on the v1.5 models is
that dropping the prefix costs only "a slight degradation", so this is a
default worth measuring rather than asserting — see docs/retrieval.md for the
numbers measured on this corpus.

Stored chunks were embedded with no prefix, which is correct either way:
the instruction belongs to queries, never to passages. So changing this
default never requires a re-ingest.
"""

from __future__ import annotations

import argparse
import logging
from collections.abc import Sequence
from dataclasses import dataclass

import psycopg
from psycopg import Connection

from .config import get_settings
from .embeddings import get_embedder
from .github import RepoRef
from .store import _vector_literal, find_repository

logger = logging.getLogger(__name__)

# BAAI's published instruction for retrieval queries. Theirs verbatim; it is
# part of how the model was trained, not a prompt we are free to reword.
QUERY_INSTRUCTION = "Represent this sentence for searching relevant passages: "

DEFAULT_LIMIT = 5

# How many chunks to pull from the index before collapsing them to one per
# source.
#
# The alternative was `SELECT DISTINCT ON (source_ref) ... ORDER BY source_ref,
# embedding <=> query`, which is exactly right and completely unusable: the
# HNSW index can only serve a plain `ORDER BY distance LIMIT k`, so grouping in
# SQL turns every search into a full scan with a distance computed per row.
# Fetching k * this many nearest chunks and grouping in Python keeps the index
# doing the work.
#
# The cost is a corner: if one source owns all of the nearest chunks, fewer
# than `limit` distinct sources come back. Six is generous against documents
# that chunk into 10-20 pieces, and returning four good sources instead of
# five is a far smaller problem than scanning the table.
SOURCE_OVERFETCH = 6


@dataclass(frozen=True)
class Hit:
    """One retrieved chunk, with how close it was."""

    source_type: str
    # A docs path, or an issue number as text.
    source_ref: str
    chunk_index: int
    content: str
    # 1 - cosine distance. Higher is closer, which is the direction a human
    # reading the dashboard expects; pgvector returns the distance.
    similarity: float


def embed_query(text: str, *, instruct: bool) -> list[float]:
    """Embeds one query string, with or without the retrieval instruction."""
    prepared = f"{QUERY_INSTRUCTION}{text}" if instruct else text

    return get_embedder().embed([prepared])[0]


def search(
    conn: Connection,
    repository_id: int,
    query: str,
    *,
    source_type: str | None = None,
    limit: int = DEFAULT_LIMIT,
    exclude_source_ref: str | None = None,
    instruct: bool = False,
    best_per_source: bool = True,
) -> list[Hit]:
    """Returns the chunks closest to `query`, nearest first.

    `exclude_source_ref` leaves one source out. Duplicate detection needs it:
    an issue is always its own nearest neighbour, at a distance of essentially
    zero, so without this the top hit is the issue you asked about.
    """
    if not query.strip():
        return []

    vector = _vector_literal(embed_query(query, instruct=instruct))
    fetch = limit * SOURCE_OVERFETCH if best_per_source else limit

    conditions = ["repository_id = %(repository_id)s"]
    params: dict[str, object] = {
        "repository_id": repository_id,
        "vector": vector,
        "fetch": fetch,
    }

    if source_type is not None:
        conditions.append("source_type = %(source_type)s")
        params["source_type"] = source_type

    if exclude_source_ref is not None:
        conditions.append("source_ref <> %(exclude_source_ref)s")
        params["exclude_source_ref"] = exclude_source_ref

    where = " AND ".join(conditions)

    with conn.cursor() as cur:
        # The cast on the parameter, not the column: that is what lets the
        # HNSW index on `embedding` serve this ordering.
        cur.execute(
            f"""
            SELECT source_type, source_ref, chunk_index, content,
                   1 - (embedding <=> %(vector)s::vector) AS similarity
              FROM chunks
             WHERE {where}
             ORDER BY embedding <=> %(vector)s::vector
             LIMIT %(fetch)s
            """,
            params,
        )
        rows = cur.fetchall()

    hits = [
        Hit(
            source_type=row[0],
            source_ref=row[1],
            chunk_index=row[2],
            content=row[3],
            similarity=float(row[4]),
        )
        for row in rows
    ]

    if best_per_source:
        hits = _best_per_source(hits)

    return hits[:limit]


def _best_per_source(hits: Sequence[Hit]) -> list[Hit]:
    """Keeps the closest chunk from each source, preserving order.

    Without this, a documentation page that chunked into twenty pieces can
    fill the whole result with itself. Five chunks of one page is worse
    grounding than one chunk each from five pages, even when the five chunks
    are individually closer.
    """
    seen: set[tuple[str, str]] = set()
    best: list[Hit] = []

    for hit in hits:
        key = (hit.source_type, hit.source_ref)

        if key in seen:
            continue

        seen.add(key)
        best.append(hit)

    return best


def find_related_docs(
    conn: Connection,
    repository_id: int,
    query: str,
    *,
    limit: int = DEFAULT_LIMIT,
) -> list[Hit]:
    """Documentation to ground a label choice or a draft reply.

    Instructed: a short issue searching long reference prose is the
    asymmetric case the prefix exists for.
    """
    return search(
        conn,
        repository_id,
        query,
        source_type="doc",
        limit=limit,
        instruct=True,
    )


def find_similar_issues(
    conn: Connection,
    repository_id: int,
    query: str,
    *,
    limit: int = DEFAULT_LIMIT,
    exclude_issue: int | str | None = None,
) -> list[Hit]:
    """Past issues that may be duplicates of this one.

    Not instructed: issue against issue is like against like.
    """
    return search(
        conn,
        repository_id,
        query,
        source_type="issue",
        limit=limit,
        exclude_source_ref=None if exclude_issue is None else str(exclude_issue),
        instruct=False,
    )


# ---- Command line ----------------------------------------------------------
#
# Retrieval has no HTTP endpoint yet on purpose: day 5's agent calls these
# functions in-process as a tool, and day 6 is when the gateway talks to this
# service over HTTP. Until then this is how you see whether search works.

_PREVIEW_CHARS = 160


def build_parser() -> argparse.ArgumentParser:
    settings = get_settings()
    parser = argparse.ArgumentParser(
        prog="python -m triagebot_ai.retrieval",
        description="Search the ingested corpus.",
    )
    parser.add_argument("query", help="text to search for, e.g. an issue title")
    parser.add_argument("--repo", default=settings.corpus_repo, help="owner/name to search")
    parser.add_argument(
        "--kind",
        choices=("docs", "issues", "both"),
        default="both",
        help="what to search (default: both)",
    )
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="hits per kind")
    parser.add_argument(
        "--exclude-issue",
        default=None,
        help="issue number to leave out, as duplicate detection does for the issue it is triaging",
    )

    return parser


def _report(title: str, hits: Sequence[Hit]) -> None:
    print(f"\n{title}")

    if not hits:
        print("  (nothing)")
        return

    for hit in hits:
        preview = " ".join(hit.content.split())[:_PREVIEW_CHARS]
        print(f"  {hit.similarity:.3f}  {hit.source_ref}#{hit.chunk_index}  {preview}")


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")

    args = build_parser().parse_args(argv)
    settings = get_settings()
    repo = RepoRef.parse(args.repo)

    with psycopg.connect(settings.database_url) as conn:
        repository_id = find_repository(conn, repo.owner, repo.name)

        if repository_id is None:
            print(f"{repo} has not been ingested. Run python -m triagebot_ai.ingest first.")
            return 1

        print(f"query: {args.query!r}  repo: {repo}")

        if args.kind in ("docs", "both"):
            _report(
                "documentation (instructed query):",
                find_related_docs(conn, repository_id, args.query, limit=args.limit),
            )

        if args.kind in ("issues", "both"):
            _report(
                "similar issues (plain query):",
                find_similar_issues(
                    conn,
                    repository_id,
                    args.query,
                    limit=args.limit,
                    exclude_issue=args.exclude_issue,
                ),
            )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
