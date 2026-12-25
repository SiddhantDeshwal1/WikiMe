import { defineConfig, devices } from '@playwright/test';
import fs from 'node:fs';

const port = process.env.PLAYWRIGHT_PORT || '3001';
const baseURL = process.env.PLAYWRIGHT_BASE_URL || `http://127.0.0.1:${port}`;
const startWebServer =
  !process.env.PLAYWRIGHT_BASE_URL &&
  process.env.PLAYWRIGHT_WEB_SERVER !== '0' &&
  process.env.PLAYWRIGHT_WEB_SERVER !== 'false';
const reuseExistingServer =
  process.env.PLAYWRIGHT_REUSE_SERVER !== undefined
    ? process.env.PLAYWRIGHT_REUSE_SERVER !== '0' && process.env.PLAYWRIGHT_REUSE_SERVER !== 'false'
    : !process.env.CI;

const useStandalone = fs.existsSync('.next/standalone/server.js');
const webServerCommand = useStandalone
  ? `node -e "const fs=require('fs');fs.cpSync('.next/static','.next/standalone/.next/static',{recursive:true});if(fs.existsSync('public'))fs.cpSync('public','.next/standalone/public',{recursive:true});" && PORT=${port} HOSTNAME=127.0.0.1 node .next/standalone/server.js`
  : `pnpm dev --port ${port} --hostname 127.0.0.1`;

export default defineConfig({
  testDir: './e2e',
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 0,
  workers: process.env.CI ? 1 : undefined,
  reporter: 'list',
  use: {
    baseURL,
    trace: 'on-first-retry',
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
  ],
  ...(startWebServer
    ? {
        webServer: {
          command: webServerCommand,
          url: `${baseURL}/api/healthz`,
          reuseExistingServer,
          timeout: 120_000,
        },
      }
    : {}),
});
