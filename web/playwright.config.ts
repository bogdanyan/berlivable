import { defineConfig, devices } from '@playwright/test';

/** `PORT` lets several checkouts run side by side. */
const url = `http://localhost:${process.env.PORT ?? 5173}`;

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
    reuseExistingServer: !process.env.CI,
  },
});
