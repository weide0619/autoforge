import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import os from 'node:os';
import path from 'node:path';

/**
 * Records the AutoForge demo as docs/demo.gif:
 *   1. compare both suppliers on line 004,
 *   2. replay the scripted error: the log blocks the wrong 60-piece claim and
 *      accepts the corrected 40-piece draft,
 *   3. approve as a reviewer, then revise the request (the old approval no longer applies).
 *
 * Needs the frontend dependencies (npm --prefix frontend ci), a built frontend
 * (npm --prefix frontend run build) and the Python environment (uv sync --frozen).
 */
const root = process.cwd();
const require = createRequire(path.join(root, 'frontend', 'package.json'));
const { chromium } = require('playwright');
const python = path.join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
const port = 8462;
const base = `http://127.0.0.1:${port}`;
const outFile = path.join(root, 'docs', 'demo.gif');
const ffmpeg = process.env.FFMPEG_PATH ?? 'ffmpeg';
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'af-gif-'));
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const run = (command, args) => {
  const result = spawnSync(command, args, { encoding: 'utf8' });
  if (result.status !== 0) throw new Error(`${command} failed:\n${result.stderr || result.stdout}`);
  return result;
};

const env = { ...process.env, AUTOFORGE_DB: path.join(tmp, 'demo.db') };
const server = spawn(python, ['-m', 'uvicorn', 'app.main:app', '--app-dir', 'backend', '--host', '127.0.0.1', '--port', String(port)], {
  cwd: root,
  env,
  stdio: 'ignore',
});
let browser;
try {
  let ready = false;
  for (let i = 0; i < 80 && !ready; i++) {
    try {
      ready = (await fetch(base + '/')).ok;
    } catch {
      ready = false;
    }
    if (!ready) await sleep(250);
  }
  if (!ready) throw new Error('AutoForge server did not become healthy');
  browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL ?? 'chrome', headless: true });
  const context = await browser.newContext({
    viewport: { width: 1280, height: 800 },
    recordVideo: { dir: tmp, size: { width: 1280, height: 800 } },
  });
  const page = await context.newPage();
  await page.goto(base + '/', { waitUntil: 'networkidle' });
  await page.locator('.quote strong').first().waitFor();
  await sleep(3000);
  await page.locator('.quote').nth(1).click();
  await sleep(3000);
  await page.getByText('Replay an error').click();
  await page.getByText('Mismatch · blocked').waitFor({ timeout: 15000 });
  await sleep(3500);
  await page.getByLabel('Reviewer').fill('Sam');
  await sleep(1200);
  await page.getByText('Approve', { exact: true }).click();
  await page.getByText('Download draft').waitFor({ timeout: 15000 });
  await sleep(3000);
  await page.getByText('Revise request').click();
  await page.getByText('Version 2').waitFor({ timeout: 15000 });
  await sleep(3500);
  const video = page.video();
  await context.close();
  const videoPath = await video.path();
  const attempts = [
    { width: 960, fps: 10, colors: 128 },
    { width: 880, fps: 9, colors: 96 },
    { width: 800, fps: 8, colors: 64 },
  ];
  let size = 0;
  for (const attempt of attempts) {
    run(ffmpeg, [
      '-y', '-i', videoPath,
      '-filter_complex',
      `fps=${attempt.fps},scale=${attempt.width}:-1:flags=lanczos,split[s0][s1];` +
        `[s0]palettegen=max_colors=${attempt.colors}:stats_mode=diff[p];` +
        `[s1][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle`,
      '-loop', '0', outFile,
    ]);
    size = fs.statSync(outFile).size;
    console.log(`gif ${JSON.stringify(attempt)} -> ${(size / 1024 / 1024).toFixed(2)} MB`);
    if (size <= 4 * 1024 * 1024) break;
  }
  console.log(`[demo:gif] ${path.relative(root, outFile)} · ${(size / 1024).toFixed(0)} KB`);
} finally {
  if (browser) await browser.close();
  try {
    server.kill();
  } catch {
    /* already gone */
  }
  fs.rmSync(tmp, { recursive: true, force: true });
}
