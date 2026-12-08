import { describe, expect, it } from 'vitest';

import { requireTestDatabase } from './testDatabase.js';

describe('requireTestDatabase', () => {
  it.each([
    'postgresql://u:p@localhost:5433/triagebot_test',
    'postgres://u:p@host/triagebot_test',
  ])('accepts a test database: %s', (url) => {
    expect(requireTestDatabase(url)).toBe('triagebot_test');
  });

  it.each([
    'postgresql://u:p@localhost:5433/triagebot',
    'postgresql://u:p@localhost:5432/resumedb',
    'postgresql://u:p@localhost/postgres',
  ])('refuses anything else: %s', (url) => {
    expect(() => requireTestDatabase(url)).toThrow(/TRUNCATE/);
  });

  it('names the database it refused', () => {
    expect(() => requireTestDatabase('postgresql://u:p@localhost/resumedb')).toThrow(/resumedb/);
  });
});
