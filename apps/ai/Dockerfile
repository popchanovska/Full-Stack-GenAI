# Build context is the repository root, because the service needs db/migrations,
# which lives outside apps/ai:
#   docker build -f apps/ai/Dockerfile .
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv

# Pinned to match the version used locally, so builds are reproducible.
RUN pip install --no-cache-dir uv==0.11.6

WORKDIR /app/apps/ai

# Dependencies first: editing source then costs no reinstall.
COPY apps/ai/pyproject.toml apps/ai/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY apps/ai/src ./src
COPY db/migrations /app/db/migrations

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH="/app/apps/ai/src"

# Runs unprivileged: the service parses untrusted issue text.
RUN useradd --create-home --uid 10001 app && chown -R app /app /opt/venv
USER app

EXPOSE 8000
CMD ["uvicorn", "triagebot_ai.main:app", "--host", "0.0.0.0", "--port", "8000"]
