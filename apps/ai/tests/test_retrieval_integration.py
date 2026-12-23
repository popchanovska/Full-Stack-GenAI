"""Retrieval against a live Postgres with pgvector.

Skipped unless TRIAGEBOT_TEST_DATABASE_URL is set. The model is stubbed, but
the vectors are not: chunks are stored with handpicked unit vectors and every
query embeds to a known direction, so each expected ordering here is
arithmetic rather than a guess about what bge-small would produce.

What that buys is the half the unit tests cannot reach — that pgvector orders
by the distance we think it does, that similarity really is distance
subtracted from one, and that the scoping clauses exclude what they claim to.

Not tested here: that HNSW serves the ordering. On a corpus of a dozen rows
the planner is right to ignore the index, so an EXPLAIN would assert the
opposite of what production does. test_retrieval.py pins the query shape that
keeps the index usable instead.
"""

from __future__ import annotations

import os
from collections.abc import Sequence

import psycopg
import pytest

from triagebot_ai import retrieval
from triagebot_ai.retrieval import (
    SOURCE_OVERFETCH,
    find_related_docs,
    find_similar_issues,
    search,
)
from triagebot_ai.store import ChunkRow, find_repository, replace_chunks, upsert_repository

DATABASE_URL = os.environ.get("TRIAGEBOT_TEST_DATABASE_URL", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not DATABASE_URL, reason="TRIAGEBOT_TEST_DATABASE_URL is not set"),
]

DIM = 384


def unit(*weights: float) -> list[float]:
    """A unit vector in the leading dimensions, padded to the column width.

    Normalised because the index is cosine and the real embedder returns unit
    vectors; keeping these the same shape means the arithmetic here matches
    what production stores.
    """
    padded = [*weights] + [0.0] * (DIM - len(weights))
    norm = sum(weight * weight for weight in padded) ** 0.5

    return [weight / norm for weight in padded]


# Where every query in this file points, and three distances from it.
HERE = unit(1.0)
NEARBY = unit(4.0, 1.0)  # cosine 0.970
MIDDLE = unit(1.0, 1.0)  # cosine 0.707
AWAY = unit(0.0, 1.0)  # cosine 0, orthogonal


class FixedEmbedder:
    """Stands in for Embedder, answering every query with one vector."""

    def __init__(self, vector: Sequence[float]) -> None:
        self._vector = list(vector)

    def embed(self, texts, batch_size: int = 8):  # noqa: ANN001, ARG002
        return [list(self._vector) for _ in texts]

    def count_tokens(self, text: str) -> int:  # noqa: ARG002
        return 1


@pytest.fixture(autouse=True)
def _queries_point_here(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retrieval, "get_embedder", lambda: FixedEmbedder(HERE))


@pytest.fixture
def conn():
    with psycopg.connect(DATABASE_URL) as connection:
        with connection.cursor() as cur:
            cur.execute(
                "TRUNCATE issues, repositories, webhook_deliveries, chunks, triage_runs "
                "RESTART IDENTITY CASCADE"
            )
        connection.commit()
        yield connection


@pytest.fixture
def repository_id(conn) -> int:  # noqa: ANN001
    identifier = upsert_repository(conn, "fastapi", "fastapi")
    conn.commit()

    return identifier


def write(
    conn,  # noqa: ANN001
    repository_id: int,
    source_type: str,
    source_ref: str,
    *vectors: Sequence[float],
) -> None:
    """Stores one source, one chunk per vector."""
    replace_chunks(
        conn,
        repository_id,
        source_type,
        source_ref,
        [
            ChunkRow(
                index=index,
                content=f"{source_ref} chunk {index}",
                token_count=3,
                embedding=vector,
            )
            for index, vector in enumerate(vectors)
        ],
    )
    conn.commit()


class TestFindRepository:
    def test_finds_an_ingested_repository(self, conn, repository_id: int) -> None:  # noqa: ANN001
        assert find_repository(conn, "fastapi", "fastapi") == repository_id

    def test_returns_none_for_one_that_was_never_ingested(self, conn) -> None:  # noqa: ANN001
        assert find_repository(conn, "fastapi", "fastpai") is None

    def test_a_miss_creates_nothing(self, conn, repository_id: int) -> None:  # noqa: ANN001, ARG002
        """Why this is separate from upsert_repository.

        A typo in --repo must report an empty corpus, not quietly register a
        new repository and then report no results for it.
        """
        find_repository(conn, "fastapi", "fastpai")
        conn.commit()

        with conn.cursor() as cur:
            cur.execute("SELECT owner, name FROM repositories")
            assert cur.fetchall() == [("fastapi", "fastapi")]


class TestOrdering:
    def test_returns_the_nearest_source_first(self, conn, repository_id: int) -> None:  # noqa: ANN001
        write(conn, repository_id, "doc", "docs/away.md", AWAY)
        write(conn, repository_id, "doc", "docs/middle.md", MIDDLE)
        write(conn, repository_id, "doc", "docs/here.md", HERE)

        hits = search(conn, repository_id, "query", source_type="doc")

        assert [hit.source_ref for hit in hits] == [
            "docs/here.md",
            "docs/middle.md",
            "docs/away.md",
        ]

    def test_similarity_counts_up_from_zero(self, conn, repository_id: int) -> None:  # noqa: ANN001
        # 1 - cosine distance: 1.0 on top of the query, 0.0 at a right angle.
        # The dashboard reads these, so the direction matters.
        write(conn, repository_id, "doc", "docs/here.md", HERE)
        write(conn, repository_id, "doc", "docs/away.md", AWAY)

        nearest, furthest = search(conn, repository_id, "query", source_type="doc")

        assert nearest.similarity == pytest.approx(1.0, abs=1e-6)
        assert furthest.similarity == pytest.approx(0.0, abs=1e-6)

    def test_reports_the_closest_chunk_of_a_source(self, conn, repository_id: int) -> None:  # noqa: ANN001
        write(conn, repository_id, "doc", "docs/index.md", AWAY, MIDDLE, NEARBY)

        (hit,) = search(conn, repository_id, "query", source_type="doc")

        assert hit.chunk_index == 2
        assert hit.similarity == pytest.approx(0.970, abs=1e-3)

    def test_carries_the_content_back(self, conn, repository_id: int) -> None:  # noqa: ANN001
        write(conn, repository_id, "doc", "docs/index.md", HERE)

        (hit,) = search(conn, repository_id, "query", source_type="doc")

        assert hit.content == "docs/index.md chunk 0"


class TestScoping:
    def test_only_the_requested_source_type_comes_back(self, conn, repository_id: int) -> None:  # noqa: ANN001
        write(conn, repository_id, "doc", "docs/index.md", HERE)
        write(conn, repository_id, "issue", "1", HERE)

        docs = search(conn, repository_id, "query", source_type="doc")
        issues = search(conn, repository_id, "query", source_type="issue")

        assert [hit.source_ref for hit in docs] == ["docs/index.md"]
        assert [hit.source_ref for hit in issues] == ["1"]

    def test_both_types_come_back_when_none_is_named(self, conn, repository_id: int) -> None:  # noqa: ANN001
        write(conn, repository_id, "doc", "docs/index.md", HERE)
        write(conn, repository_id, "issue", "1", NEARBY)

        hits = search(conn, repository_id, "query")

        assert {hit.source_type for hit in hits} == {"doc", "issue"}

    def test_another_repository_is_not_searched(self, conn, repository_id: int) -> None:  # noqa: ANN001
        other = upsert_repository(conn, "tiangolo", "sqlmodel")
        conn.commit()
        write(conn, repository_id, "doc", "docs/ours.md", MIDDLE)
        write(conn, other, "doc", "docs/theirs.md", HERE)

        hits = search(conn, repository_id, "query", source_type="doc")

        assert [hit.source_ref for hit in hits] == ["docs/ours.md"]

    def test_an_empty_corpus_returns_nothing(self, conn, repository_id: int) -> None:  # noqa: ANN001
        assert search(conn, repository_id, "query") == []


class TestDuplicateDetection:
    def test_an_issue_is_its_own_nearest_neighbour(self, conn, repository_id: int) -> None:  # noqa: ANN001
        # The problem exclude_issue exists for, stated as a test: triaging
        # issue 7 retrieves issue 7 at a distance of essentially zero.
        write(conn, repository_id, "issue", "7", HERE)
        write(conn, repository_id, "issue", "8", MIDDLE)

        hits = find_similar_issues(conn, repository_id, "the text of issue 7")

        assert [hit.source_ref for hit in hits] == ["7", "8"]

    def test_excluding_it_leaves_the_real_candidates(self, conn, repository_id: int) -> None:  # noqa: ANN001
        write(conn, repository_id, "issue", "7", HERE)
        write(conn, repository_id, "issue", "8", MIDDLE)

        hits = find_similar_issues(conn, repository_id, "the text of issue 7", exclude_issue=7)

        assert [hit.source_ref for hit in hits] == ["8"]

    def test_documentation_is_not_a_duplicate_candidate(self, conn, repository_id: int) -> None:  # noqa: ANN001
        write(conn, repository_id, "doc", "docs/index.md", HERE)
        write(conn, repository_id, "issue", "8", AWAY)

        hits = find_similar_issues(conn, repository_id, "an issue title")

        assert [hit.source_ref for hit in hits] == ["8"]

    def test_issues_are_not_documentation_candidates(self, conn, repository_id: int) -> None:  # noqa: ANN001
        write(conn, repository_id, "doc", "docs/index.md", AWAY)
        write(conn, repository_id, "issue", "8", HERE)

        hits = find_related_docs(conn, repository_id, "an issue title")

        assert [hit.source_ref for hit in hits] == ["docs/index.md"]


class TestCollapsingBySource:
    def test_one_source_cannot_fill_the_result(self, conn, repository_id: int) -> None:  # noqa: ANN001
        # Distinct distances for b and c: at equal distance their order is the
        # database's to choose, and asserting one would be testing the tie.
        write(conn, repository_id, "doc", "docs/long.md", NEARBY, NEARBY, NEARBY, NEARBY, NEARBY)
        write(conn, repository_id, "doc", "docs/b.md", MIDDLE)
        write(conn, repository_id, "doc", "docs/c.md", AWAY)

        hits = search(conn, repository_id, "query", source_type="doc", limit=3)

        assert [hit.source_ref for hit in hits] == ["docs/long.md", "docs/b.md", "docs/c.md"]

    def test_every_chunk_comes_back_when_not_collapsing(self, conn, repository_id: int) -> None:  # noqa: ANN001
        # Descending distances, so "nearest first" is what is being asserted
        # rather than the order equal-distance rows happen to arrive in.
        write(conn, repository_id, "doc", "docs/long.md", HERE, NEARBY, MIDDLE)

        hits = search(
            conn,
            repository_id,
            "query",
            source_type="doc",
            limit=3,
            best_per_source=False,
        )

        assert [hit.chunk_index for hit in hits] == [0, 1, 2]

    def test_a_source_owning_the_neighbourhood_returns_fewer_than_asked(
        self,
        conn,  # noqa: ANN001
        repository_id: int,
    ) -> None:
        """The documented cost of overfetching instead of grouping in SQL.

        One source holding every one of the nearest `limit * SOURCE_OVERFETCH`
        chunks crowds the others out of the fetch entirely, so fewer than
        `limit` sources come back. Cheaper than turning each search into a full
        scan, but it is a real corner and should fail loudly if the overfetch
        factor is ever dropped to 1.
        """
        limit = 2
        crowd = [NEARBY] * (limit * SOURCE_OVERFETCH)
        write(conn, repository_id, "doc", "docs/long.md", *crowd)
        write(conn, repository_id, "doc", "docs/b.md", AWAY)

        hits = search(conn, repository_id, "query", source_type="doc", limit=limit)

        assert [hit.source_ref for hit in hits] == ["docs/long.md"]
