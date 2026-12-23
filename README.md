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
| Webhook secret | `openssl rand -hex 32`, also in `.env` as `TRIAGEBOT_GITHUB_WEBHOOK_SECRET` |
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
SIGNATURE="sha256=$(printf '%s' "$BODY" | openssl dgst -sha256 -hmac "$TRIAGEBOT_GITHUB_WEBHOOK_SECRET" | awk '{print $2}')"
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
| 413 | body over 1 MB — rejected by the body parser, so the signature is never checked and nothing is written |
| 500 | our failure; the only response that asks GitHub to retry |

## Ingesting the corpus

Retrieval needs a corpus. `fastapi/fastapi` is read over the public API —
read-only, no installation, no credentials — chunked, embedded locally and
written into `pgvector`.

```bash
cd apps/ai && uv run python -m triagebot_ai.ingest
```

That takes several minutes: a few hundred documents and 300 issues, embedded
on the CPU. A quick smoke run instead:

```bash
cd apps/ai && uv run python -m triagebot_ai.ingest --max-docs 15 --max-issues 25
```

Useful flags: `--repo owner/name`, `--docs-prefix`, `--max-docs`,
`--max-issues`, `--skip-docs`, `--skip-issues`.

It is a command rather than an endpoint because Render's free tier has no
cron and no background workers, and because embedding thousands of chunks on
a 0.1 CPU instance is not something to do inside an HTTP request.

Re-running is safe and cheap. Every write is an upsert keyed on
`(repository, source_type, source_ref, chunk_index)`, each source commits on
its own, and a source that shrank has its leftover chunks deleted rather than
left behind.

### Notes

- The first run downloads the ONNX model (~67 MB) into `.cache/fastembed`.
- Embedding runs in batches of 8. That is measured, not arbitrary: peak RSS
  is 315 MB at batch 8 against 536 MB at fastembed's default of 32, and a
  Render free instance has 512 MB.
- **An ingest costs about five requests, and needs no token.** Documents are
  cheap: one call for the file tree, then contents from
  `raw.githubusercontent.com`, which is off the API budget entirely. Issues
  come from the search endpoint, one request per hundred.
- **Issues deliberately do not come from `/repos/{owner}/{repo}/issues`.** That
  endpoint mixes pull requests in with issues and cannot exclude them, and in
  `fastapi/fastapi` roughly 96% of recent items are PRs — measured: six pages
  of 100 yielded 25 issues. Worse, REST pagination stops at 1000 items, so
  filtering client-side tops out around 40 real issues no matter how long you
  wait. The search endpoint's `is:issue` filters server-side, so every
  returned item counts: 100 issues in one request.
- **The changelog is skipped.** `release-notes.md` was 1596 of 3199 document
  chunks on its own — half the corpus from one file — and it quotes every
  merged pull request, so it reads like an issue and competed with real
  documentation for every issue-shaped query. Leaving it out lifts R@1 from
  0.139 to 0.229; see [docs/retrieval.md](docs/retrieval.md). A run also
  clears any chunks an earlier ingest stored for it, so an existing database
  stops answering from it.
- **Two separate budgets.** Core REST allows 60 requests an hour
  unauthenticated; search allows 10 a minute. A token
  (`TRIAGEBOT_GITHUB_TOKEN`, **no scopes needed** — the corpus is public)
  raises them to 5000 an hour and 30 a minute, which only matters if you are
  re-ingesting repeatedly.

## Tests

```bash
npm ci && npm run lint && npm run typecheck && npm test
```

```bash
cd apps/ai && uv sync && uv run pytest
```

Integration tests that need a live database are skipped by default. They
TRUNCATE every table between cases, so they refuse to run against a database
whose name does not end in `_test`; `triagebot_test` is created for you on the
first run. To run them:

```bash
cd apps/ai && TRIAGEBOT_TEST_DATABASE_URL=postgresql://triagebot:triagebot@localhost:5433/triagebot_test uv run pytest -m integration
```

The gateway's webhook integration tests skip on the same variable:

```bash
TRIAGEBOT_TEST_DATABASE_URL=postgresql://triagebot:triagebot@localhost:5433/triagebot_test npm run test -w apps/gateway
```

Tests marked `model` download the embedding model and are skipped by default
too. To run everything the AI service has:

```bash
cd apps/ai && TRIAGEBOT_TEST_DATABASE_URL=postgresql://triagebot:triagebot@localhost:5433/triagebot_test uv run pytest -m 'integration or model'
```

## Repository layout

See [CLAUDE.md](CLAUDE.md) for the layout, conventions and the record of design
decisions.
