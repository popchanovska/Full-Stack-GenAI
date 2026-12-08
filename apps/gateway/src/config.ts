/**
 * Gateway configuration, validated once at boot.
 *
 * Fail-fast on purpose. A gateway that starts without GITHUB_WEBHOOK_SECRET
 * cannot verify a single signature, and the tempting "just skip verification
 * if no secret is set" shortcut turns a missing environment variable into an
 * open door. Refusing to boot is the only safe failure mode.
 */
import { z } from 'zod';

const configSchema = z.object({
  GATEWAY_PORT: z.coerce.number().int().positive().max(65535).default(3000),
  DATABASE_URL: z.string().min(1, 'is required'),
  GITHUB_WEBHOOK_SECRET: z.string().min(1, 'is required'),
});

export interface Config {
  port: number;
  databaseUrl: string;
  githubWebhookSecret: string;
}

export function loadConfig(env: NodeJS.ProcessEnv = process.env): Config {
  const parsed = configSchema.safeParse(env);

  if (!parsed.success) {
    // Variable names only, never their values: this message reaches the logs.
    const problems = parsed.error.issues
      .map((issue) => `${issue.path.join('.')} ${issue.message}`)
      .join('; ');

    throw new Error(`invalid gateway configuration — ${problems}`);
  }

  return {
    port: parsed.data.GATEWAY_PORT,
    databaseUrl: parsed.data.DATABASE_URL,
    githubWebhookSecret: parsed.data.GITHUB_WEBHOOK_SECRET,
  };
}
