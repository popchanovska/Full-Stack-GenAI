import { createApp } from './app.js';
import { loadConfig } from './config.js';
import { createPool } from './db.js';
import { envFilePath } from './envFile.js';

// Local dev reads the repository-root .env. In Docker and on Render the
// environment is already populated, so a missing file is not an error.
try {
  process.loadEnvFile(envFilePath(import.meta.url));
} catch {
  // No .env here; the environment comes from the container or the platform.
}

const config = loadConfig();
const pool = createPool(config.databaseUrl);
const app = createApp({ db: pool, githubWebhookSecret: config.githubWebhookSecret });

app.listen(config.port, () => {
  // Structured from the start: these logs are what the agent trace and the
  // security pass will be read through later.
  console.log(JSON.stringify({ level: 'info', msg: 'gateway listening', port: config.port }));
});
