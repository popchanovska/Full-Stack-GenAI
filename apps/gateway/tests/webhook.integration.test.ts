/**
 * Drives the webhook endpoint against a live Postgres.
 *
 * Skipped unless TRIAGEBOT_TEST_DATABASE_URL points at a database with the
 * migrations applied. The unit tests prove the handler issues the right
 * statements; only this one proves the statements do what the comments above
 * them claim — that the delivery primary key really collapses a redelivery,
 * and that the updated_at guard really refuses stale data.
 */
import type { Express } from 'express';
import type pg from 'pg';
import request from 'supertest';
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';

import { createApp } from '../src/app.js';
import { createPool } from '../src/db.js';
import { sign } from '../src/github/signature.js';
import { WEBHOOK_PATH } from '../src/github/webhook.js';
import { requireTestDatabase } from './testDatabase.js';

const DATABASE_URL = process.env.TRIAGEBOT_TEST_DATABASE_URL ?? '';
const SECRET = 'f'.repeat(64);

interface IssueOverrides {
  action?: string;
  title?: string;
  updatedAt?: string;
}

function issuesPayload({
  action = 'opened',
  title = 'Dependency override is not applied in tests',
  updatedAt = '2026-12-03T10:05:00Z',
}: IssueOverrides = {}): Record<string, unknown> {
  return {
    action,
    issue: {
      number: 42,
      node_id: 'I_kwDOL1234',
      title,
      body: 'Calling app.dependency_overrides in a fixture has no effect.',
      user: { login: 'octocat' },
      state: 'open',
      labels: [{ name: 'question' }],
      created_at: '2026-12-03T10:00:00Z',
      updated_at: updatedAt,
    },
    repository: { name: 'triagebot-demo', owner: { login: 'popchanovska' } },
    installation: { id: 12345678 },
  };
}

describe.skipIf(!DATABASE_URL)('webhook against a live database', () => {
  let pool: pg.Pool;
  let app: Express;

  function post(payload: Record<string, unknown>, delivery: string) {
    const raw = JSON.stringify(payload);

    return request(app)
      .post(WEBHOOK_PATH)
      .set('content-type', 'application/json')
      .set('x-github-delivery', delivery)
      .set('x-github-event', 'issues')
      .set('x-hub-signature-256', sign(Buffer.from(raw), SECRET))
      .send(raw);
  }

  beforeAll(() => {
    // Throws rather than skips: a misconfigured URL should be loud, because
    // the next statement in this file truncates every table it finds.
    requireTestDatabase(DATABASE_URL);

    pool = createPool(DATABASE_URL);
    app = createApp({ db: pool, githubWebhookSecret: SECRET });
  });

  afterAll(async () => {
    await pool.end();
  });

  beforeEach(async () => {
    await pool.query(
      'TRUNCATE issues, repositories, webhook_deliveries, chunks, triage_runs RESTART IDENTITY CASCADE',
    );
  });

  it('stores the issue, the repository and the delivery', async () => {
    const response = await post(issuesPayload(), 'delivery-1');

    expect(response.status).toBe(202);

    const issues = await pool.query(
      'SELECT issue_number, title, author, state, labels FROM issues',
    );

    expect(issues.rows).toEqual([
      {
        issue_number: 42,
        title: 'Dependency override is not applied in tests',
        author: 'octocat',
        state: 'open',
        labels: ['question'],
      },
    ]);

    const repositories = await pool.query(
      'SELECT owner, name, installation_id, issues_synced_until FROM repositories',
    );

    expect(repositories.rows[0]).toMatchObject({
      owner: 'popchanovska',
      name: 'triagebot-demo',
      installation_id: '12345678',
    });
    expect(repositories.rows[0].issues_synced_until).toEqual(new Date('2026-12-03T10:05:00Z'));

    const deliveries = await pool.query('SELECT delivery_id, event, action, status FROM webhook_deliveries');

    expect(deliveries.rows).toEqual([
      { delivery_id: 'delivery-1', event: 'issues', action: 'opened', status: 'processed' },
    ]);
  });

  it('collapses a redelivery of the same delivery id', async () => {
    expect((await post(issuesPayload(), 'delivery-1')).status).toBe(202);
    expect((await post(issuesPayload(), 'delivery-1')).status).toBe(204);

    const issues = await pool.query('SELECT count(*)::int AS n FROM issues');
    const deliveries = await pool.query('SELECT count(*)::int AS n FROM webhook_deliveries');

    expect(issues.rows[0].n).toBe(1);
    expect(deliveries.rows[0].n).toBe(1);
  });

  it('applies a newer edit to an issue it already holds', async () => {
    await post(issuesPayload(), 'delivery-1');
    await post(
      issuesPayload({
        action: 'edited',
        title: 'Dependency override is not applied in async tests',
        updatedAt: '2026-12-03T11:00:00Z',
      }),
      'delivery-2',
    );

    const issues = await pool.query('SELECT title FROM issues');

    expect(issues.rows[0].title).toBe('Dependency override is not applied in async tests');
  });

  it('refuses to let a late retry overwrite newer state', async () => {
    // The edit arrives, then GitHub retries the original `opened` delivery.
    // Without the updated_at guard the retry would restore the stale title.
    await post(
      issuesPayload({
        action: 'edited',
        title: 'Dependency override is not applied in async tests',
        updatedAt: '2026-12-03T11:00:00Z',
      }),
      'delivery-2',
    );

    const response = await post(issuesPayload(), 'delivery-1-retry');

    expect(response.status).toBe(204);

    const issues = await pool.query('SELECT title FROM issues');
    const repositories = await pool.query('SELECT issues_synced_until FROM repositories');

    expect(issues.rows[0].title).toBe('Dependency override is not applied in async tests');
    // The cursor must not wind backwards either.
    expect(repositories.rows[0].issues_synced_until).toEqual(new Date('2026-12-03T11:00:00Z'));
  });

  it('writes nothing at all for an unsigned request', async () => {
    const raw = JSON.stringify(issuesPayload());

    const response = await request(app)
      .post(WEBHOOK_PATH)
      .set('content-type', 'application/json')
      .set('x-github-delivery', 'delivery-unsigned')
      .set('x-github-event', 'issues')
      .send(raw);

    expect(response.status).toBe(401);

    const deliveries = await pool.query('SELECT count(*)::int AS n FROM webhook_deliveries');
    const issues = await pool.query('SELECT count(*)::int AS n FROM issues');

    expect(deliveries.rows[0].n).toBe(0);
    expect(issues.rows[0].n).toBe(0);
  });
});
