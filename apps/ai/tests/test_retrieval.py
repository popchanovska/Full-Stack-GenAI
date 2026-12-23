"""Retrieval's wiring, with no database and no model.

The claims here are the ones that do not need Postgres: that the instruction
prefix goes onto queries and only onto queries, that collapsing to one hit per
source keeps the closest one, and that the SQL asks the index for the ordering
rather than computing it itself. What the database actually returns for a
given vector is tested in test_retrieval_integration.py.

The connection is faked rather than mocked: `search` builds one query and
reads its rows, so capturing that query is enough to test the shape of it.
"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from triagebot_ai import retrieval
from triagebot_ai.retrieval import (
    DEFAULT_LIMIT,
    QUERY_INSTRUCTION,
    SOURCE_OVERFETCH,
    Hit,
    _best_per_source,
    build_parser,
    embed_query,
    find_related_docs,
    find_similar_issues,
    main,
    search,
)


class RecordingEmbedder:
    """Stands in for Embedder, keeping what it was asked to embed."""

    def __init__(self) -> None:
        self.texts: list[str] = []

    def embed(self, texts, batch_size: int = 8):  # noqa: ANN001, ARG002
        self.texts.extend(texts)
        return [[0.1] * 384 for _ in texts]

    def count_tokens(self, text: str) -> int:  # noqa: ARG002
        return 1


class FakeCursor:
    def __init__(self, rows: Sequence[tuple]) -> None:
        self.rows = list(rows)
        self.sql: str = ""
        self.params: dict[str, object] = {}

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def execute(self, sql: str, params: dict[str, object] | None = None) -> None:
        self.sql = sql
        self.params = dict(params or {})

    def fetchall(self) -> list[tuple]:
        return self.rows


class FakeConnection:
    """Duck-types the part of psycopg's Connection that `search` touches."""

    def __init__(self, rows: Sequence[tuple] = ()) -> None:
        self.cursors: list[FakeCursor] = []
        self._rows = list(rows)

    def cursor(self) -> FakeCursor:
        cursor = FakeCursor(self._rows)
        self.cursors.append(cursor)

        return cursor

    def __enter__(self) -> FakeConnection:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    @property
    def query(self) -> FakeCursor:
        """The one cursor the search opened."""
        (cursor,) = self.cursors

        return cursor


def row(
    source_ref: str = "docs/index.md",
    similarity: float = 0.9,
    *,
    source_type: str = "doc",
    chunk_index: int = 0,
    content: str = "chunk text",
) -> tuple:
    """A row shaped like the SELECT's column order."""
    return (source_type, source_ref, chunk_index, content, similarity)


def hit(source_ref: str, similarity: float, *, source_type: str = "doc") -> Hit:
    return Hit(
        source_type=source_type,
        source_ref=source_ref,
        chunk_index=0,
        content="chunk text",
        similarity=similarity,
    )


@pytest.fixture
def embedder(monkeypatch: pytest.MonkeyPatch) -> RecordingEmbedder:
    """Replaces the cached model, so a unit test never loads onnxruntime."""
    stub = RecordingEmbedder()
    monkeypatch.setattr(retrieval, "get_embedder", lambda: stub)

    return stub


class TestEmbedQuery:
    def test_an_instructed_query_carries_the_prefix(self, embedder: RecordingEmbedder) -> None:
        embed_query("how do I override a dependency?", instruct=True)

        assert embedder.texts == [f"{QUERY_INSTRUCTION}how do I override a dependency?"]

    def test_a_plain_query_is_embedded_verbatim(self, embedder: RecordingEmbedder) -> None:
        embed_query("how do I override a dependency?", instruct=False)

        assert embedder.texts == ["how do I override a dependency?"]

    def test_the_prefix_is_baai_s_wording(self) -> None:
        # Part of how the model was trained, not a prompt to improve. Reworded,
        # it stops matching what the passages were embedded against.
        assert QUERY_INSTRUCTION == "Represent this sentence for searching relevant passages: "

    def test_one_query_is_one_vector(self, embedder: RecordingEmbedder) -> None:
        vector = embed_query("text", instruct=False)

        assert len(vector) == 384


class TestBestPerSource:
    def test_keeps_the_closest_chunk_of_each_source(self) -> None:
        hits = [
            hit("docs/a.md", 0.91),
            hit("docs/a.md", 0.88),
            hit("docs/b.md", 0.77),
        ]

        assert _best_per_source(hits) == [hit("docs/a.md", 0.91), hit("docs/b.md", 0.77)]

    def test_one_source_cannot_fill_the_result(self) -> None:
        # Five chunks of one page is worse grounding than one chunk each from
        # five pages, which is the whole reason this function exists.
        hits = [hit("docs/a.md", 0.9 - index / 100) for index in range(20)]

        assert len(_best_per_source(hits)) == 1

    def test_tells_apart_a_doc_and_an_issue_sharing_a_ref(self) -> None:
        # source_ref is text for both, so the key has to be the pair.
        hits = [hit("1", 0.9, source_type="doc"), hit("1", 0.8, source_type="issue")]

        assert len(_best_per_source(hits)) == 2

    def test_nothing_in_nothing_out(self) -> None:
        assert _best_per_source([]) == []


class TestSearch:
    def test_an_empty_query_never_reaches_the_database(self, embedder: RecordingEmbedder) -> None:
        conn = FakeConnection()

        assert search(conn, 1, "   ") == []  # type: ignore[arg-type]
        assert conn.cursors == []
        assert embedder.texts == []

    def test_scopes_the_search_to_one_repository(self, embedder: RecordingEmbedder) -> None:  # noqa: ARG002
        conn = FakeConnection()

        search(conn, 42, "query")  # type: ignore[arg-type]

        assert conn.query.params["repository_id"] == 42
        assert "repository_id = %(repository_id)s" in conn.query.sql

    def test_filters_by_source_type(self, embedder: RecordingEmbedder) -> None:  # noqa: ARG002
        conn = FakeConnection()

        search(conn, 1, "query", source_type="doc")  # type: ignore[arg-type]

        assert conn.query.params["source_type"] == "doc"
        assert "source_type = %(source_type)s" in conn.query.sql

    def test_searches_every_source_type_when_none_is_named(
        self,
        embedder: RecordingEmbedder,  # noqa: ARG002
    ) -> None:
        conn = FakeConnection()

        search(conn, 1, "query")  # type: ignore[arg-type]

        # The column is still selected; what must be absent is the filter.
        assert "source_type = %(source_type)s" not in conn.query.sql
        assert "source_type" not in conn.query.params

    def test_excludes_one_source_ref(self, embedder: RecordingEmbedder) -> None:  # noqa: ARG002
        conn = FakeConnection()

        search(conn, 1, "query", exclude_source_ref="7")  # type: ignore[arg-type]

        assert conn.query.params["exclude_source_ref"] == "7"
        assert "source_ref <> %(exclude_source_ref)s" in conn.query.sql

    def test_excludes_nothing_by_default(self, embedder: RecordingEmbedder) -> None:  # noqa: ARG002
        conn = FakeConnection()

        search(conn, 1, "query")  # type: ignore[arg-type]

        assert "exclude_source_ref" not in conn.query.sql

    def test_asks_the_index_for_the_ordering(self, embedder: RecordingEmbedder) -> None:  # noqa: ARG002
        # The cast belongs on the parameter. Cast the column instead and HNSW
        # stops serving the ordering, which turns every search into a full scan
        # with a distance computed per row.
        conn = FakeConnection()

        search(conn, 1, "query")  # type: ignore[arg-type]

        assert "ORDER BY embedding <=> %(vector)s::vector" in conn.query.sql
        assert "embedding::vector" not in conn.query.sql

    def test_overfetches_before_collapsing_by_source(self, embedder: RecordingEmbedder) -> None:  # noqa: ARG002
        conn = FakeConnection()

        search(conn, 1, "query", limit=5)  # type: ignore[arg-type]

        assert conn.query.params["fetch"] == 5 * SOURCE_OVERFETCH

    def test_fetches_exactly_the_limit_when_not_collapsing(
        self,
        embedder: RecordingEmbedder,  # noqa: ARG002
    ) -> None:
        conn = FakeConnection()

        search(conn, 1, "query", limit=5, best_per_source=False)  # type: ignore[arg-type]

        assert conn.query.params["fetch"] == 5

    def test_maps_each_row_onto_a_hit(self, embedder: RecordingEmbedder) -> None:  # noqa: ARG002
        conn = FakeConnection([("issue", "123", 2, "the body of an issue", 0.42)])

        (found,) = search(conn, 1, "query")  # type: ignore[arg-type]

        assert found == Hit(
            source_type="issue",
            source_ref="123",
            chunk_index=2,
            content="the body of an issue",
            similarity=0.42,
        )

    def test_never_returns_more_than_the_limit(self, embedder: RecordingEmbedder) -> None:  # noqa: ARG002
        conn = FakeConnection([row(f"docs/{index}.md", 0.9) for index in range(12)])

        assert len(search(conn, 1, "query", limit=3)) == 3  # type: ignore[arg-type]

    def test_keeps_the_order_the_database_returned(self, embedder: RecordingEmbedder) -> None:  # noqa: ARG002
        conn = FakeConnection([row("docs/a.md", 0.9), row("docs/b.md", 0.8), row("docs/c.md", 0.7)])

        found = search(conn, 1, "query")  # type: ignore[arg-type]

        assert [found_hit.source_ref for found_hit in found] == [
            "docs/a.md",
            "docs/b.md",
            "docs/c.md",
        ]


class TestFindRelatedDocs:
    def test_searches_documentation_with_the_instruction(
        self,
        embedder: RecordingEmbedder,
    ) -> None:
        conn = FakeConnection()

        find_related_docs(conn, 1, "a short issue")  # type: ignore[arg-type]

        assert conn.query.params["source_type"] == "doc"
        assert embedder.texts == [f"{QUERY_INSTRUCTION}a short issue"]

    def test_defaults_to_the_shared_limit(self, embedder: RecordingEmbedder) -> None:  # noqa: ARG002
        conn = FakeConnection()

        find_related_docs(conn, 1, "a short issue")  # type: ignore[arg-type]

        assert conn.query.params["fetch"] == DEFAULT_LIMIT * SOURCE_OVERFETCH


class TestFindSimilarIssues:
    def test_searches_issues_without_the_instruction(self, embedder: RecordingEmbedder) -> None:
        conn = FakeConnection()

        find_similar_issues(conn, 1, "an issue title")  # type: ignore[arg-type]

        assert conn.query.params["source_type"] == "issue"
        assert embedder.texts == ["an issue title"]

    def test_leaves_the_issue_being_triaged_out(self, embedder: RecordingEmbedder) -> None:  # noqa: ARG002
        # Without this the top hit is always the issue you asked about, at a
        # distance of essentially zero.
        conn = FakeConnection()

        find_similar_issues(conn, 1, "an issue title", exclude_issue=7)  # type: ignore[arg-type]

        assert conn.query.params["exclude_source_ref"] == "7"

    def test_an_issue_number_is_matched_as_text(self, embedder: RecordingEmbedder) -> None:  # noqa: ARG002
        # source_ref is a text column, so the int has to arrive as a string or
        # it silently matches nothing.
        conn = FakeConnection()

        find_similar_issues(conn, 1, "title", exclude_issue=42)  # type: ignore[arg-type]

        assert conn.query.params["exclude_source_ref"] == "42"

    def test_excludes_nothing_by_default(self, embedder: RecordingEmbedder) -> None:  # noqa: ARG002
        conn = FakeConnection()

        find_similar_issues(conn, 1, "an issue title")  # type: ignore[arg-type]

        assert "exclude_source_ref" not in conn.query.params


class TestParser:
    def test_defaults_come_from_settings(self) -> None:
        args = build_parser().parse_args(["dependency injection"])

        assert args.query == "dependency injection"
        assert args.repo == "fastapi/fastapi"
        assert args.kind == "both"
        assert args.limit == DEFAULT_LIMIT
        assert args.exclude_issue is None

    def test_flags_override_them(self) -> None:
        args = build_parser().parse_args(
            ["query", "--repo", "tiangolo/sqlmodel", "--kind", "issues", "--limit", "3"]
        )

        assert args.repo == "tiangolo/sqlmodel"
        assert args.kind == "issues"
        assert args.limit == 3

    def test_rejects_a_kind_it_cannot_search(self) -> None:
        with pytest.raises(SystemExit):
            build_parser().parse_args(["query", "--kind", "comments"])

    def test_a_query_is_required(self) -> None:
        with pytest.raises(SystemExit):
            build_parser().parse_args([])


class TestMain:
    def test_reports_a_repository_that_was_never_ingested(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """A typo in --repo should say so rather than search an empty corpus.

        It is also what keeps searching read-only: the CLI looks the
        repository up instead of upserting it, so a miss creates nothing.
        """
        monkeypatch.setattr(retrieval.psycopg, "connect", lambda *_, **__: FakeConnection())
        monkeypatch.setattr(retrieval, "find_repository", lambda *_: None)

        assert main(["query", "--repo", "fastapi/fastpai"]) == 1
        assert "has not been ingested" in capsys.readouterr().out
