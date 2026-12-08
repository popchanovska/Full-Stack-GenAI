/**
 * The guard that keeps an integration run from truncating a real database.
 *
 * The integration tests TRUNCATE every table between cases, so pointing them
 * at the database Compose is already running silently destroys whatever has
 * been ingested into it. Mirrors require_test_database in
 * apps/ai/tests/conftest.py — the two suites share a database, so they have to
 * agree on which one is disposable.
 */
export const TEST_DATABASE_SUFFIX = '_test';

export function requireTestDatabase(url: string): string {
  // A bare name is not a URL, so parse against a base and read the path.
  const name = new URL(url.replace(/^postgres(ql)?:/, 'http:')).pathname.replace(/^\//, '');

  if (!name.endsWith(TEST_DATABASE_SUFFIX)) {
    throw new Error(
      `TRIAGEBOT_TEST_DATABASE_URL points at the database "${name}". These tests ` +
        `TRUNCATE every table, so they only run against a database whose name ends in ` +
        `"${TEST_DATABASE_SUFFIX}". Use ${name}${TEST_DATABASE_SUFFIX} instead — the ai ` +
        `service's pytest run creates it and applies the migrations.`,
    );
  }

  return name;
}
