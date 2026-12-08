import { describe, expect, it } from 'vitest';

import { envFilePath } from '../src/envFile.js';

describe('envFilePath', () => {
  it('resolves to the repository root from a module in src/', () => {
    expect(envFilePath('file:///home/dev/triagebot/apps/gateway/src/index.js')).toBe(
      '/home/dev/triagebot/.env',
    );
  });

  it('decodes a percent-encoded path', () => {
    // The regression: a file URL encodes the space, and `.pathname` hands back
    // `/Users/dev/My%20Code/.env`, which no filesystem has.
    expect(envFilePath('file:///Users/dev/My%20Code/apps/gateway/src/index.js')).toBe(
      '/Users/dev/My Code/.env',
    );
  });

  it('decodes non-ascii path segments', () => {
    expect(envFilePath('file:///Users/dev/Caf%C3%A9/apps/gateway/src/index.js')).toBe(
      '/Users/dev/Café/.env',
    );
  });
});
