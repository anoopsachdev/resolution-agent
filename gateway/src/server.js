import { createApp, loadConfig } from './app.js';
import { createMetrics } from './metrics.js';

const config = loadConfig();
const logger = {
  info: (o) => console.log(JSON.stringify({ level: 'info', service: 'gateway', time: new Date().toISOString(), ...o })),
  warn: (o) => console.warn(JSON.stringify({ level: 'warn', service: 'gateway', time: new Date().toISOString(), ...o })),
  error: (o) => console.error(JSON.stringify({ level: 'error', service: 'gateway', time: new Date().toISOString(), ...o })),
};
const app = createApp({ ...config, logger, metrics: createMetrics() });
app.listen(config.port, () => logger.info({ msg: 'listening', port: config.port, ai_service: config.aiServiceUrl }));
