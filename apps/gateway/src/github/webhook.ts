/**
 * The GitHub webhook endpoint.
 *
 * Order of operations is the security design:
 *
 *   verify signature -> read headers -> parse -> validate -> store
 *
 * Nothing before a valid signature touches the database. The endpoint is
 * public and its URL is discoverable, so an unauthenticated request must not
 * be able to put a single row in our tables.
 */
import express, { type Request, type Response, type Router } from 'express';

import type { Database, PooledClient } from '../db.js';
import { HANDLED_ACTIONS, issuesEventSchema } from './events.js';
import { SIGNATURE_HEADER, verifySignature } from './signature.js';
import {
  advanceSyncCursor,
  type DeliveryRef,
  markDelivery,
  recordDelivery,
  upsertIssue,
  upsertRepository,
} from './store.js';

export const WEBHOOK_PATH = '/webhooks/github';

const DELIVERY_HEADER = 'x-github-delivery';
const EVENT_HEADER = 'x-github-event';

/** Postgres error text can be long; the column is for humans, not for dumps. */
const MAX_ERROR_LENGTH = 500;

export interface WebhookDeps {
  db: Database;
  secret: string;
}

function log(fields: Record<string, unknown>): void {
  // Never the body, never the signature. The body is untrusted text and logs
  // get shipped somewhere eventually.
  console.log(JSON.stringify({ level: 'info', ...fields }));
}

export function createWebhookRouter({ db, secret }: WebhookDeps): Router {
  const router = express.Router();

  router.post(
    WEBHOOK_PATH,
    // Raw, not JSON. The HMAC covers the exact bytes GitHub sent, and
    // re-serialising parsed JSON would not reproduce them. Registered only for
    // this path, and mounted ahead of the app's express.json().
    express.raw({ type: '*/*', limit: '1mb' }),
    async (req: Request, res: Response): Promise<void> => {
      const rawBody = Buffer.isBuffer(req.body) ? req.body : Buffer.alloc(0);

      if (!verifySignature(rawBody, req.get(SIGNATURE_HEADER), secret)) {
        log({ msg: 'webhook rejected', reason: 'signature' });
        res.status(401).json({ error: 'invalid signature' });
        return;
      }

      const deliveryId = req.get(DELIVERY_HEADER);
      const event = req.get(EVENT_HEADER);

      if (!deliveryId || !event) {
        log({ msg: 'webhook rejected', reason: 'missing delivery headers' });
        res.status(400).json({ error: 'missing delivery headers' });
        return;
      }

      const ref: DeliveryRef = { deliveryId, event, action: null };

      // `ping` on webhook creation, `installation` on install, and anything
      // else we did not subscribe to. Recorded so the log shows it arrived.
      if (event !== 'issues') {
        await markDelivery(db, ref, 'ignored');
        log({ msg: 'webhook ignored', delivery: deliveryId, event });
        res.status(204).end();
        return;
      }

      let parsed: unknown;

      try {
        parsed = JSON.parse(rawBody.toString('utf8'));
      } catch {
        await markDelivery(db, ref, 'failed', 'body is not valid json');
        res.status(400).json({ error: 'invalid payload' });
        return;
      }

      const result = issuesEventSchema.safeParse(parsed);

      if (!result.success) {
        // Field paths, not field values: the payload is untrusted.
        const problems = result.error.issues
          .map((issue) => issue.path.join('.'))
          .join(', ')
          .slice(0, MAX_ERROR_LENGTH);

        await markDelivery(db, ref, 'failed', `payload did not validate: ${problems}`);
        log({ msg: 'webhook rejected', delivery: deliveryId, reason: 'schema', problems });
        res.status(400).json({ error: 'invalid payload' });
        return;
      }

      const issuesEvent = result.data;
      ref.action = issuesEvent.action;

      if (!HANDLED_ACTIONS.has(issuesEvent.action)) {
        await markDelivery(db, ref, 'ignored');
        log({ msg: 'webhook ignored', delivery: deliveryId, event, action: issuesEvent.action });
        res.status(204).end();
        return;
      }

      let client: PooledClient | undefined;

      try {
        client = await db.connect();
        await client.query('BEGIN');

        if (!(await recordDelivery(client, ref))) {
          // GitHub has sent this delivery before. Redeliveries are routine —
          // the Advanced tab has a button for them — so this is an expected
          // path, not an error.
          await client.query('ROLLBACK');
          log({ msg: 'webhook replayed', delivery: deliveryId });
          res.status(204).end();
          return;
        }

        const { issue, repository, installation } = issuesEvent;
        const repositoryId = await upsertRepository(
          client,
          repository.owner.login,
          repository.name,
          installation?.id ?? null,
        );

        const stored = await upsertIssue(client, repositoryId, issuesEvent);

        if (stored) {
          await advanceSyncCursor(client, repositoryId, issue.updated_at);
        }

        await markDelivery(client, ref, stored ? 'processed' : 'ignored');
        await client.query('COMMIT');

        log({
          msg: stored ? 'issue stored' : 'issue skipped as stale',
          delivery: deliveryId,
          action: issuesEvent.action,
          repository: `${repository.owner.login}/${repository.name}`,
          issue: issue.number,
        });

        res.status(stored ? 202 : 204).end();
      } catch (error) {
        if (client) {
          await client.query('ROLLBACK').catch(() => undefined);
        }

        const message = (error instanceof Error ? error.message : String(error)).slice(
          0,
          MAX_ERROR_LENGTH,
        );

        // On the pool, not the rolled-back transaction, or the record of the
        // failure would roll back with it.
        await markDelivery(db, ref, 'failed', message).catch(() => undefined);

        log({ msg: 'webhook failed', delivery: deliveryId, error: message });

        // 500 so GitHub retries: the failure is ours, and the payload was fine.
        res.status(500).json({ error: 'internal error' });
      } finally {
        client?.release();
      }
    },
  );

  return router;
}
