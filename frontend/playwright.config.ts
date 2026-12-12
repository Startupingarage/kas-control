import {defineConfig} from '@playwright/test';

// Windows: Edge channel and pnpm.cmd, as on the owner's machine.
// Linux/CI: bundled Chromium (or PW_CHROMIUM_PATH) and plain pnpm.
const windows = process.platform === 'win32';
const executablePath = process.env.PW_CHROMIUM_PATH || undefined;

export default defineConfig({
  testDir: './tests',
  use: {
    baseURL: 'http://127.0.0.1:5181',
    headless: true,
    ...(windows ? {channel: 'msedge'} : {}),
    ...(executablePath ? {launchOptions: {executablePath}} : {}),
  },
  webServer: {
    command: `${windows ? 'pnpm.cmd' : 'pnpm'} dev --port 5181`,
    url: 'http://127.0.0.1:5181',
    reuseExistingServer: !process.env.CI,
  },
  workers: 1,
});
