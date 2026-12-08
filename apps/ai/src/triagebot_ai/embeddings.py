"""Local ONNX text embeddings.

Runs BAAI/bge-small-en-v1.5 through onnxruntime via fastembed. Local rather
than a hosted API because ingestion gets re-run many times while the pipeline
is being built and no free embedding quota survives that; pinned rather than
floating because day 9's eval numbers have to be reproducible.

fastembed resolves this model to Qdrant's quantized ONNX build — 67 MB, no
PyTorch anywhere in the dependency tree, which is what makes it plausible on
a 512 MB instance.

Vectors come out L2-normalised, so cosine distance and inner product agree.
That matches `vector_cosine_ops` on the HNSW index in migration 0001.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

from .config import get_settings

logger = logging.getLogger(__name__)

# Measured, not guessed. Peak RSS while embedding 256 long chunks, with the
# model already loaded (~260 MB of that is the model and onnxruntime):
#
#     batch   4   ->  301 MB
#     batch   8   ->  315 MB
#     batch  16   ->  373 MB
#     batch  32   ->  536 MB
#
# Render's free instances are 512 MB, so fastembed's usual batch of 32 would
# be killed. Eight leaves roughly 200 MB of headroom and costs little, since
# ingestion is a job nobody is waiting on. These are macOS figures — Linux
# accounting and onnxruntime's arena differ — but the shape of the curve is
# what matters, and it is steep.
DEFAULT_BATCH_SIZE = 8


class Embedder:
    """Wraps one loaded model. Construct it once; loading is the expensive part."""

    def __init__(self, model_name: str, expected_dim: int, cache_dir: Path | None = None) -> None:
        # Imported here, not at module scope, so that importing this package
        # does not drag onnxruntime into memory. The gateway's health check and
        # the migration runner have no business paying for it.
        from fastembed import TextEmbedding

        if cache_dir is not None:
            cache_dir.mkdir(parents=True, exist_ok=True)

        logger.info("loading embedding model %s", model_name)

        self.model_name = model_name
        self._model = TextEmbedding(
            model_name=model_name,
            cache_dir=str(cache_dir) if cache_dir else None,
        )
        self.dimension = int(self._model.embedding_size)

        if self.dimension != expected_dim:
            # Caught here rather than as a Postgres type error partway through
            # an ingest: the column width is fixed by migration 0001.
            raise ValueError(
                f"{model_name} produces {self.dimension}-dimensional vectors, but the chunks "
                f"table holds vector({expected_dim}). Changing models needs a new migration "
                f"and a full re-ingest."
            )

    def embed(
        self, texts: Sequence[str], batch_size: int = DEFAULT_BATCH_SIZE
    ) -> list[list[float]]:
        """Embeds documents in order. The returned list lines up with `texts`."""
        if not texts:
            return []

        return [vector.tolist() for vector in self._model.embed(list(texts), batch_size=batch_size)]

    def count_tokens(self, text: str) -> int:
        """What the model will actually see, for the token_count column."""
        return int(self._model.token_count(text))


@lru_cache(maxsize=1)
def get_embedder() -> Embedder:
    """Cached: one model per process, loaded on first use."""
    settings = get_settings()

    return Embedder(
        model_name=settings.embedding_model,
        expected_dim=settings.embedding_dim,
        cache_dir=settings.embedding_cache_dir,
    )
