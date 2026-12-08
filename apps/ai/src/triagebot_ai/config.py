"""Settings, read from the environment and from the repository-root .env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# .../apps/ai/src/triagebot_ai/config.py -> repository root
_REPO_ROOT = Path(__file__).resolve().parents[4]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # Every variable this project owns is namespaced. pydantic-settings
        # gives the process environment precedence over .env, so a bare
        # DATABASE_URL exported in a developer's shell profile silently wins
        # over the one in .env — which is how an ingest once wrote to an
        # unrelated database and failed on a missing table. A prefix nobody
        # else uses removes the whole class of collision.
        env_prefix="TRIAGEBOT_",
    )

    # Compose publishes Postgres on 5433 to stay clear of a host install on 5432.
    database_url: str = "postgresql://triagebot:triagebot@localhost:5433/triagebot"
    ai_service_port: int = 8000

    migrations_dir: Path = _REPO_ROOT / "db" / "migrations"
    # Render's free tier has no shell, so the service migrates itself on boot.
    # Tests turn this off so they need no database.
    run_migrations_on_startup: bool = True

    # Fixed by migration 0001: vectors from different models cannot share a
    # column, so changing these means a new migration and a full re-ingest.
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_dim: int = 384
    # fastembed downloads the ONNX model here once. Gitignored. On Render the
    # filesystem is ephemeral, so day 10 bakes the model into the image rather
    # than paying the download on every cold start.
    embedding_cache_dir: Path = _REPO_ROOT / ".cache" / "fastembed"

    # ---- Corpus ingestion ----
    corpus_repo: str = "fastapi/fastapi"
    corpus_docs_prefix: str = "docs/en/docs/"
    corpus_max_issues: int = 300
    # Optional: raises GitHub's unauthenticated 60 requests/hour to 5000.
    github_token: str | None = None


@lru_cache
def get_settings() -> Settings:
    """Cached so the environment is read once per process."""
    return Settings()
