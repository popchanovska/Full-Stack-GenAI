"""Ingestion against a live Postgres with pgvector.

Skipped unless TRIAGEBOT_TEST_DATABASE_URL is set. GitHub and the embedding
model are stubbed — the claims here are about what reaches the database: that
a vector round-trips at the right width, that a re-ingest replaces a source
rather than accumulating it, and that shrinking a document does not leave
orphan chunks behind still answering queries.
"""

from __future__ import annotations

import os

import psycopg
import pytest

from triagebot_ai.github import Document, Issue, RepoRef
from triagebot_ai.ingest import EXCLUDED_DOCS, ingest_documents, ingest_issues
from triagebot_ai.store import (
    ChunkRow,
    count_chunks,
    count_source_chunks,
    replace_chunks,
    upsert_issue,
    upsert_repository,
)

CHANGELOG = "docs/en/docs/release-notes.md"

DATABASE_URL = os.environ.get("TRIAGEBOT_TEST_DATABASE_URL", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not DATABASE_URL, reason="TRIAGEBOT_TEST_DATABASE_URL is not set"),
]

REPO = RepoRef("fastapi", "fastapi")


class StubEmbedder:
    def embed(self, texts, batch_size: int = 8):  # noqa: ANN001, ARG002
        return [[0.1] * 384 for _ in texts]

    def count_tokens(self, text: str) -> int:
        return len(text.split())


class FakeReader:
    """Duck-types GitHubReader with no network."""

    def __init__(self, documents: dict[str, str], issues: list[Issue]) -> None:
        self._documents = documents
        self._issues = issues

    def default_branch(self, repo: RepoRef) -> str:  # noqa: ARG002
        return "master"

    def list_paths(self, repo, ref, *, prefix="", suffix=""):  # noqa: ANN001, ARG002
        return sorted(p for p in self._documents if p.startswith(prefix) and p.endswith(suffix))

    def fetch_document(self, repo, ref, path):  # noqa: ANN001, ARG002
        return Document(path=path, text=self._documents[path])

    def list_issues(self, repo, *, limit, state="all"):  # noqa: ANN001, ARG002
        return self._issues[:limit]


def issue(
    number: int,
    title: str = "Title",
    body: str = "Body text.",
    author: str | None = "octocat",
) -> Issue:
    return Issue(
        number=number,
        node_id=f"I_node{number}",
        title=title,
        body=body,
        author=author,
        labels=("question", "duplicate"),
        state="closed",
        created_at="2026-11-01T00:00:00Z",
        updated_at="2026-12-01T00:00:00Z",
    )


def rows(count: int, content: str = "chunk text") -> list[ChunkRow]:
    return [
        ChunkRow(index=index, content=f"{content} {index}", token_count=3, embedding=[0.1] * 384)
        for index in range(count)
    ]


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
    identifier = upsert_repository(conn, REPO.owner, REPO.name)
    conn.commit()
    return identifier


class TestUpsertRepository:
    def test_is_stable_across_runs(self, conn, repository_id: int) -> None:  # noqa: ANN001
        again = upsert_repository(conn, REPO.owner, REPO.name)

        assert again == repository_id

    def test_leaves_installation_id_null_for_a_corpus_repo(self, conn, repository_id) -> None:  # noqa: ANN001, ARG002
        with conn.cursor() as cur:
            cur.execute("SELECT installation_id FROM repositories")
            assert cur.fetchone()[0] is None


class TestReplaceChunks:
    def test_stores_vectors_at_the_column_width(self, conn, repository_id: int) -> None:  # noqa: ANN001
        replace_chunks(conn, repository_id, "doc", "docs/index.md", rows(3))
        conn.commit()

        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT vector_dims(embedding) FROM chunks")
            assert cur.fetchall() == [(384,)]

        assert count_chunks(conn, repository_id) == 3

    def test_a_second_identical_ingest_changes_nothing(self, conn, repository_id: int) -> None:  # noqa: ANN001
        replace_chunks(conn, repository_id, "doc", "docs/index.md", rows(3))
        replace_chunks(conn, repository_id, "doc", "docs/index.md", rows(3))
        conn.commit()

        assert count_chunks(conn, repository_id) == 3

    def test_updates_content_in_place(self, conn, repository_id: int) -> None:  # noqa: ANN001
        replace_chunks(conn, repository_id, "doc", "docs/index.md", rows(2, "old"))
        replace_chunks(conn, repository_id, "doc", "docs/index.md", rows(2, "new"))
        conn.commit()

        with conn.cursor() as cur:
            cur.execute("SELECT content FROM chunks ORDER BY chunk_index")
            assert [row[0] for row in cur.fetchall()] == ["new 0", "new 1"]

    def test_a_shorter_document_leaves_no_orphans(self, conn, repository_id: int) -> None:  # noqa: ANN001
        # The case the delete exists for. Without it the removed tail stays
        # indexed and keeps answering queries with nothing pointing at it.
        replace_chunks(conn, repository_id, "doc", "docs/index.md", rows(5))
        conn.commit()
        replace_chunks(conn, repository_id, "doc", "docs/index.md", rows(2))
        conn.commit()

        with conn.cursor() as cur:
            cur.execute("SELECT chunk_index FROM chunks ORDER BY chunk_index")
            assert [row[0] for row in cur.fetchall()] == [0, 1]

    def test_sources_do_not_collide(self, conn, repository_id: int) -> None:  # noqa: ANN001
        replace_chunks(conn, repository_id, "doc", "docs/a.md", rows(2))
        replace_chunks(conn, repository_id, "doc", "docs/b.md", rows(2))
        replace_chunks(conn, repository_id, "issue", "1", rows(2))
        conn.commit()

        assert count_chunks(conn, repository_id) == 6
        assert count_chunks(conn, repository_id, "issue") == 2

    def test_an_empty_source_clears_it(self, conn, repository_id: int) -> None:  # noqa: ANN001
        replace_chunks(conn, repository_id, "doc", "docs/index.md", rows(3))
        conn.commit()
        replace_chunks(conn, repository_id, "doc", "docs/index.md", [])
        conn.commit()

        assert count_chunks(conn, repository_id) == 0


class TestUpsertIssue:
    def test_stores_labels_as_an_array(self, conn, repository_id: int) -> None:  # noqa: ANN001
        upsert_issue(conn, repository_id, issue(42))
        conn.commit()

        with conn.cursor() as cur:
            cur.execute("SELECT issue_number, labels, state FROM issues")
            assert cur.fetchone() == (42, ["question", "duplicate"], "closed")

    def test_re_ingesting_updates_rather_than_duplicates(self, conn, repository_id: int) -> None:  # noqa: ANN001
        upsert_issue(conn, repository_id, issue(42, title="Before"))
        upsert_issue(conn, repository_id, issue(42, title="After"))
        conn.commit()

        with conn.cursor() as cur:
            cur.execute("SELECT count(*), max(title) FROM issues")
            assert cur.fetchone() == (1, "After")

    def test_stores_the_author(self, conn, repository_id: int) -> None:  # noqa: ANN001
        upsert_issue(conn, repository_id, issue(42, author="tiangolo"))
        conn.commit()

        with conn.cursor() as cur:
            cur.execute("SELECT author FROM issues")
            assert cur.fetchone() == ("tiangolo",)

    def test_an_absent_author_does_not_blank_a_stored_one(
        self,
        conn,  # noqa: ANN001
        repository_id: int,
    ) -> None:
        """The reason the upsert uses COALESCE rather than a plain overwrite.

        The webhook payload always names a user; the list endpoint reports null
        for a deleted account. Letting an ingest overwrite with null would
        quietly lose what the webhook had already recorded.
        """
        upsert_issue(conn, repository_id, issue(42, author="octocat"))
        upsert_issue(conn, repository_id, issue(42, author=None))
        conn.commit()

        with conn.cursor() as cur:
            cur.execute("SELECT author FROM issues")
            assert cur.fetchone() == ("octocat",)

    def test_an_author_still_arrives_when_there_was_none(
        self,
        conn,  # noqa: ANN001
        repository_id: int,
    ) -> None:
        upsert_issue(conn, repository_id, issue(42, author=None))
        upsert_issue(conn, repository_id, issue(42, author="octocat"))
        conn.commit()

        with conn.cursor() as cur:
            cur.execute("SELECT author FROM issues")
            assert cur.fetchone() == ("octocat",)


class TestIngestDocuments:
    def test_chunks_land_under_their_path(self, conn, repository_id: int) -> None:  # noqa: ANN001
        reader = FakeReader(
            {
                "docs/en/docs/index.md": "# Index\n\nHello.\n",
                "docs/en/docs/tutorial.md": "# Tutorial\n\nStep one.\n\n## Next\n\nStep two.\n",
                "docs/es/docs/index.md": "# Indice\n\nHola.\n",
                "README.md": "# Readme\n",
            },
            [],
        )

        stats = ingest_documents(
            conn,
            reader,  # type: ignore[arg-type]
            StubEmbedder(),  # type: ignore[arg-type]
            REPO,
            repository_id,
            ref="master",
            prefix="docs/en/docs/",
            limit=None,
        )

        assert stats.sources == 2

        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT source_ref FROM chunks ORDER BY source_ref")
            assert [row[0] for row in cur.fetchall()] == [
                "docs/en/docs/index.md",
                "docs/en/docs/tutorial.md",
            ]

    def test_honours_the_document_limit(self, conn, repository_id: int) -> None:  # noqa: ANN001
        reader = FakeReader({f"docs/en/docs/{n}.md": f"# {n}\n\nBody.\n" for n in range(10)}, [])

        stats = ingest_documents(
            conn,
            reader,  # type: ignore[arg-type]
            StubEmbedder(),  # type: ignore[arg-type]
            REPO,
            repository_id,
            ref="master",
            prefix="docs/en/docs/",
            limit=3,
        )

        assert stats.sources == 3


class TestExcludedDocuments:
    """The changelog is left out of the corpus. See docs/retrieval.md."""

    def test_the_changelog_is_the_excluded_document(self) -> None:
        assert CHANGELOG in EXCLUDED_DOCS

    def test_it_is_not_ingested(self, conn, repository_id: int) -> None:  # noqa: ANN001
        reader = FakeReader(
            {
                CHANGELOG: "# Release Notes\n\n## 0.1.0\n\nFixed a thing.\n",
                "docs/en/docs/index.md": "# Index\n\nHello.\n",
            },
            [],
        )

        stats = ingest_documents(
            conn,
            reader,  # type: ignore[arg-type]
            StubEmbedder(),  # type: ignore[arg-type]
            REPO,
            repository_id,
            ref="master",
            prefix="docs/en/docs/",
            limit=None,
        )

        assert stats.sources == 1

        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT source_ref FROM chunks")
            assert [row[0] for row in cur.fetchall()] == ["docs/en/docs/index.md"]

    def test_chunks_an_earlier_ingest_stored_for_it_are_cleared(
        self,
        conn,  # noqa: ANN001
        repository_id: int,
    ) -> None:
        """The case that makes the exclusion worth anything.

        replace_chunks only prunes within a source, so without clearing, a
        database ingested before the exclusion existed would keep answering
        queries from the changelog forever.
        """
        replace_chunks(conn, repository_id, "doc", CHANGELOG, rows(4))
        conn.commit()
        assert count_source_chunks(conn, repository_id, "doc", CHANGELOG) == 4

        ingest_documents(
            conn,
            FakeReader({"docs/en/docs/index.md": "# Index\n\nHello.\n"}, []),  # type: ignore[arg-type]
            StubEmbedder(),  # type: ignore[arg-type]
            REPO,
            repository_id,
            ref="master",
            prefix="docs/en/docs/",
            limit=None,
        )

        assert count_source_chunks(conn, repository_id, "doc", CHANGELOG) == 0

    def test_clearing_leaves_other_documents_alone(self, conn, repository_id: int) -> None:  # noqa: ANN001
        replace_chunks(conn, repository_id, "doc", CHANGELOG, rows(4))
        replace_chunks(conn, repository_id, "doc", "docs/en/docs/kept.md", rows(3))
        conn.commit()

        ingest_documents(
            conn,
            FakeReader({}, []),  # type: ignore[arg-type]
            StubEmbedder(),  # type: ignore[arg-type]
            REPO,
            repository_id,
            ref="master",
            prefix="docs/en/docs/",
            limit=None,
        )

        assert count_source_chunks(conn, repository_id, "doc", "docs/en/docs/kept.md") == 3

    def test_the_limit_counts_only_documents_that_are_kept(
        self,
        conn,  # noqa: ANN001
        repository_id: int,
    ) -> None:
        # Excluding after the limit would spend one of the three on a document
        # that is then thrown away. The names sort after release-notes.md so
        # that the changelog falls inside the limit — with names before it the
        # two orderings give the same answer and the test proves nothing.
        reader = FakeReader(
            {
                CHANGELOG: "# Release Notes\n\nFixed a thing.\n",
                "docs/en/docs/s.md": "# S\n\nBody.\n",
                "docs/en/docs/t.md": "# T\n\nBody.\n",
                "docs/en/docs/u.md": "# U\n\nBody.\n",
            },
            [],
        )

        stats = ingest_documents(
            conn,
            reader,  # type: ignore[arg-type]
            StubEmbedder(),  # type: ignore[arg-type]
            REPO,
            repository_id,
            ref="master",
            prefix="docs/en/docs/",
            limit=3,
        )

        assert stats.sources == 3


class TestIngestIssues:
    def test_stores_the_issue_and_its_chunks(self, conn, repository_id: int) -> None:  # noqa: ANN001
        reader = FakeReader({}, [issue(1), issue(2)])

        stats = ingest_issues(
            conn,
            reader,  # type: ignore[arg-type]
            StubEmbedder(),  # type: ignore[arg-type]
            REPO,
            repository_id,
            limit=10,
        )

        assert stats.sources == 2

        with conn.cursor() as cur:
            # Retrieval finds a chunk; the join is what lets day 5 name it.
            cur.execute(
                """
                SELECT c.source_ref, i.title
                  FROM chunks c
                  JOIN issues i
                    ON i.repository_id = c.repository_id
                   AND i.issue_number = c.source_ref::int
                 WHERE c.source_type = 'issue'
                 ORDER BY i.issue_number
                """
            )
            assert cur.fetchall() == [("1", "Title"), ("2", "Title")]
