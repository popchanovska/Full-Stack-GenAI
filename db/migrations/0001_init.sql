-- 0001_init.sql — initial schema.
--
-- Embedding dimension is fixed here at 384 (BAAI/bge-small-en-v1.5). Vectors
-- from different models cannot share a column, so changing the embedding model
-- means a new migration and a full re-ingest.

CREATE EXTENSION IF NOT EXISTS vector;

-- Repositories TriageBot watches or has ingested as a corpus.
CREATE TABLE repositories (
    id                  bigserial   PRIMARY KEY,
    owner               text        NOT NULL,
    name                text        NOT NULL,
    -- Set when a GitHub App installation exists. NULL for a read-only corpus
    -- repo we only pull over the REST API.
    installation_id     bigint,
    -- Cursor for reconciliation-on-read: the newest issue updated_at we have
    -- durably stored. Lets us backfill issues a failed webhook delivery missed.
    issues_synced_until timestamptz,
    created_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (owner, name)
);

-- Mirror of GitHub issue state. Never holds TriageBot's own workflow state.
CREATE TABLE issues (
    id                bigserial   PRIMARY KEY,
    repository_id     bigint      NOT NULL REFERENCES repositories (id) ON DELETE CASCADE,
    issue_number      integer     NOT NULL,
    github_node_id    text        NOT NULL,
    title             text        NOT NULL,
    body              text,
    author            text,
    state             text        NOT NULL,
    labels            text[]      NOT NULL DEFAULT '{}',
    github_created_at timestamptz,
    github_updated_at timestamptz,
    ingested_at       timestamptz NOT NULL DEFAULT now(),
    -- Makes the webhook path and the reconciliation pull idempotent against
    -- each other: both upsert on this key.
    UNIQUE (repository_id, issue_number)
);

CREATE INDEX issues_repository_id_idx ON issues (repository_id);

-- One row per GitHub webhook delivery, for idempotency and for debugging
-- deliveries that failed while a free-tier service was spun down.
CREATE TABLE webhook_deliveries (
    delivery_id  text        PRIMARY KEY,
    event        text        NOT NULL,
    action       text,
    received_at  timestamptz NOT NULL DEFAULT now(),
    processed_at timestamptz,
    status       text        NOT NULL DEFAULT 'received'
                 CHECK (status IN ('received', 'processed', 'ignored', 'failed')),
    error        text
);

-- RAG corpus: chunked repository docs and past issues.
CREATE TABLE chunks (
    id            bigserial   PRIMARY KEY,
    repository_id bigint      NOT NULL REFERENCES repositories (id) ON DELETE CASCADE,
    source_type   text        NOT NULL CHECK (source_type IN ('doc', 'issue')),
    -- A docs path, or an issue number as text.
    source_ref    text        NOT NULL,
    chunk_index   integer     NOT NULL,
    content       text        NOT NULL,
    token_count   integer,
    embedding     vector(384) NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now(),
    -- Re-ingesting a source replaces its chunks rather than duplicating them.
    UNIQUE (repository_id, source_type, source_ref, chunk_index)
);

-- HNSW rather than IVFFlat: no training step, and better recall on a corpus
-- this small. Cosine distance, to match normalised sentence embeddings.
CREATE INDEX chunks_embedding_idx ON chunks USING hnsw (embedding vector_cosine_ops);

-- One row per agent run over an issue. Workflow state lives here, not on
-- issues, because an issue can be re-triaged after a prompt change.
CREATE TABLE triage_runs (
    id             bigserial   PRIMARY KEY,
    issue_id       bigint      NOT NULL REFERENCES issues (id) ON DELETE CASCADE,
    status         text        NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending', 'triaged', 'approved', 'posted', 'rejected', 'failed')),
    model          text,
    prompt_version text,
    -- Structured agent output: suggested labels, priority, duplicates, draft reply.
    suggestion     jsonb,
    -- Ordered tool calls and retrieved citations, for the dashboard trace view.
    trace          jsonb,
    error          text,
    created_at     timestamptz NOT NULL DEFAULT now(),
    decided_at     timestamptz,
    decided_by     text
);

CREATE INDEX triage_runs_status_idx ON triage_runs (status);
CREATE INDEX triage_runs_issue_id_idx ON triage_runs (issue_id);
