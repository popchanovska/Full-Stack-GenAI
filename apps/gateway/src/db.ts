/**
 * Postgres access for the gateway.
 *
 * The gateway and the AI service share one database. The AI service owns the
 * migrations (it applies them at startup); the gateway only reads and writes
 * rows.
 *
 * Note on ids: the tables use `bigserial`, and node-postgres returns int8 as a
 * string rather than silently losing precision past 2^53. Ids are therefore
 * strings here, which is fine — they only ever travel back into queries as
 * parameters.
 */
import pg from 'pg';

const { Pool } = pg;

export interface QueryResultLike<R = Record<string, unknown>> {
  rows: R[];
  rowCount: number | null;
}

/**
 * The slice of a pg client the webhook code actually uses. Narrow on purpose:
 * unit tests substitute a fake and need no database.
 */
export interface Queryable {
  query(text: string, values?: unknown[]): Promise<QueryResultLike>;
}

export interface PooledClient extends Queryable {
  release(): void;
}

/**
 * A pool: single statements go through `query`, multi-statement work through a
 * client checked out with `connect` so BEGIN/COMMIT stay on one connection.
 */
export interface Database extends Queryable {
  connect(): Promise<PooledClient>;
}

export function createPool(databaseUrl: string): pg.Pool {
  const pool = new Pool({
    connectionString: databaseUrl,
    // Render free instances are 0.1 CPU and Neon's free tier caps connections.
    // A large pool would buy no throughput and risks exhausting the server's
    // slots when both services are awake.
    max: 5,
    idleTimeoutMillis: 30_000,
    connectionTimeoutMillis: 5_000,
  });

  // An idle client erroring out — Neon dropping a connection, say — emits on
  // the pool. With no listener node treats it as unhandled and kills the
  // process.
  pool.on('error', (error: Error) => {
    console.error(
      JSON.stringify({ level: 'error', msg: 'postgres pool error', error: error.message }),
    );
  });

  return pool;
}
