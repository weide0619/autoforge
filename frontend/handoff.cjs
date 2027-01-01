// Run only against a fresh, dedicated PostgreSQL database. See README.
const { chromium, expect } = require('@playwright/test');
const { spawn, execFileSync } = require('node:child_process');
const { once } = require('node:events');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const { setTimeout: delay } = require('node:timers/promises');

const root = path.resolve(__dirname, '..');
const flow = path.resolve(root, '../flowengine');
const bom = path.resolve(root, '../bomguard');
const win = process.platform === 'win32';
const python = win ? 'Scripts/python.exe' : 'bin/python';
const afPython = path.join(root, '.venv', python);
const bgPython = process.env.BOMGUARD_PYTHON || path.join(bom, '.venv', python);
const server = 'http://127.0.0.1:8450';
const desk = 'http://127.0.0.1:8460';
const catalog = 'http://127.0.0.1:8475';
const db = process.env.HANDOFF_DATABASE_URL;
const out = path.resolve(process.argv[2] || 'handoff-results');
const children = [];
const options = { windowsHide: true };
function start(cwd, cmd, args, env = {}) {
  const child = spawn(cmd, args, { ...options, cwd, env: { ...process.env, ...env } });
  children.push(child);
  child.log = '';
  for (const stream of [child.stdout, child.stderr]) {
    stream.on('data', (chunk) => {
      child.log += chunk;
    });
  }
  return child;
}
async function ready(child, condition) {
  for (let i = 0; i < 150; i++) {
    if (child.exitCode !== null) break;
    if (await condition()) return;
    await delay(100);
  }
  throw Error('Timed out or child stopped: ' + child.log.slice(-1200));
}
async function service(child, url) {
  await ready(child, () =>
    fetch(url)
      .then((r) => r.ok)
      .catch(() => false),
  );
}
async function stop(child) {
  if (child.exitCode !== null || child.signalCode) return;
  const closed = once(child, 'close');
  child.kill();
  await closed;
}
async function run(tmp) {
  const exe = win ? '.exe' : '';
  const engine = path.join(tmp, 'flowengine' + exe);
  const worker = path.join(tmp, 'worker' + exe);
  const sqlite = path.join(tmp, 'cases.db');
  const go = (args) => execFileSync('go', args, { ...options, cwd: flow });
  go(['build', '-o', engine, './cmd/flowengine']);
  go(['test', '-c', '-o', worker, './internal/worker']);
  for (const url of [server, desk, catalog]) {
    if (
      await fetch(url)
        .then(() => true)
        .catch(() => false)
    )
      throw Error('Port in use: ' + url);
  }
  await service(
    start(flow, engine, ['serve'], { DATABASE_URL: db, FLOW_ADDR: '127.0.0.1:8450' }),
    server + '/healthz',
  );
  expect(await (await fetch(server + '/v1/runs')).json()).toHaveLength(0);
  const uvicorn = ['-m', 'uvicorn', 'app.main:app', '--port'];
  await service(
    start(bom, bgPython, [...uvicorn, '8475'], {
      BOMGUARD_DB: path.join(tmp, 'bom.db'),
      FLOWENGINE_URL: server,
    }),
    catalog,
  );
  await service(
    start(root, afPython, [...uvicorn, '8460', '--app-dir', 'backend'], {
      AUTOFORGE_DB: sqlite,
      FLOWENGINE_URL: server,
      BOMGUARD_URL: catalog,
    }),
    desk,
  );
  const spawnWorker = (mode) =>
    start(flow, worker, ['-test.run=^TestProcessChild$', '-test.v'], {
      FLOW_TEST_URL: db,
      FLOW_CHILD: mode,
    });
  const first = spawnWorker('pause');
  const browser = await chromium.launch(win ? { channel: 'chrome' } : {});
  const page = await browser.newPage({ viewport: { width: 1440, height: 960 } });
  page.setDefaultTimeout(10000);
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  const button = (name) => page.getByRole('button', { name, exact: true });
  async function capture(name) {
    await page.evaluate(() => document.fonts.ready);
    for (const [width, height] of [
      [390, 844],
      [1440, 960],
    ]) {
      await page.setViewportSize({ width, height });
      await page.evaluate(
        () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))),
      );
      expect(await page.evaluate(() => document.documentElement.scrollWidth), name).toBeLessThanOrEqual(
        width,
      );
      await page.screenshot({ path: path.join(out, name + '-' + width + '.png'), fullPage: true });
    }
  }
  try {
    await page.goto(catalog);
    await page.getByLabel('Supplier quote', { exact: true }).selectOption('1');
    await page.getByLabel('Compare with').selectOption('2');
    await capture('01-quotes');
    await button('Compare in FlowEngine ↗').click();
    await page.waitForURL(server + '/#*');
    const runId = new URL(page.url()).hash.slice(1);
    const url = server + '/v1/runs/' + runId;
    await ready(first, () => first.log.includes('PAUSED'));
    await expect(page.locator('#forge')).toBeHidden();
    expect((await fetch(url + '/receipt')).status).toBe(409);
    spawnWorker('takeover');
    await expect(page.locator('#forge')).toBeVisible({ timeout: 20000 });
    const run = await (await fetch(url)).json();
    const attempts = run.attempts.filter((a) => a.node_id === 'b').sort((a, b) => a.attempt - b.attempt);
    expect(attempts.map((a) => a.outcome)).toEqual(['EXPIRED', 'SUCCEEDED']);
    expect(attempts[0].worker).not.toBe(attempts[1].worker);
    const receipt = await (await fetch(url + '/receipt')).json();
    expect(receipt.source).toBe('bomguard-live');
    expect(receipt.quotes.map((q) => q.shortage)).toEqual([40, 60]);
    first.stdin.write('x');
    await ready(first, () => first.log.includes('STALE_ATTEMPT run=' + runId + ' node=b attempt=1'));
    await stop(first);
    expect(await (await fetch(url + '/receipt')).json()).toEqual(receipt);
    await page.locator('.node').filter({ hasText: 'Supplier B' }).click();
    await expect(page.locator('#attempts')).toContainText('LEASE_EXPIRED');
    await capture('02-recovery');
    await page.locator('#forge').click();
    await page.waitForURL(desk + '/?flow_run_id=*');
    const landing = page.url();
    await expect(page.getByText('Verified receipt · Line 004')).toBeVisible();
    await expect(page.locator('.receipt')).toContainText(receipt.input_digest);
    await capture('03-receipt');
    await button('Draft for Supplier A').click();
    await expect(page.getByLabel('Reviewer')).toBeVisible();
    const caseId = new URL(page.url()).hash.slice(1);
    await page.goto('about:blank');
    await page.goto(landing);
    await expect(page.getByLabel('Reviewer')).toBeVisible();
    expect(new URL(page.url()).hash).toBe('#' + caseId);
    const current = await (await fetch(desk + '/api/cases/' + caseId)).json();
    expect(current.source).toBe('live');
    expect(current.flow.run_id).toBe(runId);
    expect(current.attempts.length).toBe(1);
    const reviewer = page.getByLabel('Reviewer');
    await reviewer.fill('Sam');
    await button('Approve').click();
    const link = page.getByRole('link', { name: 'Download draft' });
    await expect(link).toBeVisible();
    const firstExport = desk + (await link.getAttribute('href'));
    await button('Revise request').click();
    await expect(reviewer).toBeVisible();
    expect((await fetch(firstExport)).status).toBe(409);
    await reviewer.fill('Sam');
    await button('Approve').click();
    await expect(link).toBeVisible();
    const download = page.waitForEvent('download');
    await link.click();
    const file = await download;
    const body = fs.readFileSync(await file.path(), 'utf8');
    expect(body).toContain('Dear Supplier A,');
    expect(body).toContain('earliest delivery date for the remaining 40 pieces on line 004');
    expect(body).not.toContain('Supplier B');
    await capture('04-approved');
    const approvedURL = desk + (await link.getAttribute('href'));
    await page.goto(catalog);
    await page.getByLabel('Supplier quote', { exact: true }).selectOption('2');
    await page.getByLabel('Compare with').selectOption('1');
    await button('Compare in FlowEngine ↗').click();
    await page.waitForURL(server + '/#*');
    await page.locator('#forge').click();
    await expect(page.locator('.recipients > div').first()).toContainText('Quote A · Supplier B');
    await button('Draft for Supplier B').click();
    await expect(reviewer).toBeVisible();
    const reversed = await page
      .locator('section')
      .filter({ hasText: 'Follow-up draft' })
      .locator('pre')
      .innerText();
    expect(reversed).toContain('Dear Supplier B,');
    expect(reversed).toContain('60 pieces on line 004');
    expect(reversed).not.toContain('Supplier A');
    const changed = await page.request.post(catalog + '/api/audits/1/approve', {
      data: { key: '001', reviewer: 'Sam' },
    });
    expect(changed.status()).toBe(200);
    const stale = await fetch(approvedURL);
    expect(stale.status).toBe(409);
    expect((await stale.json()).detail).toBe('STALE_SOURCE');
    await page.goto('about:blank');
    await page.goto(landing);
    await expect(page.getByRole('alert')).toBeVisible();
    await expect(page.getByText('Verified receipt · Line 004')).toHaveCount(0);
    expect(errors).toEqual([]);
    execFileSync(
      afPython,
      [
        'scripts/flow_link_e2e.py',
        '--flow',
        server,
        '--autoforge',
        desk,
        '--db',
        sqlite,
        '--out',
        path.join(out, 'flow-link-e2e.json'),
      ],
      { ...options, cwd: root, stdio: 'inherit' },
    );
    const proof = {
      runId,
      caseId,
      attempts,
      staleAttemptRejected: true,
      receipt,
      body,
      reversed,
      staleExport: stale.status,
    };
    fs.writeFileSync(path.join(out, 'handoff.json'), JSON.stringify(proof, null, 2) + '\n');
    console.log('Verified takeover and live handoff', runId, caseId);
  } catch (error) {
    console.error(page.url(), (await page.locator('body').innerText()).slice(0, 380));
    throw error;
  } finally {
    await browser.close();
  }
}

async function main() {
  if (!db) throw Error('Set HANDOFF_DATABASE_URL to a disposable empty PostgreSQL database.');
  fs.mkdirSync(out, { recursive: true });
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'handoff-'));
  try {
    await run(tmp);
  } finally {
    for (const child of children.reverse()) await stop(child);
    fs.rmSync(tmp, { recursive: true, force: true });
  }
}
main().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
