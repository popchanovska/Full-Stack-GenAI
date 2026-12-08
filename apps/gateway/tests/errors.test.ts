/**
 * What happens when something throws past a route handler.
 *
 * The interesting case is a body larger than express.raw's limit: the body
 * parser rejects it before the webhook handler runs, so the assertion worth
 * making is not just about the response shape but about the database staying
 * untouched.
 */
import express from 'express';
import request from 'supertest';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { createApp } from '../src/app.js';
import { errorHandler } from '../src/errors.js';
import { sign } from '../src/github/signature.js';
import { WEBHOOK_PATH } from '../src/github/webhook.js';
import { FakeDatabase } from './fakes.js';

const SECRET = 'a'.repeat(64);

describe('a body over the limit', () => {
  let db: FakeDatabase;

  beforeEach(() => {
    db = new FakeDatabase();
    // The handler logs the refusal; the assertions are about the response.
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  async function postOversized() {
    // 2 MB against express.raw's 1mb, with a signature that would otherwise
    // verify — so the only reason this fails is the size.
    const raw = Buffer.alloc(2 * 1024 * 1024, 'x');

    return request(createApp({ db, githubWebhookSecret: SECRET }))
      .post(WEBHOOK_PATH)
      .set('content-type', 'application/json')
      .set('x-github-delivery', 'delivery-oversized')
      .set('x-github-event', 'issues')
      .set('x-hub-signature-256', sign(raw, SECRET))
      .send(raw);
  }

  it('answers 413 in json, not an html error page', async () => {
    const response = await postOversized();

    expect(response.status).toBe(413);
    expect(response.headers['content-type']).toMatch(/application\/json/);
    expect(response.body).toEqual({ error: 'payload too large' });
  });

  it('writes nothing to the database', async () => {
    await postOversized();

    // A body we refused to read is a body whose HMAC we never checked, so it
    // must not be able to leave a trace in our tables.
    expect(db.queries).toEqual([]);
  });

  it('logs the delivery id so the refusal is findable in github', async () => {
    const logged = vi.mocked(console.error);

    await postOversized();

    const fields = JSON.parse(logged.mock.calls.at(-1)![0] as string) as Record<string, unknown>;

    expect(fields).toMatchObject({
      level: 'error',
      msg: 'request failed',
      status: 413,
      delivery: 'delivery-oversized',
      path: WEBHOOK_PATH,
    });
  });
});

describe('errorHandler', () => {
  beforeEach(() => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  function appThrowing(error: unknown) {
    const app = express();

    app.get('/boom', () => {
      throw error;
    });
    app.use(errorHandler);

    return app;
  }

  it('turns an unexpected throw into 500 without leaking the message', async () => {
    const app = appThrowing(new Error('DATABASE_URL=postgres://u:p@host/db'));
    const response = await request(app).get('/boom');

    expect(response.status).toBe(500);
    expect(response.body).toEqual({ error: 'internal error' });
    expect(response.text).not.toContain('postgres://');
  });

  it('keeps a 4xx status but not its wording', async () => {
    const error = Object.assign(new Error('unsupported charset "UTF-9"'), { status: 415 });
    const response = await request(appThrowing(error)).get('/boom');

    expect(response.status).toBe(415);
    expect(response.body).toEqual({ error: 'invalid request' });
  });

  it.each([0, 200, 302, 600, Number.NaN, 'teapot'])(
    'falls back to 500 for the implausible status %s',
    async (status) => {
      const app = appThrowing(Object.assign(new Error('odd'), { status }));
      const response = await request(app).get('/boom');

      expect(response.status).toBe(500);
    },
  );
});
