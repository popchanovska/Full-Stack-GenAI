# TriageBot

An AI agent that triages GitHub issues. A GitHub App webhook feeds a
Node/TypeScript gateway, which asks a Python/FastAPI service to run RAG over
repository docs and past issues and propose labels, likely duplicates and a
draft reply. A React dashboard with GitHub OAuth lets a human approve or edit
before anything is posted back to GitHub.

> Work in progress. Architecture diagram, evaluation results and a demo land on
> day 10.

## Stack

| Layer | Choice |
|---|---|
| Gateway | Node 24, TypeScript, Express |
| AI service | Python 3.13, FastAPI |
| Dashboard | React 19, Vite |
| Store | Postgres 17 with `pgvector` |
| Embeddings | local ONNX `BAAI/bge-small-en-v1.5`, 384 dimensions |
| Local dev | Docker Compose |
| CI | GitHub Actions |

## Quick start

Requires Docker and Node 24.

```bash
cp .env.example .env
docker compose up --build -d
```

```bash
curl -s localhost:3000/healthz && curl -s localhost:8000/healthz
```

The dashboard runs outside Compose, since it ships as static assets:

```bash
npm ci && npm run dev -w apps/web
```

## Tests

```bash
npm ci && npm run lint && npm run typecheck && npm test
```

```bash
cd apps/ai && uv sync && uv run pytest
```

Integration tests that need a live database are skipped by default. To run them:

```bash
cd apps/ai && TRIAGEBOT_TEST_DATABASE_URL=postgresql://triagebot:triagebot@localhost:5433/triagebot uv run pytest -m integration
```

## Repository layout

See [CLAUDE.md](CLAUDE.md) for the layout, conventions and the record of design
decisions.
