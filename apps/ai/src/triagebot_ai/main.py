"""FastAPI application for the AI service."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from .config import get_settings
from .migrations import apply_all

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    if settings.run_migrations_on_startup:
        applied = apply_all(settings.database_url, settings.migrations_dir)
        logger.info("migrations applied: %s", ", ".join(applied) or "none")
    yield


app = FastAPI(title="TriageBot AI service", version="0.1.0", lifespan=lifespan)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok", "service": "ai"}
