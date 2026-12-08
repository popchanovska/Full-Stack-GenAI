"""The real embedding model.

Marked `model`: these download ~67 MB once and then run from the cache. The
default test run skips them, CI's integration job does not. Stubbing the
model here would prove nothing — the claims are about what bge-small
actually produces.
"""

from __future__ import annotations

import pytest

from triagebot_ai.config import get_settings
from triagebot_ai.embeddings import Embedder

pytestmark = pytest.mark.model


@pytest.fixture(scope="module")
def embedder() -> Embedder:
    settings = get_settings()

    return Embedder(
        model_name=settings.embedding_model,
        expected_dim=settings.embedding_dim,
        cache_dir=settings.embedding_cache_dir,
    )


def test_width_matches_the_column(embedder: Embedder) -> None:
    # vector(384) is fixed by migration 0001.
    assert embedder.dimension == 384


def test_returns_one_vector_per_text_in_order(embedder: Embedder) -> None:
    vectors = embedder.embed(["first text", "second text", "third text"])

    assert len(vectors) == 3
    assert all(len(vector) == 384 for vector in vectors)
    assert vectors[0] != vectors[1]


def test_embedding_nothing_costs_nothing(embedder: Embedder) -> None:
    assert embedder.embed([]) == []


def test_vectors_are_normalised(embedder: Embedder) -> None:
    # The HNSW index uses vector_cosine_ops. Unit vectors make cosine
    # distance and inner product agree, so retrieval cannot drift from the
    # index's notion of nearness.
    (vector,) = embedder.embed(["a sentence to measure"])
    norm = sum(value * value for value in vector) ** 0.5

    assert norm == pytest.approx(1.0, abs=1e-5)


def test_related_text_lands_closer_than_unrelated(embedder: Embedder) -> None:
    query, related, unrelated = embedder.embed(
        [
            "How do I override a dependency in tests?",
            "Use app.dependency_overrides to replace a dependency during testing.",
            "The quick brown fox jumps over the lazy dog.",
        ]
    )

    def similarity(a: list[float], b: list[float]) -> float:
        return sum(x * y for x, y in zip(a, b, strict=True))

    assert similarity(query, related) > similarity(query, unrelated)


def test_counts_the_tokens_the_model_will_see(embedder: Embedder) -> None:
    short = embedder.count_tokens("Hello world.")
    long = embedder.count_tokens("Hello world. " * 50)

    assert short > 0
    assert long > short


def test_refuses_a_model_whose_width_does_not_fit_the_column() -> None:
    settings = get_settings()

    with pytest.raises(ValueError, match="new migration"):
        Embedder(
            model_name=settings.embedding_model,
            expected_dim=768,
            cache_dir=settings.embedding_cache_dir,
        )
