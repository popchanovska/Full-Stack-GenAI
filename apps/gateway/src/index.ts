import { createApp } from './app.js';

const port = Number(process.env.GATEWAY_PORT ?? 3000);

createApp().listen(port, () => {
  // Structured from the start: these logs are what the agent trace and the
  // security pass will be read through later.
  console.log(JSON.stringify({ level: 'info', msg: 'gateway listening', port }));
});
