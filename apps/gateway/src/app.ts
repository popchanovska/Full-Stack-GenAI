import express, { type Express, type Request, type Response } from 'express';

/**
 * Builds the Express app without binding a port, so tests can exercise it
 * in-process.
 */
export function createApp(): Express {
  const app = express();

  // Don't advertise the framework.
  app.disable('x-powered-by');

  // The GitHub webhook on day 2 needs the raw body to verify its HMAC
  // signature, so it will register its own body parser before this one.
  app.use(express.json({ limit: '1mb' }));

  app.get('/healthz', (_req: Request, res: Response) => {
    res.json({ status: 'ok', service: 'gateway' });
  });

  return app;
}
