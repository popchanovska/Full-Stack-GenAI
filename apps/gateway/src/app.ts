import express, { type Express, type Request, type Response } from 'express';

import type { Database } from './db.js';
import { errorHandler } from './errors.js';
import { createWebhookRouter } from './github/webhook.js';

export interface AppDeps {
  db: Database;
  githubWebhookSecret: string;
}

/**
 * Builds the Express app without binding a port, so tests can exercise it
 * in-process. Dependencies are passed in rather than read from the
 * environment, which is what lets the webhook tests run without a database.
 */
export function createApp({ db, githubWebhookSecret }: AppDeps): Express {
  const app = express();

  // Don't advertise the framework.
  app.disable('x-powered-by');

  // Mounted ahead of express.json() deliberately: the webhook verifies an HMAC
  // over the raw bytes, and a JSON parser reaching the stream first would
  // leave only a re-serialised object, which hashes differently.
  app.use(createWebhookRouter({ db, secret: githubWebhookSecret }));

  app.use(express.json({ limit: '1mb' }));

  app.get('/healthz', (_req: Request, res: Response) => {
    res.json({ status: 'ok', service: 'gateway' });
  });

  // Last, so it sees what the routes and the body parsers above it throw.
  app.use(errorHandler);

  return app;
}
