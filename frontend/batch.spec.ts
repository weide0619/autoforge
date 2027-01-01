import { expect, test } from '@playwright/test';

const RUN_ID = '33333333-3333-4333-8333-333333333333';
const BATCH_ID = 'batch-1';

type Line = { key: string; need: number; shortage: number };
type Case = {
  alias: string;
  supplier: string;
  quote_revision: string;
  state: string;
  attempts: number;
  version: number;
  error: string | null;
  lines: Line[];
  total_shortage: number;
  draft: { id: string; digest: string; version: number; content: Record<string, unknown> & { body: string; lines: Line[] } } | null;
  decision: { decision: string; reviewer: string; digest: string; decided_at: number } | null;
  export_ready: boolean;
};
type Batch = {
  id: string;
  state: string;
  created_at: number;
  flow_run_id: string;
  snapshot_digest: string;
  source: string;
  flow: { run_id: string; schema_version: string; input_digest: string; line_keys: string[]; project: string; revision: string; quote_ids: number[] };
  suppliers: Case[];
  events: { id: number; kind: string; alias: string | null; supplier: string | null; detail: Record<string, unknown>; created_at: number }[];
  audit_digest: string;
};

function draft(alias: string, lines: Line[], version = 1, delivery = false) {
  const supplier = alias === 'A' ? 'Supplier A' : 'Supplier B';
  const rows = lines
    .filter((line) => line.shortage > 0)
    .map((line) => `- Line ${line.key}: ${line.shortage} pieces (need ${line.need}, quoted ${line.need - line.shortage})`)
    .join('\n');
  const request = delivery ? 'the earliest delivery date' : 'availability and lead time';
  const body = `Dear ${supplier},\n\nPlease confirm ${request} for the following remaining quantities:\n\n${rows}\n\nThank you.`;
  return {
    id: `draft-${alias}-${version}`,
    digest: `digest-${alias}-${version}`,
    version,
    content: { supplier, lines: lines.filter((line) => line.shortage > 0), total_shortage: 230, body },
  };
}

function makeBatch(mode: 'fault' | 'normal'): Batch {
  const linesA = [
    { key: '001', need: 100, shortage: 50 },
    { key: '004', need: 100, shortage: 40 },
    { key: '009', need: 140, shortage: 140 },
  ];
  const linesB = [
    { key: '004', need: 100, shortage: 60 },
    { key: '009', need: 140, shortage: 140 },
  ];
  const cases: Case[] = [
    {
      alias: 'A',
      supplier: 'Supplier A',
      quote_revision: 'Q4',
      state: 'NEEDS_REVIEW',
      attempts: 1,
      version: 1,
      error: null,
      lines: linesA,
      total_shortage: 230,
      draft: draft('A', linesA),
      decision: null,
      export_ready: false,
    },
    {
      alias: 'B',
      supplier: 'Supplier B',
      quote_revision: 'Q4',
      state: mode === 'fault' ? 'INTERRUPTED' : 'NEEDS_REVIEW',
      attempts: 1,
      version: 1,
      error: mode === 'fault' ? 'INJECTED_FAILURE' : null,
      lines: linesB,
      total_shortage: 200,
      draft: mode === 'fault' ? null : draft('B', linesB),
      decision: null,
      export_ready: false,
    },
  ];
  return {
    id: BATCH_ID,
    state: mode === 'fault' ? 'PARTIAL' : 'NEEDS_REVIEW',
    created_at: 1,
    flow_run_id: RUN_ID,
    snapshot_digest: 'sha256:' + 'b'.repeat(64),
    source: 'live',
    flow: {
      run_id: RUN_ID,
      schema_version: 'flowengine.receipt/v2',
      input_digest: 'sha256:' + 'a'.repeat(64),
      line_keys: ['001', '004', '009'],
      project: 'Atlas',
      revision: 'REV-B',
      quote_ids: [1, 2],
    },
    suppliers: cases,
    events: [
      { id: 1, kind: 'BATCH_CREATED', alias: null, supplier: null, detail: { line_keys: ['001', '004', '009'] }, created_at: 1 },
      { id: 2, kind: 'CASE_STARTED', alias: 'A', supplier: 'Supplier A', detail: { attempt: 1 }, created_at: 1 },
      { id: 3, kind: 'DRAFT_CREATED', alias: 'A', supplier: 'Supplier A', detail: { version: 1 }, created_at: 1 },
      ...(mode === 'fault'
        ? [
            { id: 4, kind: 'CASE_STARTED', alias: 'B', supplier: 'Supplier B', detail: { attempt: 1 }, created_at: 1 },
            { id: 5, kind: 'CASE_INTERRUPTED', alias: 'B', supplier: 'Supplier B', detail: { error: 'INJECTED_FAILURE', injected: true }, created_at: 1 },
            { id: 6, kind: 'BATCH_PARTIAL', alias: null, supplier: null, detail: { state: 'PARTIAL' }, created_at: 1 },
          ]
        : [
            { id: 4, kind: 'CASE_STARTED', alias: 'B', supplier: 'Supplier B', detail: { attempt: 1 }, created_at: 1 },
            { id: 5, kind: 'DRAFT_CREATED', alias: 'B', supplier: 'Supplier B', detail: { version: 1 }, created_at: 1 },
            { id: 6, kind: 'BATCH_NEEDS_REVIEW', alias: null, supplier: null, detail: { state: 'NEEDS_REVIEW' }, created_at: 1 },
          ]),
    ],
    audit_digest: 'sha256:' + 'c'.repeat(64),
  };
}

function finalize(batch: Batch) {
  const active = batch.suppliers.filter((item) => item.lines.length > 0);
  if (active.some((item) => item.state === 'INTERRUPTED')) {
    batch.state = active.some((item) => item.state !== 'INTERRUPTED') ? 'PARTIAL' : 'INTERRUPTED';
  } else if (active.some((item) => ['NEEDS_REVIEW', 'INVESTIGATING'].includes(item.state))) {
    batch.state = 'NEEDS_REVIEW';
  } else {
    batch.state = 'COMPLETED';
  }
  batch.events.push({ id: batch.events.length + 1, kind: 'BATCH_' + batch.state, alias: null, supplier: null, detail: { state: batch.state }, created_at: 2 });
}

async function installMock(page: import('@playwright/test').Page, mode: 'fault' | 'normal' | 'crashed') {
  let batch: Batch | null = null;
  const preview = {
    run_id: RUN_ID,
    schema_version: 'flowengine.receipt/v2',
    input_digest: 'sha256:' + 'a'.repeat(64),
    line_keys: ['001', '004', '009'],
    project: 'Atlas',
    revision: 'REV-B',
    quote_ids: [1, 2],
    batch_id: null,
    suppliers: [
      {
        alias: 'A',
        name: 'Supplier A',
        revision: 'Q4',
        lines: [
          { key: '001', need: 100, shortage: 50 },
          { key: '004', need: 100, shortage: 40 },
          { key: '009', need: 140, shortage: 140 },
        ],
        total_shortage: 230,
      },
      {
        alias: 'B',
        name: 'Supplier B',
        revision: 'Q4',
        lines: [
          { key: '004', need: 100, shortage: 60 },
          { key: '009', need: 140, shortage: 140 },
        ],
        total_shortage: 200,
      },
    ],
  };
  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    const method = request.method();
    const json = (data: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(data) });
    if (path === `/api/batch-flows/${RUN_ID}` && method === 'GET') return json(preview);
    if (path === '/api/batches' && method === 'POST') {
      const body = request.postDataJSON() as { fault?: unknown };
      batch = makeBatch(body.fault ? 'fault' : mode === 'crashed' ? 'normal' : mode);
      if (mode === 'crashed') {
        batch.state = 'INVESTIGATING';
        for (const item of batch.suppliers) {
          item.state = 'PENDING';
          item.attempts = 0;
          item.draft = null;
        }
        batch.events = [
          { id: 1, kind: 'BATCH_CREATED', alias: null, supplier: null, detail: { line_keys: ['001', '004', '009'] }, created_at: 1 },
        ];
      }
      return json(batch);
    }
    if (path === `/api/batches/${BATCH_ID}` && method === 'GET') return json(batch);
    if (path === `/api/batches/${BATCH_ID}/recover` && method === 'POST' && batch) {
      if (mode === 'crashed' && batch.state === 'INVESTIGATING') {
        for (const item of batch.suppliers) {
          item.attempts = 1;
          item.state = 'NEEDS_REVIEW';
          item.error = null;
          item.draft = draft(item.alias, item.lines);
          batch.events.push({ id: batch.events.length + 1, kind: 'CASE_RESUMED', alias: item.alias, supplier: item.supplier, detail: { attempt: 1 }, created_at: 2 });
        }
        batch.events.push({ id: batch.events.length + 1, kind: 'BATCH_RECOVERED', alias: null, supplier: null, detail: { retried: ['A', 'B'] }, created_at: 2 });
        for (const item of batch.suppliers) {
          batch.events.push({ id: batch.events.length + 1, kind: 'CASE_RECOVERED', alias: item.alias, supplier: item.supplier, detail: { version: 1 }, created_at: 2 });
        }
        finalize(batch);
        return json(batch);
      }
      const b = batch.suppliers.find((item) => item.alias === 'B')!;
      if (b.state === 'INTERRUPTED') {
        b.attempts += 1;
        b.state = 'NEEDS_REVIEW';
        b.error = null;
        b.draft = draft('B', b.lines);
        batch.events.push({ id: batch.events.length + 1, kind: 'CASE_RESUMED', alias: 'B', supplier: 'Supplier B', detail: { attempt: b.attempts }, created_at: 2 });
        batch.events.push({ id: batch.events.length + 1, kind: 'BATCH_RECOVERED', alias: null, supplier: null, detail: { retried: ['B'] }, created_at: 2 });
        batch.events.push({ id: batch.events.length + 1, kind: 'CASE_RECOVERED', alias: 'B', supplier: 'Supplier B', detail: { version: 1 }, created_at: 2 });
        finalize(batch);
      }
      return json(batch);
    }
    const decision = path.match(new RegExp(`^/api/batches/${BATCH_ID}/cases/([AB])/decision$`));
    if (decision && method === 'POST' && batch) {
      const body = request.postDataJSON() as { decision: string; reviewer: string; version: number; digest: string };
      const item = batch.suppliers.find((entry) => entry.alias === decision[1])!;
      item.state = body.decision === 'approve' ? 'APPROVED' : 'REJECTED';
      item.decision = { decision: body.decision, reviewer: body.reviewer, digest: body.digest, decided_at: 2 };
      item.export_ready = body.decision === 'approve';
      batch.events.push({ id: batch.events.length + 1, kind: item.state, alias: item.alias, supplier: item.supplier, detail: { reviewer: body.reviewer }, created_at: 2 });
      finalize(batch);
      return json(batch);
    }
    const revise = path.match(new RegExp(`^/api/batches/${BATCH_ID}/cases/([AB])/drafts$`));
    if (revise && method === 'POST' && batch) {
      const body = request.postDataJSON() as { version: number; topic: string };
      const item = batch.suppliers.find((entry) => entry.alias === revise[1])!;
      item.version = body.version + 1;
      item.state = 'NEEDS_REVIEW';
      item.decision = null;
      item.export_ready = false;
      item.draft = draft(item.alias, item.lines, item.version, body.topic === 'delivery');
      batch.events.push({ id: batch.events.length + 1, kind: 'CASE_REVISED', alias: item.alias, supplier: item.supplier, detail: { version: item.version }, created_at: 2 });
      finalize(batch);
      return json(batch);
    }
    const exp = path.match(new RegExp(`^/api/batches/${BATCH_ID}/cases/([AB])/export$`));
    if (exp && method === 'GET' && batch) {
      const item = batch.suppliers.find((entry) => entry.alias === exp[1])!;
      if (!item.export_ready) return json({ detail: 'Approval required' }, 409);
      return route.fulfill({
        status: 200,
        contentType: 'text/plain',
        headers: { 'Content-Disposition': `attachment; filename="followup-${BATCH_ID}-${item.alias}.txt"` },
        body: item.draft!.content.body,
      });
    }
    return json({ detail: 'not mocked: ' + method + ' ' + path }, 404);
  });
}

test('batch with injected failure recovers only the interrupted supplier and approves independently', async ({ page }) => {
  await installMock(page, 'normal');
  await page.goto(`/?batch_flow_run_id=${RUN_ID}`);
  await expect(page.locator('h1')).toHaveText('Batch investigation');
  await expect(page.getByTestId('preview-A')).toContainText('Line 001: 50 short of 100');
  await expect(page.getByTestId('preview-B')).toContainText('Line 004: 60 short of 100');
  await page.getByLabel('Simulate Supplier B draft failure (recovery demo)').check();
  await page.getByTestId('start-batch').click();
  await expect(page.getByTestId('batch-state')).toHaveText('Partial failure · recovery available');
  const caseA = page.getByTestId('case-A');
  const caseB = page.getByTestId('case-B');
  await expect(caseA).toContainText('Line 001: 50 pieces');
  await expect(caseA).not.toContainText('Supplier B');
  await expect(caseA).not.toContainText('60 pieces');
  await expect(caseB).toContainText('INJECTED_FAILURE');
  await expect(caseB.getByRole('button', { name: /Approve/ })).toHaveCount(0);
  await expect(page.getByTestId('recover-panel')).toBeVisible();

  await caseA.getByLabel('Reviewer A').fill('Sam');
  await caseA.getByRole('button', { name: 'Approve A' }).click();
  await expect(caseA).toContainText('Approved · Sam · approve');
  await expect(caseA.getByTestId('export-A')).toBeVisible();
  await expect(caseB).toContainText('INJECTED_FAILURE');
  await expect(page.getByTestId('batch-state')).toHaveText('Partial failure · recovery available');
  const download = page.waitForEvent('download');
  await caseA.getByTestId('export-A').click();
  const saved = await download;
  expect(saved.suggestedFilename()).toBe('followup-batch-1-A.txt');

  await page.getByTestId('recover-batch').click();
  await expect(page.getByTestId('batch-state')).toHaveText('Awaiting independent review');
  await expect(caseB).toContainText('Line 004: 60 pieces');
  await expect(caseB).not.toContainText('Supplier A');
  await expect(caseB).not.toContainText('Line 001');
  await expect(caseA).toContainText('Approved · Sam · approve');
  await expect(caseA).toContainText('attempt 1');
  await expect(caseB).toContainText('attempt 2');
  await expect(page.getByTestId('event-CASE_RECOVERED')).toBeVisible();
  await expect(page.getByTestId('event-BATCH_RECOVERED')).toBeVisible();

  await caseB.getByLabel('Reviewer B').fill('Lee');
  await caseB.getByRole('button', { name: 'Approve B' }).click();
  await expect(page.getByTestId('batch-state')).toHaveText('Completed');
  await expect(caseB).toContainText('Approved · Lee · approve');
  await expect(caseB.getByTestId('export-B')).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
});

test('normal batch isolates both suppliers and revision touches only one', async ({ page }) => {
  await installMock(page, 'normal');
  await page.goto(`/?batch_flow_run_id=${RUN_ID}`);
  await page.getByTestId('start-batch').click();
  await expect(page.getByTestId('batch-state')).toHaveText('Awaiting independent review');
  const caseA = page.getByTestId('case-A');
  const caseB = page.getByTestId('case-B');
  await expect(caseA).toContainText('Line 001: 50 pieces');
  await expect(caseB).toContainText('Line 004: 60 pieces');
  await expect(caseB).not.toContainText('Supplier A');
  await caseA.getByLabel('Reviewer A').fill('Sam');
  await caseA.getByRole('button', { name: 'Approve A' }).click();
  await expect(caseA.getByTestId('export-A')).toBeVisible();
  await expect(caseB.getByRole('button', { name: 'Approve B' })).toBeVisible();
  await caseA.getByRole('button', { name: 'Revise request' }).click();
  await expect(caseA).toContainText('Version 2');
  await expect(caseA).toContainText('earliest delivery date');
  await expect(caseA.getByTestId('export-A')).toHaveCount(0);
  await expect(caseB).toContainText('Version 1');
  await expect(caseB.getByRole('button', { name: 'Approve B' })).toBeVisible();
});

test('batch left pending by a crash shows the resume panel and recovers both suppliers', async ({ page }) => {
  await installMock(page, 'crashed');
  await page.goto(`/?batch_flow_run_id=${RUN_ID}`);
  await page.getByTestId('start-batch').click();
  await expect(page.getByTestId('batch-state')).toHaveText('Investigating');
  const caseA = page.getByTestId('case-A');
  const caseB = page.getByTestId('case-B');
  await expect(caseA).toContainText('Pending · not started');
  await expect(caseB).toContainText('Pending · not started');
  await expect(caseA).not.toContainText('Dear Supplier A');
  await expect(page.getByTestId('recover-panel')).toBeVisible();
  await expect(page.getByTestId('recover-panel')).toContainText('Batch stopped before every supplier was drafted');
  await page.getByTestId('recover-batch').click();
  await expect(page.getByTestId('batch-state')).toHaveText('Awaiting independent review');
  await expect(caseA).toContainText('Line 001: 50 pieces');
  await expect(caseA).toContainText('attempt 1');
  await expect(caseB).toContainText('Line 004: 60 pieces');
  await expect(caseB).not.toContainText('Supplier A');
  await expect(page.getByTestId('recover-panel')).toHaveCount(0);
  await expect(page.getByTestId('event-BATCH_RECOVERED')).toContainText('retried: A, B');
});
