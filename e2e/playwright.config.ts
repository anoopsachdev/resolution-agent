import { defineConfig, devices } from '@playwright/test';

// Starts the real stack (offline PolicyModel, no API key): ai-service :8100, gateway :3100,
// frontend (Vite preview of the production build) :4173, which proxies /api to the gateway.
const py = process.env.PYTHON ?? 'python';

export default defineConfig({
  testDir: './tests',
  timeout: 30_000,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [['list'], ['html', { open: 'never' }]] : 'list',
  use: {
    baseURL: 'http://localhost:4173',
    ...(process.env.PW_CHROMIUM_PATH ? { launchOptions: { executablePath: process.env.PW_CHROMIUM_PATH } } : {}),
  },
  projects: [
    { name: 'desktop', use: { ...devices['Desktop Chrome'] } },
    { name: 'phone', use: { ...devices['Pixel 7'] } },
  ],
  webServer: [
    {
      command: `${py} -m uvicorn app.main:app --port 8100`,
      cwd: '../ai-service',
      url: 'http://127.0.0.1:8100/health',
      reuseExistingServer: false,
    },
    {
      command: 'node src/server.js',
      cwd: '../gateway',
      env: { PORT: '3100', AI_SERVICE_URL: 'http://127.0.0.1:8100', RATE_LIMIT_PER_MINUTE: '200' },
      url: 'http://127.0.0.1:3100/health',
      reuseExistingServer: false,
    },
    {
      command: 'npm run build && npx vite preview --port 4173 --strictPort',
      cwd: '../frontend',
      env: { GATEWAY_URL: 'http://127.0.0.1:3100' },
      url: 'http://localhost:4173',
      reuseExistingServer: false,
      timeout: 120_000,
    },
  ],
});
