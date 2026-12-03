/**
 * GitHub webhook signature verification.
 *
 * GitHub HMACs the raw request body with the webhook secret and sends the
 * digest in X-Hub-Signature-256 as `sha256=<hex>`. We recompute it and
 * compare. Three details carry the security:
 *
 * 1. The signature covers the exact bytes GitHub sent. Parsing JSON and
 *    re-serialising it changes whitespace, escaping and key order, so the body
 *    must be verified before any parser touches it. That is why the webhook
 *    route registers a raw-body parser ahead of the app's express.json().
 * 2. The comparison is constant-time. A plain `===` on strings exits at the
 *    first differing byte, and the timing difference leaks how much of a
 *    guessed signature was right — enough to forge one byte at a time.
 * 3. timingSafeEqual throws when the buffers differ in length, so length is
 *    checked first. A length mismatch is a rejection, not an exception.
 */
import { createHmac, timingSafeEqual } from 'node:crypto';

export const SIGNATURE_HEADER = 'x-hub-signature-256';

/** The value GitHub puts in X-Hub-Signature-256 for this body and secret. */
export function sign(rawBody: Buffer, secret: string): string {
  return `sha256=${createHmac('sha256', secret).update(rawBody).digest('hex')}`;
}

export function verifySignature(
  rawBody: Buffer,
  signatureHeader: string | undefined,
  secret: string,
): boolean {
  if (!signatureHeader) {
    return false;
  }

  const received = Buffer.from(signatureHeader, 'utf8');
  const expected = Buffer.from(sign(rawBody, secret), 'utf8');

  if (received.length !== expected.length) {
    return false;
  }

  return timingSafeEqual(received, expected);
}
