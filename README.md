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

## GitHub App and webhooks

Issue events arrive from a GitHub App at `POST /webhooks/github` on the
gateway. The gateway verifies the HMAC signature, validates the payload and
mirrors the issue into Postgres.

### Registering the App

Settings → Developer settings → GitHub Apps → New GitHub App.

| Setting | Value |
|---|---|
| Webhook URL | your smee channel (see below) |
| Webhook secret | `openssl rand -hex 32`, also in `.env` as `GITHUB_WEBHOOK_SECRET` |
| Repository permissions | Issues *read and write*, Contents *read*, Metadata *read* |
| Subscribe to events | Issues |
| Installation | Only on this account, only the demo repository |

Issues needs *write* even though day 2 only reads: changing an installed App's
permissions forces the owner to re-approve, and day 6 posts labels and
comments. The private key downloads as a `.pem` — keep it outside the repo.

### Local delivery

GitHub cannot reach localhost, so deliveries are proxied:

```bash
npx smee-client --url https://smee.io/YOUR_CHANNEL --target http://localhost:3000/webhooks/github
```

### Verifying without GitHub

The endpoint only trusts the signature, so a signed `curl` is a complete test:

```bash
BODY='{"action":"opened","issue":{"number":1,"node_id":"I_1","title":"test","body":null,"user":{"login":"octocat"},"state":"open","labels":[],"created_at":"2026-12-03T10:00:00Z","updated_at":"2026-12-03T10:00:00Z"},"repository":{"name":"triagebot-demo","owner":{"login":"popchanovska"}},"installation":{"id":1}}'
SIGNATURE="sha256=$(printf '%s' "$BODY" | openssl dgst -sha256 -hmac "$GITHUB_WEBHOOK_SECRET" | awk '{print $2}')"
curl -i -X POST localhost:3000/webhooks/github \
  -H 'content-type: application/json' \
  -H 'x-github-event: issues' \
  -H "x-github-delivery: $(uuidgen)" \
  -H "x-hub-signature-256: $SIGNATURE" \
  --data-binary "$BODY"
```

Send it twice: the second delivery id is new, so it stores; reuse one and the
response turns 204.

### Responses

| Code | Meaning |
|---|---|
| 202 | issue stored |
| 204 | replayed delivery, an unhandled action, an event we do not subscribe to, or a payload older than what we hold |
| 400 | signature valid, payload unusable |
| 401 | signature missing or wrong — nothing is written |
| 500 | our failure; the only response that asks GitHub to retry |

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

The gateway's webhook integration tests skip on the same variable:

```bash
TRIAGEBOT_TEST_DATABASE_URL=postgresql://triagebot:triagebot@localhost:5433/triagebot npm run test -w apps/gateway
```

## Repository layout

See [CLAUDE.md](CLAUDE.md) for the layout, conventions and the record of design
decisions.
