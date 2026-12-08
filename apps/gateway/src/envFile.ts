/**
 * Where the repository-root .env lives, relative to a module in src/.
 *
 * Split out of index.ts only so it can be tested: index.ts opens a pool and
 * binds a port the moment it is imported.
 */
import { fileURLToPath } from 'node:url';

export function envFilePath(moduleUrl: string): string {
  // fileURLToPath, not .pathname: a file URL percent-encodes its path, so a
  // checkout under a directory with a space in it yields `/My%20Code/.env`,
  // which does not exist. index.ts ignores a missing .env by design, so the
  // encoded form would be swallowed and the service would start with no
  // configuration at all.
  return fileURLToPath(new URL('../../../.env', moduleUrl));
}
