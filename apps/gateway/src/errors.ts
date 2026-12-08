/**
 * The last middleware in the stack.
 *
 * Without it Express renders its own error page: an HTML document, with a
 * stack trace whenever NODE_ENV is not 'production'. Every client of this
 * service parses JSON, and a stack trace names our files and dependency
 * versions, so neither half of that default is acceptable.
 *
 * The most likely visitor is a body too large for express.raw's 1mb limit.
 * That one is worth being clear about: it is thrown by the body parser, which
 * runs *before* the webhook handler, so an oversized delivery never reaches
 * the code that records deliveries — and must not, because a body we refused
 * to read is a body whose signature we cannot verify. An attacker who could
 * get a row written by sending 2mb of noise would have a free write to our
 * tables.
 */
import type { NextFunction, Request, Response } from 'express';

import { logError } from './log.js';

interface HttpError extends Error {
  status?: number;
  statusCode?: number;
  /** body-parser's discriminator, e.g. 'entity.too.large'. */
  type?: string;
}

function statusOf(error: HttpError): number {
  const status = error.status ?? error.statusCode ?? 500;

  // A nonsense status would turn a bad request into a crash in res.status().
  return Number.isInteger(status) && status >= 400 && status <= 599 ? status : 500;
}

/**
 * Our own wording, not the thrown error's. Echoing a library's message would
 * couple the API's responses to a dependency's phrasing, and a 5xx message is
 * ours to keep private.
 */
function bodyFor(status: number): { error: string } {
  if (status === 413) {
    return { error: 'payload too large' };
  }

  if (status < 500) {
    return { error: 'invalid request' };
  }

  return { error: 'internal error' };
}

export function errorHandler(
  error: HttpError,
  req: Request,
  res: Response,
  next: NextFunction,
): void {
  const status = statusOf(error);

  logError({
    msg: 'request failed',
    method: req.method,
    path: req.path,
    status,
    // The delivery id makes a refused webhook findable in GitHub's Advanced
    // tab. It is a header on an unverified request, so it is attacker-chosen:
    // truncated, and never used as anything but a log field.
    delivery: req.get('x-github-delivery')?.slice(0, 64),
    type: error.type,
    error: error.message?.slice(0, 500),
  });

  if (res.headersSent) {
    // Too late to choose a status. Hand back to Express, which destroys the
    // socket rather than appending a second body to the one already sent.
    next(error);
    return;
  }

  res.status(status).json(bodyFor(status));
}
