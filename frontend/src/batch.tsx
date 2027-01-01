import { useEffect, useRef, useState } from 'react';
import { ArrowLeft, Check, Download, History, Layers, RefreshCw, ShieldCheck, TriangleAlert } from 'lucide-react';

type Line = { key: string; need: number; shortage: number };
type PreviewSupplier = {
  alias: string;
  name: string;
  revision: string;
  lines: Line[];
  total_shortage: number;
};
type BatchPreview = {
  run_id: string;
  schema_version: string;
  input_digest: string;
  line_keys: string[];
  project: string;
  revision: string;
  quote_ids: number[] | null;
  batch_id: string | null;
  flowengine_public_url?: string;
  suppliers: PreviewSupplier[];
};
type Draft = {
  id: string;
  digest: string;
  version: number;
  content: { supplier: string; lines: Line[]; total_shortage: number; body: string };
};
type BatchCase = {
  alias: string;
  supplier: string;
  quote_revision: string;
  state: string;
  attempts: number;
  version: number;
  error: string | null;
  lines: Line[];
  total_shortage: number;
  draft: Draft | null;
  decision: { decision: string; reviewer: string; digest: string; decided_at: number | null } | null;
  export_ready: boolean;
};
type BatchEvent = {
  id: number;
  kind: string;
  alias: string | null;
  supplier: string | null;
  detail: Record<string, unknown>;
  created_at: number;
};
type Batch = {
  id: string;
  state: string;
  created_at: number;
  flow_run_id: string;
  snapshot_digest: string;
  source: string;
  flow: {
    run_id: string;
    schema_version: string;
    input_digest: string;
    line_keys: string[];
    project: string;
    revision: string;
    quote_ids: number[];
  };
  suppliers: BatchCase[];
  events: BatchEvent[];
  audit_digest: string;
};

const stateLabels: Record<string, string> = {
  NEEDS_REVIEW: 'Awaiting independent review',
  PARTIAL: 'Partial failure · recovery available',
  INTERRUPTED: 'Interrupted · recovery required',
  COMPLETED: 'Completed',
  NO_SHORTAGE: 'No shortage',
  INVESTIGATING: 'Investigating',
  PENDING: 'Pending · not started',
  APPROVED: 'Approved',
  REJECTED: 'Rejected',
  NO_SHORTAGE_CASE: 'No shortage',
};

function label(state: string) {
  return stateLabels[state] ?? state.replaceAll('_', ' ');
}

async function request<T>(url: string, body?: object, key?: string): Promise<T> {
  const response = await fetch(url, {
    method: body === undefined ? 'GET' : 'POST',
    headers: {
      ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
      ...(key ? { 'Idempotency-Key': key } : {}),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok)
    throw new Error(typeof data.detail === 'string' ? data.detail : 'The batch request was rejected.');
  return data;
}

function detailValue(value: unknown): string {
  if (Array.isArray(value)) return value.join(', ');
  if (value && typeof value === 'object')
    return Object.entries(value as Record<string, unknown>)
      .map(([key, nested]) => `${key} ${detailValue(nested)}`)
      .join(', ');
  return String(value);
}

function eventDetail(event: BatchEvent) {
  const entries = Object.entries(event.detail);
  return entries
    .filter(([, value]) => value !== null && value !== undefined)
    .map(([key, value]) => `${key}: ${detailValue(value)}`)
    .join(' · ');
}

function CaseCard({
  batch,
  item,
  reviewer,
  setReviewer,
  busy,
  decide,
  revise,
}: {
  batch: Batch;
  item: BatchCase;
  reviewer: string;
  setReviewer: (value: string) => void;
  busy: boolean;
  decide: (item: BatchCase, decision: 'approve' | 'reject') => void;
  revise: (item: BatchCase) => void;
}) {
  return (
    <section className={`batch-case state-${item.state.toLowerCase()}`} data-testid={'case-' + item.alias}>
      <div className="case-head">
        <div>
          <small>Quote {item.alias}</small>
          <h2>{item.supplier}</h2>
          <small>
            {item.quote_revision} · {item.lines.length} shortage line{item.lines.length === 1 ? '' : 's'} · total{' '}
            {item.total_shortage} pcs · attempt {item.attempts}
          </small>
        </div>
        <span className={'case-badge ' + item.state.toLowerCase()}>{label(item.state)}</span>
      </div>
      {item.lines.length > 0 ? (
        <table className="batch-lines">
          <thead>
            <tr>
              <th>Line</th>
              <th>Need</th>
              <th>Short</th>
            </tr>
          </thead>
          <tbody>
            {item.lines.map((line) => (
              <tr key={line.key}>
                <td>{line.key}</td>
                <td>{line.need}</td>
                <td>{line.shortage}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p className="batch-note">No shortage for this supplier in the selected lines.</p>
      )}
      {item.error && (
        <p className="case-error" role="alert">
          <TriangleAlert size={16} /> {item.error} at draft stage. Other suppliers are untouched; use Recover to retry
          only interrupted cases.
        </p>
      )}
      {item.draft && (
        <>
          <div className="draft-meta">
            <span>Version {item.draft.version}</span>
            <code>{item.draft.digest.slice(0, 18)}…</code>
          </div>
          <pre>{item.draft.content.body}</pre>
          {item.state === 'NEEDS_REVIEW' && (
            <div className="review batch-review">
              <input
                aria-label={`Reviewer ${item.alias}`}
                placeholder="Reviewer name"
                maxLength={64}
                value={reviewer}
                onChange={(event) => setReviewer(event.target.value)}
              />
              <button disabled={busy || !reviewer.trim()} onClick={() => decide(item, 'reject')}>
                Reject
              </button>
              <button className="primary" disabled={busy || !reviewer.trim()} onClick={() => decide(item, 'approve')}>
                <Check /> Approve {item.alias}
              </button>
            </div>
          )}
          {item.decision && (
            <p className="decision">
              {label(item.state)} · {item.decision.reviewer} · {item.decision.decision}
            </p>
          )}
          <div className="review batch-review">
            <button disabled={busy || !['NEEDS_REVIEW', 'APPROVED', 'REJECTED'].includes(item.state)} onClick={() => revise(item)}>
              Revise request
            </button>
            {item.export_ready && (
              <a href={`api/batches/${batch.id}/cases/${item.alias}/export`} data-testid={'export-' + item.alias}>
                <Download /> Download draft {item.alias}
              </a>
            )}
          </div>
        </>
      )}
    </section>
  );
}

export function BatchDesk({ runId }: { runId: string }) {
  const [preview, setPreview] = useState<BatchPreview | null>(null);
  const [batch, setBatch] = useState<Batch | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [reviewers, setReviewers] = useState<Record<string, string>>({});
  const [injectFault, setInjectFault] = useState(false);
  const pending = useRef({ value: '', key: '' });

  useEffect(() => {
    if (!/^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(runId)) {
      setError('Invalid FlowEngine batch run ID.');
      return;
    }
    request<BatchPreview>(`api/batch-flows/${runId}`)
      .then(async (info) => {
        setPreview(info);
        if (info.batch_id) setBatch(await request<Batch>(`api/batches/${info.batch_id}`));
      })
      .catch((err) => setError((err as Error).message));
  }, [runId]);

  async function run(action: () => Promise<Batch>) {
    setBusy(true);
    setError('');
    try {
      setBatch(await action());
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function start() {
    if (!preview) return;
    const value = JSON.stringify([runId, injectFault]);
    if (pending.current.value !== value) pending.current = { value, key: crypto.randomUUID() };
    void run(() =>
      request<Batch>(
        'api/batches',
        {
          flow_run_id: runId,
          quote_ids: preview.quote_ids,
          mode: 'rules',
          ...(injectFault ? { fault: { supplier: 'B', stage: 'draft' } } : {}),
        },
        pending.current.key,
      ),
    );
  }

  function decide(item: BatchCase, decision: 'approve' | 'reject') {
    if (!batch || !item.draft) return;
    const reviewer = (reviewers[item.alias] ?? '').trim();
    void run(() =>
      request<Batch>(`api/batches/${batch.id}/cases/${item.alias}/decision`, {
        version: item.version,
        digest: item.draft!.digest,
        reviewer,
        decision,
      }),
    );
  }

  function revise(item: BatchCase) {
    if (!batch || !item.draft) return;
    const topic = item.draft.content.body.includes('earliest delivery date') ? 'availability' : 'delivery';
    void run(() => request<Batch>(`api/batches/${batch.id}/cases/${item.alias}/drafts`, { version: item.version, topic }));
  }

  function recover() {
    if (!batch) return;
    void run(() => request<Batch>(`api/batches/${batch.id}/recover`, {}));
  }

  const flowBase =
    preview?.flowengine_public_url?.replace(/\/?$/, '/') ||
    (location.pathname.startsWith('/autoforge') ? '../flowengine/' : 'http://127.0.0.1:8450/');

  return (
    <>
      <header>
        <nav>
          <div className="brand">
            <Layers /> AutoForge
          </div>
          <span>Batch investigation</span>
          <small>{preview ? `${preview.project} · ${preview.revision}` : 'FlowEngine receipt'}</small>
        </nav>
      </header>
      <main>
        <div className="top">
          <h1>Batch investigation</h1>
          <a className="batch-back" href={`${flowBase}#${runId}`}>
            <ArrowLeft size={15} /> FlowEngine run
          </a>
        </div>
        {error && (
          <p role="alert" className="batch-error">
            {error}
          </p>
        )}
        {!preview && !error && <p role="status">Verifying the multi-line receipt…</p>}
        {preview && !batch && (
          <>
            <section className="batch-receipt">
              <h2>
                <ShieldCheck /> Verified multi-line receipt · {preview.line_keys.length} lines
              </h2>
              <p>
                {preview.project} · {preview.revision} · FlowEngine run <code>{preview.run_id}</code> · input digest{' '}
                <code>{preview.input_digest.slice(0, 23)}…</code>
              </p>
              <p className="batch-note">
                Each supplier gets an independent draft containing only its own shortage lines. Nothing is written
                until you start the batch.
              </p>
              <div className="preview-suppliers">
                {preview.suppliers.map((supplier) => (
                  <div key={supplier.alias} data-testid={'preview-' + supplier.alias}>
                    <strong>
                      Quote {supplier.alias} · {supplier.name} · {supplier.revision}
                    </strong>
                    <span>
                      {supplier.lines.length} shortage lines · {supplier.total_shortage} pcs total
                    </span>
                    <ul>
                      {supplier.lines.map((line) => (
                        <li key={line.key}>
                          Line {line.key}: {line.shortage} short of {line.need}
                        </li>
                      ))}
                    </ul>
                  </div>
                ))}
              </div>
              <label className="fault-toggle">
                <input
                  type="checkbox"
                  checked={injectFault}
                  disabled={busy}
                  onChange={(event) => {
                    setInjectFault(event.target.checked);
                    pending.current = { value: '', key: '' };
                  }}
                />
                <span>
                  Simulate Supplier B draft failure (recovery demo)
                  <small>Deterministic synthetic fault: B is interrupted, A still produces its draft.</small>
                </span>
              </label>
              <button className="primary batch-start" data-testid="start-batch" disabled={busy} onClick={start}>
                {busy ? 'Starting batch…' : 'Start batch investigation'}
              </button>
            </section>
          </>
        )}
        {batch && (
          <>
            <div className="batch-summary">
              <span className={'case-badge ' + batch.state.toLowerCase()} data-testid="batch-state">
                {label(batch.state)}
              </span>
              <small>
                {batch.flow.project} · {batch.flow.revision} · {batch.flow.line_keys.length} lines · Flow run{' '}
                <code>{batch.flow.run_id.slice(0, 8)}…</code>
              </small>
              <small>
                audit digest <code>{batch.audit_digest.slice(0, 23)}…</code>
              </small>
              <button disabled={busy} onClick={() => run(() => request<Batch>(`api/batches/${batch.id}`))}>
                <RefreshCw size={15} /> Refresh
              </button>
            </div>
            {batch.suppliers.some((item) => item.state === 'INTERRUPTED' || item.state === 'PENDING') && (
              <section className="batch-recover" data-testid="recover-panel">
                <TriangleAlert />
                <div>
                  <strong>
                    {batch.state === 'PARTIAL'
                      ? 'Partial failure: retry only interrupted supplier cases.'
                      : 'Batch stopped before every supplier was drafted: resume unstarted or interrupted cases.'}
                  </strong>
                  <small>
                    Completed drafts, approvals and revisions for other suppliers are kept unchanged.
                  </small>
                </div>
                <button className="primary" data-testid="recover-batch" disabled={busy} onClick={recover}>
                  Recover interrupted cases
                </button>
              </section>
            )}
            <div className="batch-grid">
              {batch.suppliers.map((item) => (
                <CaseCard
                  key={item.alias}
                  batch={batch}
                  item={item}
                  reviewer={reviewers[item.alias] ?? ''}
                  setReviewer={(value) => setReviewers((prev) => ({ ...prev, [item.alias]: value }))}
                  busy={busy}
                  decide={decide}
                  revise={revise}
                />
              ))}
            </div>
            <section className="batch-events">
              <h2>
                <History /> Batch audit trail
              </h2>
              <ol>
                {batch.events.map((event) => (
                  <li key={event.id} data-testid={'event-' + event.kind}>
                    <code>#{event.id}</code>
                    <b>{event.kind}</b>
                    <span>{event.alias ? `${event.alias} · ${event.supplier}` : 'Batch'}</span>
                    <small>{eventDetail(event)}</small>
                  </li>
                ))}
              </ol>
            </section>
          </>
        )}
      </main>
    </>
  );
}
