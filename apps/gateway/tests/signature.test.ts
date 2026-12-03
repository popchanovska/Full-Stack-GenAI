import { describe, expect, it } from 'vitest';

import { sign, verifySignature } from '../src/github/signature.js';

const SECRET = 'f'.repeat(64);
const BODY = Buffer.from(JSON.stringify({ action: 'opened', issue: { number: 1 } }));

describe('sign', () => {
  it('reproduces the example from GitHub’s own documentation', () => {
    // Known-answer test. If this breaks, we have stopped agreeing with GitHub
    // about what a signature is — which no amount of self-consistent testing
    // would catch.
    const signature = sign(Buffer.from('Hello, World!'), "It's a Secret to Everybody");

    expect(signature).toBe(
      'sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17',
    );
  });
});

describe('verifySignature', () => {
  it('accepts a signature computed over the same bytes with the same secret', () => {
    expect(verifySignature(BODY, sign(BODY, SECRET), SECRET)).toBe(true);
  });

  it('rejects a body altered after signing', () => {
    const signature = sign(BODY, SECRET);
    const tampered = Buffer.from(JSON.stringify({ action: 'opened', issue: { number: 2 } }));

    expect(verifySignature(tampered, signature, SECRET)).toBe(false);
  });

  it('rejects a signature made with a different secret', () => {
    expect(verifySignature(BODY, sign(BODY, 'e'.repeat(64)), SECRET)).toBe(false);
  });

  it('rejects a missing header', () => {
    expect(verifySignature(BODY, undefined, SECRET)).toBe(false);
  });

  it('rejects an empty header', () => {
    expect(verifySignature(BODY, '', SECRET)).toBe(false);
  });

  it('rejects the bare digest without the sha256= prefix', () => {
    const digest = sign(BODY, SECRET).slice('sha256='.length);

    expect(verifySignature(BODY, digest, SECRET)).toBe(false);
  });

  it('rejects a truncated signature rather than throwing', () => {
    // timingSafeEqual throws on a length mismatch; the length guard turns that
    // into an ordinary rejection.
    expect(() => verifySignature(BODY, sign(BODY, SECRET).slice(0, 20), SECRET)).not.toThrow();
    expect(verifySignature(BODY, sign(BODY, SECRET).slice(0, 20), SECRET)).toBe(false);
  });

  it('rejects a signature of the right shape but wrong content', () => {
    const forged = `sha256=${'0'.repeat(64)}`;

    expect(verifySignature(BODY, forged, SECRET)).toBe(false);
  });

  it('is sensitive to whitespace, because the raw bytes are what is signed', () => {
    const signature = sign(BODY, SECRET);
    const reserialised = Buffer.from(JSON.stringify(JSON.parse(BODY.toString()), null, 2));

    expect(verifySignature(reserialised, signature, SECRET)).toBe(false);
  });
});
