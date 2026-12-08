"""The ingest command's wiring, with no network and no model."""

from __future__ import annotations

import logging

import pytest

from triagebot_ai.chunking import Chunk
from triagebot_ai.ingest import TOKEN_LIMIT, Stats, _embed_chunks, build_parser, main


class StubEmbedder:
    """Stands in for Embedder: same surface, no onnxruntime."""

    def __init__(self, tokens: int = 10) -> None:
        self.tokens = tokens
        self.batches: list[list[str]] = []

    def embed(self, texts, batch_size: int = 8):  # noqa: ANN001, ARG002
        self.batches.append(list(texts))
        return [[0.1] * 384 for _ in texts]

    def count_tokens(self, text: str) -> int:  # noqa: ARG002
        return self.tokens


class TestEmbedChunks:
    def test_lines_vectors_up_with_chunks(self) -> None:
        chunks = [Chunk(0, "first"), Chunk(1, "second")]

        rows = _embed_chunks(StubEmbedder(), chunks, "docs/index.md")

        assert [row.index for row in rows] == [0, 1]
        assert [row.content for row in rows] == ["first", "second"]
        assert all(len(row.embedding) == 384 for row in rows)

    def test_records_the_token_count(self) -> None:
        rows = _embed_chunks(StubEmbedder(tokens=42), [Chunk(0, "text")], "docs/index.md")

        assert rows[0].token_count == 42

    def test_warns_when_a_chunk_would_be_truncated(self, caplog: pytest.LogCaptureFixture) -> None:
        # The character budget should make this impossible. If it ever fires,
        # chunks are losing their tails and nothing else would say so.
        embedder = StubEmbedder(tokens=TOKEN_LIMIT + 1)

        with caplog.at_level(logging.WARNING):
            _embed_chunks(embedder, [Chunk(0, "text")], "docs/index.md")

        assert "truncated" in caplog.text

    def test_stays_quiet_at_the_limit(self, caplog: pytest.LogCaptureFixture) -> None:
        with caplog.at_level(logging.WARNING):
            _embed_chunks(StubEmbedder(tokens=TOKEN_LIMIT), [Chunk(0, "text")], "docs/index.md")

        assert caplog.text == ""


class TestStats:
    def test_counts_sources_and_chunks_separately(self) -> None:
        stats = Stats()
        stats.add(3)
        stats.add(5)

        assert stats.sources == 2
        assert stats.chunks == 8


class TestParser:
    def test_defaults_come_from_settings(self) -> None:
        args = build_parser().parse_args([])

        assert args.repo == "fastapi/fastapi"
        assert args.docs_prefix == "docs/en/docs/"
        assert args.max_issues == 300
        assert args.max_docs is None

    def test_flags_override_them(self) -> None:
        args = build_parser().parse_args(
            ["--repo", "tiangolo/sqlmodel", "--max-issues", "10", "--max-docs", "5"]
        )

        assert args.repo == "tiangolo/sqlmodel"
        assert args.max_issues == 10
        assert args.max_docs == 5


class TestMain:
    def test_refuses_to_run_with_nothing_to_do(self) -> None:
        # Would otherwise connect to Postgres and load the model to do nothing.
        assert main(["--skip-docs", "--skip-issues"]) == 2
