import request from 'supertest';
import { describe, expect, it } from 'vitest';

import { createApp } from '../src/app.js';
import { FakeDatabase } from './fakes.js';

describe('GET /healthz', () => {
  it('reports ok', async () => {
    const response = await request(createApp({ db: new FakeDatabase(), githubWebhookSecret: 'f'.repeat(64) })).get('/healthz');

    expect(response.status).toBe(200);
    expect(response.body).toEqual({ status: 'ok', service: 'gateway' });
  });
});

describe('unknown routes', () => {
  it('404s rather than leaking a stack trace', async () => {
    const response = await request(createApp({ db: new FakeDatabase(), githubWebhookSecret: 'f'.repeat(64) })).get('/nope');

    expect(response.status).toBe(404);
  });
});
