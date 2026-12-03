import type { Database, PooledClient, QueryResultLike } from '../src/db.js';

export interface RecordedQuery {
  text: string;
  values: unknown[];
}

export interface FakeOptions {
  /** Behave as though GitHub had already sent this delivery id. */
  duplicateDelivery?: boolean;
  /** Behave as though the stored issue were newer than the payload. */
  staleIssue?: boolean;
  /** Throw from the issue upsert, to exercise the failure path. */
  failOnIssueUpsert?: boolean;
}

/**
 * An in-memory stand-in for the pool, answering by SQL shape. Enough to assert
 * what the handler does and in what order, with no database in the loop — the
 * real statements are covered by the integration test.
 */
export class FakeDatabase implements Database {
  readonly queries: RecordedQuery[] = [];
  released = 0;

  constructor(private readonly options: FakeOptions = {}) {}

  query(text: string, values: unknown[] = []): Promise<QueryResultLike> {
    this.queries.push({ text, values });

    if (text.includes('INSERT INTO webhook_deliveries') && text.includes('DO NOTHING')) {
      return Promise.resolve({ rows: [], rowCount: this.options.duplicateDelivery ? 0 : 1 });
    }

    if (text.includes('INSERT INTO repositories')) {
      return Promise.resolve({ rows: [{ id: '1' }], rowCount: 1 });
    }

    if (text.includes('INSERT INTO issues')) {
      if (this.options.failOnIssueUpsert) {
        return Promise.reject(new Error('relation "issues" is unavailable'));
      }

      return Promise.resolve(
        this.options.staleIssue ? { rows: [], rowCount: 0 } : { rows: [{ id: '7' }], rowCount: 1 },
      );
    }

    return Promise.resolve({ rows: [], rowCount: 0 });
  }

  connect(): Promise<PooledClient> {
    return Promise.resolve({
      query: (text: string, values?: unknown[]) => this.query(text, values),
      release: () => {
        this.released += 1;
      },
    });
  }

  /** Every statement that ran, trimmed to its first line. */
  get sql(): string[] {
    return this.queries.map((query) => query.text.trim().split('\n')[0]!.trim());
  }

  ran(fragment: string): boolean {
    return this.queries.some((query) => query.text.includes(fragment));
  }

  valuesFor(fragment: string): unknown[] | undefined {
    return this.queries.find((query) => query.text.includes(fragment))?.values;
  }

  lastValuesFor(fragment: string): unknown[] | undefined {
    return this.queries.findLast((query) => query.text.includes(fragment))?.values;
  }
}
