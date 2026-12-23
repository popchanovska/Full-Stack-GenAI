"""The ingestion command: repository docs and past issues into pgvector.

Run it with `python -m triagebot_ai.ingest`.

A command rather than an HTTP endpoint, for two reasons. Render's free tier
has no cron and no background workers, so there is nothing to schedule a job
with; and embedding a few thousand chunks on a 0.1 CPU instance takes minutes,
which is not something to do inside a request.

Each source is committed on its own. A run that dies halfway leaves the
documents it finished already stored, and re-running is cheap because every
write is an upsert keyed on the source.
"""

from __future__ import annotations

import argparse
import logging
from collections.abc import Sequence
from dataclasses import dataclass

import psycopg
from psycopg import Connection

from .chunking import Chunk, chunk_issue, chunk_markdown
from .config import get_settings
from .embeddings import Embedder, get_embedder
from .github import GitHubReader, RepoRef, build_client
from .store import (
    ChunkRow,
    count_chunks,
    count_source_chunks,
    replace_chunks,
    upsert_issue,
    upsert_repository,
)

logger = logging.getLogger(__name__)

# bge-small truncates here, silently. A chunk over the limit loses its tail.
TOKEN_LIMIT = 512

# Documents left out of the corpus, with the measurement that justifies it.
#
# FastAPI's changelog is one file holding 1596 of 3199 document chunks — half
# the documentation corpus — and it quotes every merged pull request, so it
# reads like an issue and competes with real documentation for every
# issue-shaped query. Excluding it lifts R@1 from 0.139 to 0.229 on an
# otherwise unchanged corpus. See docs/retrieval.md.
#
# Paths, not patterns: an exclusion that silently matched more than it was
# meant to would be invisible in the numbers it changed.
EXCLUDED_DOCS = frozenset({"docs/en/docs/release-notes.md"})


@dataclass
class Stats:
    sources: int = 0
    chunks: int = 0

    def add(self, chunks: int) -> None:
        self.sources += 1
        self.chunks += chunks


def _embed_chunks(embedder: Embedder, chunks: Sequence[Chunk], source_ref: str) -> list[ChunkRow]:
    vectors = embedder.embed([chunk.text for chunk in chunks])
    rows: list[ChunkRow] = []

    for chunk, vector in zip(chunks, vectors, strict=True):
        tokens = embedder.count_tokens(chunk.text)

        if tokens > TOKEN_LIMIT:
            # The character budget should prevent this. If it ever fires, the
            # budget is wrong for this content and chunks are losing their
            # tails without anything else saying so.
            logger.warning(
                "chunk %s#%d is %d tokens, over the model's %d-token limit; it will be truncated",
                source_ref,
                chunk.index,
                tokens,
                TOKEN_LIMIT,
            )

        rows.append(
            ChunkRow(
                index=chunk.index,
                content=chunk.text,
                token_count=tokens,
                embedding=vector,
            )
        )

    return rows


def _clear_excluded_documents(conn: Connection, repository_id: int) -> int:
    """Removes chunks an earlier ingest stored for a now-excluded document.

    replace_chunks only prunes within a source, so a document that drops out of
    the selection keeps every chunk it ever had — still indexed, still
    answering queries, with nothing left to replace it. Without this, excluding
    the changelog would only take effect on a database that had never been
    ingested, which is the opposite of where it matters.

    Deliberately not a general "prune anything not selected": that would make a
    `--max-docs 15` smoke run delete the rest of the corpus.
    """
    cleared = 0

    for path in sorted(EXCLUDED_DOCS):
        stored = count_source_chunks(conn, repository_id, "doc", path)

        if not stored:
            continue

        replace_chunks(conn, repository_id, "doc", path, [])
        conn.commit()
        cleared += stored

        logger.info("cleared %d chunks stored for excluded document %s", stored, path)

    return cleared


def ingest_documents(
    conn: Connection,
    reader: GitHubReader,
    embedder: Embedder,
    repo: RepoRef,
    repository_id: int,
    *,
    ref: str,
    prefix: str,
    limit: int | None = None,
) -> Stats:
    _clear_excluded_documents(conn, repository_id)

    paths = [
        path
        for path in reader.list_paths(repo, ref, prefix=prefix, suffix=".md")
        if path not in EXCLUDED_DOCS
    ]

    # Excluded before the limit, so --max-docs 15 fetches fifteen documents
    # that count rather than fourteen and the changelog.
    if limit is not None:
        paths = paths[:limit]

    logger.info("ingesting %d documents from %s@%s", len(paths), repo, ref)
    stats = Stats()

    for position, path in enumerate(paths, start=1):
        document = reader.fetch_document(repo, ref, path)
        chunks = chunk_markdown(document.text)

        if not chunks:
            logger.info("doc %d/%d %s -> empty, skipped", position, len(paths), path)
            continue

        rows = _embed_chunks(embedder, chunks, path)
        replace_chunks(conn, repository_id, "doc", path, rows)
        conn.commit()
        stats.add(len(rows))

        logger.info("doc %d/%d %s -> %d chunks", position, len(paths), path, len(rows))

    return stats


def ingest_issues(
    conn: Connection,
    reader: GitHubReader,
    embedder: Embedder,
    repo: RepoRef,
    repository_id: int,
    *,
    limit: int,
) -> Stats:
    issues = reader.list_issues(repo, limit=limit)
    logger.info("ingesting %d issues from %s", len(issues), repo)
    stats = Stats()

    for position, issue in enumerate(issues, start=1):
        # The issue row as well as its chunks: retrieval finds a chunk, and
        # day 5 needs somewhere to look up what issue that chunk belongs to.
        upsert_issue(conn, repository_id, issue)

        chunks = chunk_issue(issue.number, issue.title, issue.body)
        rows = _embed_chunks(embedder, chunks, f"issue-{issue.number}")
        replace_chunks(conn, repository_id, "issue", str(issue.number), rows)
        conn.commit()
        stats.add(len(rows))

        if position % 25 == 0 or position == len(issues):
            logger.info("issues %d/%d", position, len(issues))

    return stats


def build_parser() -> argparse.ArgumentParser:
    settings = get_settings()
    parser = argparse.ArgumentParser(
        prog="python -m triagebot_ai.ingest",
        description="Ingest repository docs and past issues into pgvector.",
    )
    parser.add_argument("--repo", default=settings.corpus_repo, help="owner/name to ingest")
    parser.add_argument(
        "--docs-prefix",
        default=settings.corpus_docs_prefix,
        help="only ingest .md files under this path",
    )
    parser.add_argument("--max-docs", type=int, default=None, help="stop after this many documents")
    parser.add_argument(
        "--max-issues",
        type=int,
        default=settings.corpus_max_issues,
        help="most recently updated issues to ingest",
    )
    parser.add_argument("--skip-docs", action="store_true")
    parser.add_argument("--skip-issues", action="store_true")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    args = build_parser().parse_args(argv)

    if args.skip_docs and args.skip_issues:
        logger.error("nothing to do: --skip-docs and --skip-issues were both given")
        return 2

    settings = get_settings()
    repo = RepoRef.parse(args.repo)
    embedder = get_embedder()

    with (
        build_client(settings.github_token) as client,
        psycopg.connect(settings.database_url) as conn,
    ):
        reader = GitHubReader(client)
        repository_id = upsert_repository(conn, repo.owner, repo.name)
        conn.commit()

        docs = Stats()
        issues = Stats()

        if not args.skip_docs:
            ref = reader.default_branch(repo)
            docs = ingest_documents(
                conn,
                reader,
                embedder,
                repo,
                repository_id,
                ref=ref,
                prefix=args.docs_prefix,
                limit=args.max_docs,
            )

        if not args.skip_issues:
            issues = ingest_issues(
                conn, reader, embedder, repo, repository_id, limit=args.max_issues
            )

        total = count_chunks(conn, repository_id)

    logger.info(
        "done: %d documents -> %d chunks, %d issues -> %d chunks, %d chunks stored for %s",
        docs.sources,
        docs.chunks,
        issues.sources,
        issues.chunks,
        total,
        repo,
    )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
