import request from 'supertest';
import { describe, expect, it } from 'vitest';

import { createApp } from '../src/app.js';
import { sign } from '../src/github/signature.js';
import { WEBHOOK_PATH } from '../src/github/webhook.js';
import { FakeDatabase, type FakeOptions } from './fakes.js';

const SECRET = 'f'.repeat(64);

function issuesPayload(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    action: 'opened',
    issue: {
      number: 42,
      node_id: 'I_kwDOL1234',
      title: 'Dependency override is not applied in tests',
      body: 'Calling app.dependency_overrides in a fixture has no effect.',
      user: { login: 'octocat' },
      state: 'open',
      labels: [{ name: 'question' }, { name: 'bug' }],
      created_at: '2026-12-03T10:00:00Z',
      updated_at: '2026-12-03T10:05:00Z',
    },
    repository: { name: 'triagebot-demo', owner: { login: 'popchanovska' } },
    installation: { id: 12345678 },
    ...overrides,
  };
}

interface PostOptions {
  secret?: string;
  delivery?: string;
  event?: string;
  /** null omits the header entirely. */
  signature?: string | null;
}

function post(db: FakeDatabase, body: unknown, options: PostOptions = {}) {
  const { secret = SECRET, delivery = 'delivery-1', event = 'issues' } = options;
  const raw = typeof body === 'string' ? body : JSON.stringify(body);

  const pending = request(createApp({ db, githubWebhookSecret: SECRET }))
    .post(WEBHOOK_PATH)
    .set('content-type', 'application/json');

  if (delivery) {
    pending.set('x-github-delivery', delivery);
  }

  if (event) {
    pending.set('x-github-event', event);
  }

  const signature = options.signature === undefined ? sign(Buffer.from(raw), secret) : options.signature;

  if (signature !== null) {
    pending.set('x-hub-signature-256', signature);
  }

  return pending.send(raw);
}

function fake(options: FakeOptions = {}): FakeDatabase {
  return new FakeDatabase(options);
}

describe('signature enforcement', () => {
  it('rejects a body altered in flight and writes nothing', async () => {
    const db = fake();
    const signature = sign(Buffer.from(JSON.stringify(issuesPayload())), SECRET);

    const response = await post(db, issuesPayload({ action: 'closed' }), { signature });

    expect(response.status).toBe(401);
    expect(db.queries).toHaveLength(0);
  });

  it('rejects a signature made with the wrong secret and writes nothing', async () => {
    const db = fake();

    const response = await post(db, issuesPayload(), { secret: 'e'.repeat(64) });

    expect(response.status).toBe(401);
    expect(db.queries).toHaveLength(0);
  });

  it('rejects a request with no signature header and writes nothing', async () => {
    const db = fake();

    const response = await post(db, issuesPayload(), { signature: null });

    expect(response.status).toBe(401);
    // The endpoint is public. If an unsigned request could record a delivery,
    // anyone who found the URL could fill webhook_deliveries.
    expect(db.queries).toHaveLength(0);
  });
});

describe('delivery headers', () => {
  it('rejects a signed request with no delivery id', async () => {
    const db = fake();

    const response = await post(db, issuesPayload(), { delivery: '' });

    expect(response.status).toBe(400);
    expect(db.queries).toHaveLength(0);
  });
});

describe('events we do not act on', () => {
  it('records and ignores the ping sent when the webhook is created', async () => {
    const db = fake();

    const response = await post(db, { zen: 'Design for failure.' }, { event: 'ping' });

    expect(response.status).toBe(204);
    expect(db.ran('INSERT INTO webhook_deliveries')).toBe(true);
    expect(db.ran('INSERT INTO issues')).toBe(false);
    expect(db.valuesFor('INSERT INTO webhook_deliveries')).toContain('ignored');
  });

  it('records and ignores the installation event', async () => {
    const db = fake();

    const response = await post(db, { action: 'created' }, { event: 'installation' });

    expect(response.status).toBe(204);
    expect(db.ran('INSERT INTO issues')).toBe(false);
  });

  it('records and ignores an issues action outside the handled set', async () => {
    const db = fake();

    const response = await post(db, issuesPayload({ action: 'assigned' }));

    expect(response.status).toBe(204);
    expect(db.ran('INSERT INTO issues')).toBe(false);
    expect(db.valuesFor('INSERT INTO webhook_deliveries')).toContain('assigned');
  });
});

describe('payload validation', () => {
  it('rejects a body that is not json', async () => {
    const db = fake();

    const response = await post(db, 'not json at all');

    expect(response.status).toBe(400);
    expect(db.ran('INSERT INTO issues')).toBe(false);
    expect(db.valuesFor('INSERT INTO webhook_deliveries')).toContain('failed');
  });

  it('rejects a payload missing a field we store', async () => {
    const db = fake();
    const payload = issuesPayload();
    delete (payload.issue as Record<string, unknown>).node_id;

    const response = await post(db, payload);

    expect(response.status).toBe(400);
    expect(db.ran('INSERT INTO issues')).toBe(false);
  });

  it('reports field paths, never field values', async () => {
    const db = fake();
    const payload = issuesPayload();
    (payload.issue as Record<string, unknown>).number = 'forty-two';

    await post(db, payload);

    const recorded = JSON.stringify(db.valuesFor('INSERT INTO webhook_deliveries'));

    expect(recorded).toContain('issue.number');
    expect(recorded).not.toContain('forty-two');
  });
});

describe('storing an issue', () => {
  it('stores it and reports 202', async () => {
    const db = fake();

    const response = await post(db, issuesPayload());

    expect(response.status).toBe(202);
    expect(db.ran('INSERT INTO issues')).toBe(true);
    expect(db.sql).toContain('BEGIN');
    expect(db.sql).toContain('COMMIT');
  });

  it('passes the issue through as query parameters, never as sql text', async () => {
    const db = fake();

    await post(db, issuesPayload());

    const values = db.valuesFor('INSERT INTO issues');

    expect(values).toContain('Dependency override is not applied in tests');
    expect(values).toContain('octocat');
    // Labels arrive as objects and are flattened to the text[] column.
    expect(values).toContainEqual(['question', 'bug']);
  });

  it('records the installation id on the repository', async () => {
    const db = fake();

    await post(db, issuesPayload());

    expect(db.valuesFor('INSERT INTO repositories')).toEqual([
      'popchanovska',
      'triagebot-demo',
      12345678,
    ]);
  });

  it('stores a null body rather than the string "null"', async () => {
    const db = fake();
    const payload = issuesPayload();
    (payload.issue as Record<string, unknown>).body = null;

    await post(db, payload);

    expect(db.valuesFor('INSERT INTO issues')).toContain(null);
  });

  it('advances the reconciliation cursor', async () => {
    const db = fake();

    await post(db, issuesPayload());

    expect(db.ran('issues_synced_until')).toBe(true);
  });

  it('returns the client to the pool', async () => {
    const db = fake();

    await post(db, issuesPayload());

    expect(db.released).toBe(1);
  });
});

describe('idempotency', () => {
  it('ignores a delivery id GitHub has sent before', async () => {
    const db = fake({ duplicateDelivery: true });

    const response = await post(db, issuesPayload());

    expect(response.status).toBe(204);
    expect(db.ran('INSERT INTO issues')).toBe(false);
    expect(db.sql).toContain('ROLLBACK');
  });

  it('skips a payload older than what is already stored', async () => {
    const db = fake({ staleIssue: true });

    const response = await post(db, issuesPayload());

    expect(response.status).toBe(204);
    expect(db.ran('issues_synced_until')).toBe(false);
  });
});

describe('failures', () => {
  it('rolls back, records the failure and asks GitHub to retry', async () => {
    const db = fake({ failOnIssueUpsert: true });

    const response = await post(db, issuesPayload());

    expect(response.status).toBe(500);
    expect(db.sql).toContain('ROLLBACK');
    // The last statement, not the first: the delivery was recorded inside the
    // transaction and then marked failed on the pool after the rollback.
    expect(db.lastValuesFor('INSERT INTO webhook_deliveries')).toContain('failed');
    expect(db.released).toBe(1);
  });
});

describe('the rest of the app', () => {
  it('still parses json on other routes despite the raw webhook parser', async () => {
    const db = fake();

    const response = await request(createApp({ db, githubWebhookSecret: SECRET })).get('/healthz');

    expect(response.status).toBe(200);
    expect(response.body).toEqual({ status: 'ok', service: 'gateway' });
  });
});
