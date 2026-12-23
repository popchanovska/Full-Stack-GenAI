"""What the query instruction prefix is worth on this corpus.

retrieval.py embeds documentation queries with BAAI's retrieval instruction
and issue-to-issue queries without it. BAAI's note on the v1.5 models is that
dropping the prefix costs "a slight degradation" — a claim about their
benchmarks, not about a few hundred pages of FastAPI documentation. This
measures it here, so the default in retrieval.py is a measurement rather than
an assertion. The numbers it produced are written up in docs/retrieval.md.

Ground truth is taken from the corpus rather than hand-labelled, because a
label invented for the occasion measures whoever invented it:

* **Documentation (asymmetric).** An issue whose body links to a page of the
  FastAPI documentation is a labelled pair: the issue text is the query, the
  page it cites is a correct answer.
* **Issues (symmetric).** An issue whose body references another issue is a
  weaker pair — related, not necessarily duplicate.

In both cases the link or reference is stripped out of the query first.
Leaving it in would hand over the answer: the path words in a docs URL, and
the issue number itself, are exactly what the retrieval is supposed to find
without being told.

Both sets are small and both are biased. An issue that cites a page is not a
typical issue, and "related" is not "duplicate" — real duplicate ground truth
means the `duplicate` label read across the full corpus and its comments,
which is day 9's work. Read the output as "does the prefix help, here", not
as retrieval quality.

Run against an ingested corpus:

    cd apps/ai && uv run python scripts/measure_query_prefix.py
"""

from __future__ import annotations

import argparse
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

import psycopg
from psycopg import Connection

from triagebot_ai.chunking import DEFAULT_MAX_CHARS
from triagebot_ai.config import get_settings
from triagebot_ai.github import RepoRef
from triagebot_ai.retrieval import Hit, search
from triagebot_ai.store import find_repository

# Five is what the agent will ask for, so the cut-offs follow it.
LIMIT = 5

DOC_URL = re.compile(r"https?://fastapi\.tiangolo\.com/([a-z0-9\-/]*)")
ISSUE_REF = re.compile(r"(?:#|issues/)(\d{3,6})")


@dataclass(frozen=True)
class Pair:
    """One query and every source_ref that counts as a correct answer."""

    query: str
    expected: frozenset[str]
    # The source the query itself came from, left out as production does.
    exclude: str | None = None


@dataclass(frozen=True)
class Result:
    queries: int
    recall_at_1: float
    recall_at_5: float
    mrr: float


def _issues(conn: Connection, repository_id: int) -> list[tuple[int, str, str]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT issue_number, title, coalesce(body, '')
              FROM issues
             WHERE repository_id = %s
             ORDER BY issue_number
            """,
            (repository_id,),
        )

        return [(int(row[0]), row[1], row[2]) for row in cur.fetchall()]


def _ingested_refs(conn: Connection, repository_id: int, source_type: str) -> set[str]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT source_ref FROM chunks WHERE repository_id = %s AND source_type = %s",
            (repository_id, source_type),
        )

        return {row[0] for row in cur.fetchall()}


def _query_text(number: int, title: str, body: str) -> str:
    """The text the agent hands to retrieval, trimmed to a chunk's budget.

    Shaped like chunk_issue's header so that the symmetric comparison really
    is like against like: stored issue chunks carry the same line.
    """
    return f"Issue #{number}: {title}\n\n{body.strip()}".strip()[:DEFAULT_MAX_CHARS]


def _doc_path(fragment: str, ingested: set[str]) -> str | None:
    """Turns a docs URL path into the repository path it was built from."""
    fragment = fragment.strip("/")

    if not fragment:
        return None

    for candidate in (f"docs/en/docs/{fragment}.md", f"docs/en/docs/{fragment}/index.md"):
        if candidate in ingested:
            return candidate

    return None


def doc_pairs(conn: Connection, repository_id: int, *, exclude: str | None = None) -> list[Pair]:
    """Issues that cite a documentation page, paired with the page.

    `exclude` drops one source from the search, which is how the changelog's
    effect is measured: release-notes.md is half of this corpus by chunk count
    and quotes every merged PR, so it competes with real documentation for
    every issue-shaped query.
    """
    ingested = _ingested_refs(conn, repository_id, "doc")
    pairs: list[Pair] = []

    for number, title, body in _issues(conn, repository_id):
        cited = {
            path
            for fragment in DOC_URL.findall(body)
            if (path := _doc_path(fragment, ingested)) is not None
        }

        if not cited:
            continue

        if exclude is not None and cited == {exclude}:
            # Its only correct answer is the source being excluded, so the
            # query is unanswerable rather than hard. Leaving it in would
            # measure the exclusion, not the corpus.
            continue

        pairs.append(
            Pair(
                query=_query_text(number, title, DOC_URL.sub(" ", body)),
                expected=frozenset(cited),
                exclude=exclude,
            )
        )

    return pairs


def issue_pairs(conn: Connection, repository_id: int) -> list[Pair]:
    """Issues that reference another ingested issue, paired with it."""
    ingested = _ingested_refs(conn, repository_id, "issue")
    pairs: list[Pair] = []

    for number, title, body in _issues(conn, repository_id):
        referenced = {ref for ref in ISSUE_REF.findall(body) if ref in ingested}
        referenced.discard(str(number))

        if not referenced:
            continue

        pairs.append(
            Pair(
                query=_query_text(number, title, ISSUE_REF.sub(" ", body)),
                expected=frozenset(referenced),
                exclude=str(number),
            )
        )

    return pairs


def _rank_of_first_hit(hits: Sequence[Hit], expected: frozenset[str]) -> int | None:
    for rank, hit in enumerate(hits, start=1):
        if hit.source_ref in expected:
            return rank

    return None


def evaluate(
    conn: Connection,
    repository_id: int,
    pairs: Iterable[Pair],
    *,
    source_type: str,
    instruct: bool,
) -> Result:
    ranks: list[int | None] = []

    for pair in pairs:
        hits = search(
            conn,
            repository_id,
            pair.query,
            source_type=source_type,
            limit=LIMIT,
            exclude_source_ref=pair.exclude,
            instruct=instruct,
        )
        ranks.append(_rank_of_first_hit(hits, pair.expected))

    total = len(ranks)

    if total == 0:
        return Result(queries=0, recall_at_1=0.0, recall_at_5=0.0, mrr=0.0)

    return Result(
        queries=total,
        recall_at_1=sum(1 for rank in ranks if rank == 1) / total,
        recall_at_5=sum(1 for rank in ranks if rank is not None) / total,
        mrr=sum(1 / rank for rank in ranks if rank is not None) / total,
    )


def _report(label: str, pairs: Sequence[Pair], instructed: Result, plain: Result) -> None:
    print(f"\n{label} — {len(pairs)} queries")

    if not pairs:
        print("  no labelled pairs in this corpus")
        return

    print(f"  {'':<12}{'R@1':>8}{'R@5':>8}{'MRR':>8}")

    for name, result in (("instructed", instructed), ("plain", plain)):
        print(f"  {name:<12}{result.recall_at_1:>8.3f}{result.recall_at_5:>8.3f}{result.mrr:>8.3f}")

    print(
        f"  {'difference':<12}"
        f"{instructed.recall_at_1 - plain.recall_at_1:>+8.3f}"
        f"{instructed.recall_at_5 - plain.recall_at_5:>+8.3f}"
        f"{instructed.mrr - plain.mrr:>+8.3f}"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python scripts/measure_query_prefix.py",
        description="Measure what the query instruction prefix is worth on the ingested corpus.",
    )
    parser.add_argument(
        "--exclude-doc",
        default=None,
        metavar="PATH",
        help="leave one documentation source out of the search, e.g. the changelog",
    )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = get_settings()
    repo = RepoRef.parse(settings.corpus_repo)

    with psycopg.connect(settings.database_url) as conn:
        repository_id = find_repository(conn, repo.owner, repo.name)

        if repository_id is None:
            print(f"{repo} has not been ingested. Run python -m triagebot_ai.ingest first.")
            return 1

        docs = _ingested_refs(conn, repository_id, "doc")
        issues = _ingested_refs(conn, repository_id, "issue")

        print(f"corpus: {repo}  {len(docs)} documents, {len(issues)} issues")
        print(f"model:  {settings.embedding_model}")

        if args.exclude_doc is not None:
            print(f"excluding: {args.exclude_doc}")

        for label, pairs, source_type in (
            (
                "documentation (asymmetric)",
                doc_pairs(conn, repository_id, exclude=args.exclude_doc),
                "doc",
            ),
            ("similar issues (symmetric)", issue_pairs(conn, repository_id), "issue"),
        ):
            _report(
                label,
                pairs,
                evaluate(conn, repository_id, pairs, source_type=source_type, instruct=True),
                evaluate(conn, repository_id, pairs, source_type=source_type, instruct=False),
            )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
