/**
 * Structured logging.
 *
 * One line of JSON per event, because Render's log viewer is the only
 * observability this project gets and grep over JSON beats grep over prose.
 *
 * Never log a request body and never log a signature: the body is untrusted
 * text, and logs get shipped somewhere eventually.
 */
export type LogFields = Record<string, unknown>;

export function log(fields: LogFields): void {
  console.log(JSON.stringify({ level: 'info', ...fields }));
}

export function logError(fields: LogFields): void {
  console.error(JSON.stringify({ level: 'error', ...fields }));
}
