# TriageBot — working conventions

TriageBot triages GitHub issues. A GitHub App webhook feeds a Node/TypeScript
gateway, which asks a Python/FastAPI service to run RAG over repo docs and past
issues and propose labels, duplicates and a draft reply. A React dashboard with
GitHub OAuth lets a human approve before anything is posted.

## Layout

| Path | What |
|---|---|
| `apps/gateway` | Node/TypeScript. Webhooks, OAuth, REST API. **Owns every write to GitHub.** |
| `apps/ai` | Python/FastAPI. RAG, agent loop, tools. **Proposes only; holds no GitHub write credentials.** |
| `apps/web` | React + Vite dashboard. Ships as static assets, not a container. |
| `db/migrations` | Numbered SQL migrations. The AI service applies them. |
| `docs` | Architecture notes, eval results. |

## Git workflow

- One branch per project day, named for the work rather than the day number:
  `chore/project-scaffold`, `feat/github-webhook`, `feat/ingestion-pipeline`,
  `feat/rag-retrieval`, `feat/triage-agent`, `feat/approval-flow`,
  `feat/dashboard-oauth`, `feat/trace-view-and-hardening`, `test/eval-harness`,
  `chore/deploy-and-docs`.
- The PR title carries the day: `Day 2 — GitHub App webhook receiver with HMAC verification`.
- Small commits, one per task. Tests land with the code, never deferred.
- **Claude pushes branches and opens PRs. Claude does not merge.** Merging is the owner's call.

## Non-negotiables

- Secrets live only in `.env`, which is gitignored. `.env.example` carries placeholders.
- Issue text is untrusted input. Never interpolate it into a prompt undelimited,
  and never let it choose a tool.
- Every write to GitHub requires explicit human approval in the dashboard.
- Webhooks are an optimization, not the source of truth. `webhook_deliveries.delivery_id`
  is UNIQUE and reconciliation-on-read backfills whatever a failed delivery missed.
- No features that weren't asked for.

## Settled decisions

| Decision | Choice | Why |
|---|---|---|
| Embeddings | local ONNX `BAAI/bge-small-en-v1.5`, int8, `vector(384)` | no API quota during repeated ingestion; a pinned model keeps eval numbers reproducible |
| Corpus repo | `fastapi/fastapi`, read-only over REST | flat label taxonomy; its `duplicate` label gives duplicate-detection ground truth |
| Corpus documents | every `docs/en/docs/**.md` except `release-notes.md` | the changelog alone was 1596 of 3199 chunks, half the corpus, and quotes every merged PR, so it reads like an issue and crowds real documentation out of every issue-shaped query; excluding it lifts R@1 from 0.139 to 0.229 — `docs/retrieval.md` |
| Demo repo | a repo the owner admins | a GitHub App cannot be installed on someone else's repo |
| Hosting | both services as containers on Render free; dashboard static on Vercel | keeps Docker parity; free instances are 512 MB / 0.1 CPU |
| Migrations | plain SQL applied under `pg_advisory_lock` | Render free has no shell, so startup must be safe to repeat |
| Triage state | on `triage_runs`, not `issues` | an issue can be re-triaged; GitHub state is not workflow state |
| Embedding batch size | 8 | measured peak RSS 315 MB, against 536 MB at fastembed's default of 32; Render free is 512 MB |
| Env var names | every variable this project reads is prefixed `TRIAGEBOT_` | pydantic-settings and `process.loadEnvFile` both let the process environment beat `.env`, so a bare `DATABASE_URL` in a shell profile silently wins; vendor SDK keys keep their conventional names, where a collision means the same key |
| Webhook ordering | issue upsert guarded on `EXCLUDED.github_updated_at >= issues.github_updated_at` | deliveries are not ordered, so a retried `opened` must not overwrite the `edited` that followed it |

## Commands

```bash
docker compose up --build -d                  # postgres + ai + gateway
npm ci && npm run lint && npm test            # gateway + web
cd apps/ai && uv sync && uv run pytest        # ai service
```

The dashboard runs outside Compose: `npm run dev -w apps/web`.
