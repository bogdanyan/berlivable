import { defineConfig, devices } from '@playwright/test';

/** `PORT` lets several checkouts run side by side. */
const port = process.env.PORT ?? '5173';
const url = `http://localhost:${port}`;

export default defineConfig({
  testDir: 'e2e',
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  reporter: 'list',
  use: { baseURL: url, locale: 'de-DE', trace: 'retain-on-failure' },
  projects: [
    { name: 'chromium', use: { ...devices['Desktop Chrome'] } },
    { name: 'webkit', use: { ...devices['iPhone 15'] } },
  ],
  webServer: {
    command: 'npm run dev',
    url,
    // Lets the tests run while `npm run dev` runs on another port.
    env: { VITE_CACHE_DIR: `node_modules/.vite-e2e-${port}` },
    reuseExistingServer: !process.env.CI,
  },
});
