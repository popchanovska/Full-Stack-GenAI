import { describe, expect, it } from 'vitest';

import { loadConfig } from '../src/config.js';

const valid = {
  TRIAGEBOT_DATABASE_URL: 'postgresql://triagebot:triagebot@localhost:5433/triagebot',
  TRIAGEBOT_GITHUB_WEBHOOK_SECRET: 'f'.repeat(64),
} satisfies NodeJS.ProcessEnv;

describe('loadConfig', () => {
  it('defaults the port to 3000', () => {
    expect(loadConfig(valid).port).toBe(3000);
  });

  it('coerces TRIAGEBOT_GATEWAY_PORT from its string environment value', () => {
    expect(loadConfig({ ...valid, TRIAGEBOT_GATEWAY_PORT: '8080' }).port).toBe(8080);
  });

  it('rejects a port that is not a port', () => {
    expect(() => loadConfig({ ...valid, TRIAGEBOT_GATEWAY_PORT: '70000' })).toThrow(/TRIAGEBOT_GATEWAY_PORT/);
  });

  it('refuses to start without a webhook secret', () => {
    const { TRIAGEBOT_GITHUB_WEBHOOK_SECRET: _omitted, ...withoutSecret } = valid;

    expect(() => loadConfig(withoutSecret)).toThrow(/TRIAGEBOT_GITHUB_WEBHOOK_SECRET/);
  });

  it('refuses to start without a database url', () => {
    const { TRIAGEBOT_DATABASE_URL: _omitted, ...withoutDatabase } = valid;

    expect(() => loadConfig(withoutDatabase)).toThrow(/TRIAGEBOT_DATABASE_URL/);
  });

  it('names the offending variable without quoting its value', () => {
    // This message is logged. A config error must never be the thing that
    // prints the webhook secret to stdout.
    let message = '';

    try {
      loadConfig({ ...valid, TRIAGEBOT_GATEWAY_PORT: 'not-a-number' });
    } catch (error) {
      message = (error as Error).message;
    }

    expect(message).toContain('TRIAGEBOT_GATEWAY_PORT');
    expect(message).not.toContain(valid.TRIAGEBOT_GITHUB_WEBHOOK_SECRET);
  });
});
