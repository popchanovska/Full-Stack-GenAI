/**
 * Persistence for webhook deliveries and the issues they carry.
 *
 * Every statement is parameterised. Issue titles and bodies are attacker-
 * controlled text, and they are never concatenated into SQL.
 */
import type { Queryable } from '../db.js';
import type { IssuesEvent } from './events.js';

export type DeliveryStatus = 'received' | 'processed' | 'ignored' | 'failed';

export interface DeliveryRef {
  deliveryId: string;
  event: string;
  action: string | null;
}

/**
 * Inserts the delivery, returning false when GitHub has sent this id before.
 *
 * This is the idempotency check, and it is deliberately a write rather than a
 * read-then-write: `delivery_id` is the primary key, so Postgres decides the
 * conflict atomically. A SELECT-then-INSERT would race with a redelivery
 * arriving on another connection.
 */
export async function recordDelivery(db: Queryable, ref: DeliveryRef): Promise<boolean> {
  const result = await db.query(
    `INSERT INTO webhook_deliveries (delivery_id, event, action)
     VALUES ($1, $2, $3)
     ON CONFLICT (delivery_id) DO NOTHING`,
    [ref.deliveryId, ref.event, ref.action],
  );

  return result.rowCount === 1;
}

/** Upserts, because a delivery we rolled back has no row left to update. */
export async function markDelivery(
  db: Queryable,
  ref: DeliveryRef,
  status: DeliveryStatus,
  error: string | null = null,
): Promise<void> {
  await db.query(
    `INSERT INTO webhook_deliveries (delivery_id, event, action, status, processed_at, error)
     VALUES ($1, $2, $3, $4, now(), $5)
     ON CONFLICT (delivery_id) DO UPDATE
        SET status = EXCLUDED.status,
            processed_at = now(),
            error = EXCLUDED.error`,
    [ref.deliveryId, ref.event, ref.action, status, error],
  );
}

export async function upsertRepository(
  db: Queryable,
  owner: string,
  name: string,
  installationId: number | null,
): Promise<string> {
  const result = await db.query(
    `INSERT INTO repositories (owner, name, installation_id)
     VALUES ($1, $2, $3)
     ON CONFLICT (owner, name) DO UPDATE
        SET installation_id = COALESCE(EXCLUDED.installation_id, repositories.installation_id)
     RETURNING id`,
    [owner, name, installationId],
  );

  const row = result.rows[0] as { id: string | number } | undefined;

  if (!row) {
    throw new Error('repository upsert returned no row');
  }

  return String(row.id);
}

/**
 * Mirrors the issue. Returns false when the payload is older than what we
 * already hold.
 *
 * Deliveries are not ordered. A retry of an `opened` event can land after the
 * `edited` that followed it, and without the guard the retry would quietly
 * overwrite the newer title and body with stale text.
 */
export async function upsertIssue(
  db: Queryable,
  repositoryId: string,
  event: IssuesEvent,
): Promise<boolean> {
  const { issue } = event;

  const result = await db.query(
    `INSERT INTO issues (repository_id, issue_number, github_node_id, title, body,
                         author, state, labels, github_created_at, github_updated_at)
     VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
     ON CONFLICT (repository_id, issue_number) DO UPDATE
        SET github_node_id    = EXCLUDED.github_node_id,
            title             = EXCLUDED.title,
            body              = EXCLUDED.body,
            author            = EXCLUDED.author,
            state             = EXCLUDED.state,
            labels            = EXCLUDED.labels,
            github_created_at = EXCLUDED.github_created_at,
            github_updated_at = EXCLUDED.github_updated_at,
            ingested_at       = now()
      WHERE issues.github_updated_at IS NULL
         OR EXCLUDED.github_updated_at >= issues.github_updated_at
     RETURNING id`,
    [
      repositoryId,
      issue.number,
      issue.node_id,
      issue.title,
      issue.body ?? null,
      issue.user?.login ?? null,
      issue.state,
      issue.labels.map((label) => label.name),
      issue.created_at,
      issue.updated_at,
    ],
  );

  return result.rows.length === 1;
}

/**
 * Advances the reconciliation cursor.
 *
 * Webhooks are an optimisation, not the source of truth. This column records
 * how far we are certain the mirror is current, so a later read can ask GitHub
 * for everything updated since and backfill whatever a failed delivery missed.
 * GREATEST keeps an out-of-order delivery from winding it backwards.
 */
export async function advanceSyncCursor(
  db: Queryable,
  repositoryId: string,
  updatedAt: string,
): Promise<void> {
  await db.query(
    `UPDATE repositories
        SET issues_synced_until = GREATEST(
              COALESCE(issues_synced_until, to_timestamp(0)), $2::timestamptz)
      WHERE id = $1`,
    [repositoryId, updatedAt],
  );
}
