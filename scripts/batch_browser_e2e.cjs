/* Real-browser P5 acceptance: BOMGuard -> FlowEngine batch graph -> AutoForge batch desk.
 * Requires BOMGuard :8475, FlowEngine :8450 (+ worker), AutoForge :8460 with fresh databases.
 */
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

const BOM = process.env.P5_BOMGUARD_URL || 'http://127.0.0.1:8475';
const FLOW = process.env.P5_FLOWENGINE_URL || 'http://127.0.0.1:8450';
const AUTO = process.env.P5_AUTOFORGE_URL || 'http://127.0.0.1:8460';
const OUT = path.resolve(__dirname, '..', 'docs');
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function waitText(locator, expected, timeout = 20000) {
  const start = Date.now();
  let last = '';
  while (Date.now() - start < timeout) {
    try {
      last = (await locator.innerText()).trim();
      if (last.includes(expected)) return last;
    } catch {
      /* locator not ready yet */
    }
    await sleep(150);
  }
  throw new Error(`Timed out waiting for "${expected}" (last: "${last}")`);
}

(async () => {
  const checks = [];
  const check = (name, ok, detail = '') => {
    checks.push({ check: name, passed: Boolean(ok), detail });
    if (!ok) console.log('FAIL', name, detail);
  };
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, acceptDownloads: true });
  const page = await context.newPage();
  const errors = [];
  let capturedRunId = null;
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('response', (response) => {
    if (response.status() >= 400) errors.push('http ' + response.status() + ' ' + response.url());
  });
  page.on('console', (msg) => {
    if (msg.type() === 'error') errors.push('console: ' + msg.text());
  });
  try {
    // 1. BOMGuard review -> Compare all shortage lines.
    await page.goto(BOM, { waitUntil: 'networkidle' });
    await page.getByRole('button', { name: 'Compare all shortage lines ↗' }).waitFor({ timeout: 30000 });
    await page.getByRole('button', { name: 'Compare all shortage lines ↗' }).click();
    await page.waitForURL(new RegExp('^' + FLOW.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '/#'), { timeout: 20000 });
    const flowRunId = new URL(page.url()).hash.slice(1);
    capturedRunId = flowRunId;
    check('BOMGuard batch button opens a FlowEngine run', /^[a-f0-9-]{36}$/.test(flowRunId), flowRunId);

    // 2. FlowEngine batch graph completes and offers the AutoForge link.
    await waitText(page.locator('#status'), 'Succeeded', 30000);
    const forge = page.locator('#forge');
    await forge.waitFor({ state: 'visible', timeout: 20000 });
    const forgeHref = await forge.getAttribute('href');
    check('FlowEngine batch run offers Open in AutoForge', forgeHref.includes('batch_flow_run_id=' + flowRunId), forgeHref);
    await page.evaluate(() => document.fonts.ready);
    await page.screenshot({ path: path.join(OUT, 'batch-flowengine.png'), fullPage: true });

    // 3. AutoForge preview -> injected partial failure.
    await forge.click();
    await page.waitForURL(/batch_flow_run_id=/, { timeout: 20000 });
    await page.getByTestId('preview-A').waitFor({ timeout: 20000 });
    const previewA = await page.getByTestId('preview-A').innerText();
    const previewB = await page.getByTestId('preview-B').innerText();
    check('AutoForge preview shows 11 A lines and 9 B lines', previewA.includes('11 shortage lines') && previewB.includes('9 shortage lines'), [previewA.split('\n')[1], previewB.split('\n')[1]]);
    await page.getByLabel('Simulate Supplier B draft failure (recovery demo)').check();
    await page.getByTestId('start-batch').click();
    await waitText(page.getByTestId('batch-state'), 'Partial failure', 20000);
    const caseA = page.getByTestId('case-A');
    const caseB = page.getByTestId('case-B');
    const aText = await caseA.innerText();
    const bText = await caseB.innerText();
    check('Partial batch keeps A draft and interrupts only B', aText.includes('Line 001: 50 pieces') && !aText.includes('Supplier B') && bText.includes('INJECTED_FAILURE'), '');
    await page.evaluate(() => document.fonts.ready);
    await page.screenshot({ path: path.join(OUT, 'batch-partial.png'), fullPage: true });

    // 4. Independent approval + export A while B is interrupted.
    await caseA.getByLabel('Reviewer A').fill('Sam');
    await caseA.getByRole('button', { name: 'Approve A' }).click();
    await waitText(caseA, 'Approved · Sam · approve', 15000);
    await caseA.getByTestId('export-A').waitFor({ timeout: 10000 });
    const [downloadA] = await Promise.all([page.waitForEvent('download'), caseA.getByTestId('export-A').click()]);
    const bodyA = fs.readFileSync(await downloadA.path(), 'utf8');
    check('Approved A downloads only A lines', bodyA.includes('Line 001: 50 pieces') && !bodyA.includes('Supplier B') && !bodyA.includes('60 pieces'), downloadA.suggestedFilename());
    check('B is still interrupted after A approval', (await caseB.innerText()).includes('INJECTED_FAILURE'), '');

    // 5. Recover only B, approve B, complete batch.
    await page.getByTestId('recover-batch').click();
    await waitText(page.getByTestId('batch-state'), 'Awaiting independent review', 15000);
    await waitText(caseB, 'Line 004: 60 pieces', 15000);
    const afterRecoverA = await caseA.innerText();
    const afterRecoverB = await caseB.innerText();
    check('Recovery leaves A approved and retries B on attempt 2', afterRecoverA.includes('Approved · Sam · approve') && afterRecoverA.includes('attempt 1') && afterRecoverB.includes('attempt 2') && !afterRecoverB.includes('Supplier A') && !afterRecoverB.includes('Line 001'), '');
    await caseB.getByLabel('Reviewer B').fill('Lee');
    await caseB.getByRole('button', { name: 'Approve B' }).click();
    await waitText(page.getByTestId('batch-state'), 'Completed', 15000);
    await caseB.getByTestId('export-B').waitFor({ timeout: 10000 });
    const [downloadB] = await Promise.all([page.waitForEvent('download'), caseB.getByTestId('export-B').click()]);
    const bodyB = fs.readFileSync(await downloadB.path(), 'utf8');
    check('Approved B downloads only B lines', bodyB.includes('Line 004: 60 pieces') && !bodyB.includes('Supplier A') && !bodyB.includes('Line 001'), downloadB.suggestedFilename());
    const eventKinds = await page.locator('.batch-events li b').allInnerTexts();
    check('Audit trail records failure, recovery, approvals and completion', ['CASE_INTERRUPTED', 'BATCH_RECOVERED', 'APPROVED', 'EXPORTED', 'BATCH_COMPLETED'].every((kind) => eventKinds.includes(kind)), eventKinds.join(','));
    await page.evaluate(() => document.fonts.ready);
    await page.screenshot({ path: path.join(OUT, 'batch-completed.png'), fullPage: true });

    // 6. Mobile layout and console errors.
    await page.setViewportSize({ width: 390, height: 844 });
    await sleep(300);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
    check('Mobile batch desk has no horizontal overflow', overflow <= 0, overflow);
    check('Browser has no console or page errors', errors.length === 0, errors.join(' | '));
  } finally {
    await browser.close();
  }
  const result = {
    all_passed: checks.every((item) => item.passed),
    checks_passed: checks.filter((item) => item.passed).length,
    checks_total: checks.length,
    flow_run_id: capturedRunId,
    checks,
  };
  const reportPath = path.join(OUT, 'batch-browser-e2e.json');
  fs.writeFileSync(reportPath, JSON.stringify(result, null, 2) + '\n');
  console.log(`browser checks passed: ${result.checks_passed}/${result.checks_total} -> ${reportPath}`);
  if (!result.all_passed) process.exit(1);
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
