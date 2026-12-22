import { defineConfig, devices } from '@playwright/test';

const baseURL = process.env.BASE_URL || 'http://localhost:3000'
const devPort = new URL(baseURL).port || '3000'

// CI serves the production build (`vite build --base=/ --outDir=dist-e2e`, run as its
// own workflow step) with `vite preview`, so no route is compiled on demand while
// the tests run. Locally the dev server is kept. `vite preview` reuses `server.proxy`
// from vite.config.ts and falls back to index.html for deep links.
const webServerCommand = process.env.CI
  ? `npm run preview -- --port ${devPort} --strictPort --outDir dist-e2e`
  : `npm run dev:frontend -- --port ${devPort}`

// See https://playwright.dev/docs/test-configuration
export default defineConfig({
  timeout: 90_000,
  expect: { timeout: 10_000 },
  testDir: './src/tests',
  globalSetup: './src/tests/global-setup.ts',
  globalTeardown: './src/tests/global-teardown.ts',
  // Skip tests that depend on features not yet wired for CI (mock workspace client)
  testIgnore: process.env.CI ? [
    '**/contract-outputport-mapping*',
    '**/approvals*',
    '**/domain-edit*',
    '**/metadata*',
    '**/roles-approval*',
    '**/semantic-links*',
    '**/cuj-0-setup*',
    '**/cuj-4-glossary*',
    '**/cuj-8-data-products*',
  ] : [],
  retries: process.env.CI ? 1 : 0,
  // Default Playwright CI workers=1 serialized 72 specs and hit the 20-min job
  // timeout. Bump to 2 in CI; the existing retries: 1 covers any flake from
  // workers contending on the shared Postgres service.
  workers: process.env.CI ? 2 : undefined,
  reporter: process.env.CI ? 'html' : 'list',
  use: {
    baseURL,
    trace: 'on-first-retry',
    video: 'retain-on-failure',
    // Dismiss the Ask Ontos copilot side-panel that opens by default for
    // first-time visitors. Without this, the z-50 fixed panel intercepts
    // pointer events on the main content area and causes click timeouts.
    contextOptions: {
      storageState: {
        cookies: [],
        origins: [{
          origin: baseURL,
          localStorage: [{ name: 'copilot-sidebar-visited', value: 'true' }],
        }],
      },
    },
  },
  projects: [
    { name: 'chromium', use: { ...devices['Desktop Chrome'] } },
  ],
  webServer: {
    command: webServerCommand,
    url: baseURL,
    reuseExistingServer: true,
    stdout: 'pipe',
    stderr: 'pipe',
  },
});


