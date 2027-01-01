import { defineConfig } from '@playwright/test';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';
const baseURL = 'http://127.0.0.1:8461';
export default defineConfig({
  workers: 1,
  testMatch: ['desk.spec.ts', 'batch.spec.ts'],
  use: {
    baseURL,
    channel: process.platform === 'win32' ? 'chrome' : undefined,
    viewport: { width: 1440, height: 1000 },
  },
  webServer: {
    command: 'python -m uvicorn app.main:app --app-dir backend --port 8461',
    url: baseURL,
    cwd: '..',
    env: { AUTOFORGE_DB: join(tmpdir(), randomUUID() + '.db') },
  },
});
