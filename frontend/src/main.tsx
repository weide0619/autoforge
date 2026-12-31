import { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import {
  Layers,
  ArrowUpRight,
  FileSpreadsheet,
  Check,
  ArrowRight,
  History,
  Download,
  ShieldCheck,
  TriangleAlert,
} from 'lucide-react';
import '@fontsource-variable/inter';
import './styles.css';
type Fact = {
  revision: string;
  ref: string;
  supplier: string;
  file: string;
  key: string;
  status: string;
  codes: string[];
  need: number;
  qty: number | null;
  shortage: number | null;
  rows: number[];
  bom_row: number;
  required: string;
  quoted: string;
  explanation: string;
  digest: string;
  run: number;
  packs: Record<string, unknown>[];
};
type Case = {
  id: string;
  version: number;
  question: string;
  mode: string;
  state: string;
  source: string;
  result?: {
    action: string;
    message: string;
    facts: Fact[];
    steps: Record<string, unknown>[];
    calls: { ms: number; usage: number | null }[];
  };
  draft?: { id: string; digest: string; content: { body: string; target: string; ref: string } };
  decision?: { reviewer: string };
  attempts: { error: string | null }[];
};
const demo = 'Draft a request for Supplier A line 004.';
const compare = 'Compare both suppliers on line 004. How many pieces are missing?';
const samples = [
  ['Compare quotes', compare],
  ['Split packs', 'Did Supplier A count line 005 twice?'],
  ['Part number', 'Check Supplier A on line 002.'],
  ['Replay an error', demo],
];
async function api(url: string, body?: object, key?: string): Promise<Case> {
  const response = await fetch(
    url,
    body
      ? {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', ...(key ? { 'Idempotency-Key': key } : {}) },
          body: JSON.stringify(body),
        }
      : {},
  );
  const result = await response.json();
  if (!response.ok)
    throw Error(typeof result.detail === 'string' ? result.detail : 'Check the submitted fields.');
  return result;
}
function App() {
  const [data, setData] = useState<Case>(),
    [query, setQuery] = useState(compare),
    [mode, setMode] = useState('rules');
  const [error, setError] = useState(''),
    [busy, setBusy] = useState(false),
    [selected, select] = useState(0),
    [name, setName] = useState('');
  const pending = useRef({ value: '', key: '' });
  const result = data?.result,
    fact = result?.facts[selected],
    draft = data?.draft;
  async function action(url: string, body?: object, key?: string) {
    setBusy(true);
    setError('');
    try {
      const next = await api(url, body, key);
      setData(next);
      select(0);
      setName('');
      setQuery(next.question);
      setMode(next.mode);
      history.replaceState(null, '', '#' + next.id);
      pending.current = { value: '', key: '' };
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }
  function ask(q = query, m = mode) {
    const value = JSON.stringify([q, m]);
    if (value !== pending.current.value) pending.current = { value, key: crypto.randomUUID() };
    action('/api/cases', { question: q, mode: m }, pending.current.key);
  }
  useEffect(() => {
    const id = location.hash.slice(1);
    if (/^[a-f0-9]{32}$/.test(id)) action('/api/cases/' + id);
    else ask();
  }, []);
  function decide(decision: string) {
    if (data && draft)
      action('/api/drafts/' + draft.id + '/decision', {
        reviewer: name,
        version: data.version,
        digest: draft.digest,
        decision,
      });
  }
  return (
    <>
      <header>
        <nav>
          <div className="brand">
            <Layers />
            AutoForge
          </div>
          <span>Procurement</span>
          <small>Atlas · REV-B</small>
        </nav>
      </header>
      <main>
        <div className="top">
          <h1>Quote investigation</h1>
          <select
            disabled={busy}
            aria-label="Mode"
            value={mode}
            onChange={(e) => {
              setMode(e.target.value);
              if (e.target.value === 'replay') setQuery(demo);
            }}
          >
            <option value="rules">Rules · offline</option>
            <option value="local">Local AI · Qwen 3B</option>
            <option value="replay">Error replay</option>
          </select>
        </div>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            ask();
          }}
        >
          <textarea
            maxLength={500}
            aria-label="Question"
            value={query}
            disabled={busy || mode === 'replay'}
            onChange={(e) => setQuery(e.target.value)}
          />
          <button className="primary" disabled={!query.trim() || busy}>
            {busy ? 'Checking…' : 'Investigate'}
            <ArrowRight />
          </button>
        </form>
        <div className="samples">
          {samples.map(([title, q]) => (
            <button
              key={title}
              disabled={busy}
              onClick={() => ask(q, q === demo ? 'replay' : mode === 'local' ? 'local' : 'rules')}
            >
              {title}
              <ArrowUpRight />
            </button>
          ))}
        </div>
        {error && (
          <p role="alert">
            {error} {data && <button onClick={() => action('/api/cases/' + data.id)}>Reload case</button>}
          </p>
        )}
        {data?.state === 'INTERRUPTED' && (
          <section>
            <h2>Investigation interrupted</h2>
            <p>
              Check that Ollama is running with qwen2.5:3b. A retry starts a new attempt using the saved
              snapshot.
            </p>
            <button
              disabled={busy}
              onClick={() => action('/api/cases/' + data.id + '/resume', { version: data.version })}
            >
              Resume
            </button>
          </section>
        )}
        {data?.state === 'INVESTIGATING' && (
          <button onClick={() => action('/api/cases/' + data.id)}>Refresh investigation</button>
        )}
        {data && result && (
          <div className="layout">
            <div>
              <section>
                <div className="row">
                  <h2>Findings</h2>
                  <small>
                    {data.mode} · {data.source}
                  </small>
                </div>
                <div className="question">{data.question}</div>
                <p className="message">
                  {result.action === 'BLOCK_WRITE' || result.action === 'REVIEW' ? (
                    <TriangleAlert />
                  ) : (
                    <ShieldCheck />
                  )}
                  {result.message}
                </p>
                {result.facts.length > 0 && (
                  <>
                    <div className="grid labels">
                      <span>Supplier</span>
                      <span>Needed</span>
                      <span>Quoted</span>
                      <span>Short</span>
                    </div>
                    {result.facts.map((f, i) => (
                      <button
                        key={f.ref}
                        className="grid quote"
                        aria-pressed={i === selected}
                        onClick={() => {
                          select(i);
                          if (innerWidth < 850) document.querySelector('aside')?.scrollIntoView();
                        }}
                      >
                        <b>{f.supplier}</b>
                        <span>{f.need}</span>
                        <span>{f.qty ?? '—'}</span>
                        <strong>{f.shortage ?? '—'}</strong>
                      </button>
                    ))}
                  </>
                )}
              </section>
              {draft && (
                <section>
                  <div className="row">
                    <h2>Follow-up draft</h2>
                    <small>Version {data.version}</small>
                  </div>
                  <pre>{draft.content.body}</pre>
                  {data.state === 'NEEDS_REVIEW' ? (
                    <div className="review">
                      <input
                        aria-label="Reviewer"
                        placeholder="Reviewer name"
                        maxLength={64}
                        value={name}
                        onChange={(e) => setName(e.target.value)}
                      />
                      <button disabled={busy || !name.trim()} onClick={() => decide('reject')}>
                        Reject
                      </button>
                      <button
                        className="primary"
                        disabled={busy || !name.trim()}
                        onClick={() => decide('approve')}
                      >
                        <Check />
                        Approve
                      </button>
                    </div>
                  ) : (
                    <p>
                      {data.state} · {data.decision?.reviewer}
                    </p>
                  )}
                  <div className="review">
                    <button
                      disabled={busy}
                      onClick={() =>
                        action('/api/cases/' + data.id + '/drafts', {
                          version: data.version,
                          topic: draft.content.body.includes('earliest') ? 'availability' : 'delivery',
                        })
                      }
                    >
                      Revise request
                    </button>
                    {data.state === 'APPROVED' && (
                      <a href={'/api/drafts/' + draft.id + '/export'}>
                        <Download />
                        Download draft
                      </a>
                    )}
                  </div>
                </section>
              )}
              <section className="trace">
                <h2>
                  <History />
                  Execution log
                </h2>
                {result.steps.map((s, i) => (
                  <div className="step" key={i}>
                    <b>{String(s.tool).replaceAll('_', ' ')}</b>
                    <span>
                      {s.accepted === false
                        ? 'Mismatch · blocked'
                        : s.accepted
                          ? 'Matched source'
                          : String(
                              s.reason || s.key || s.ref || (s.args as { action?: string })?.action || '',
                            )}
                    </span>
                  </div>
                ))}
                {result.calls.map((c, i) => (
                  <small key={i}>
                    Call {i + 1} · {c.ms} ms · {c.usage ?? 'unknown'} tokens{' '}
                  </small>
                ))}
              </section>
            </div>
            <aside>
              {fact && (
                <section>
                  <h2>
                    <FileSpreadsheet />
                    Source evidence
                  </h2>
                  <h3>{fact.file}</h3>
                  <small>
                    Quote {fact.revision} · Audit {fact.run}
                  </small>
                  <div className="block">
                    <small>Line {fact.key}</small>
                    <h3>Row {fact.rows.join(' + ') || 'unavailable'}</h3>
                    <p>{fact.explanation}</p>
                  </div>
                  <dl>
                    {[
                      ['BOM row', fact.bom_row],
                      ['Required MPN', fact.required],
                      ['Quoted MPN', fact.quoted ?? '—'],
                      ['Source status', fact.status],
                    ].map(([k, v]) => (
                      <div key={k}>
                        <dt>{k}</dt>
                        <dd>{v}</dd>
                      </div>
                    ))}
                  </dl>
                  {fact.codes.map((code) => (
                    <code key={code}>{code}</code>
                  ))}
                  <details>
                    <summary>Extracted rows & snapshot hash</summary>
                    <pre>
                      {JSON.stringify(fact.packs, null, 2)}
                      {'\n'}
                      {fact.digest}
                    </pre>
                  </details>
                </section>
              )}
            </aside>
          </div>
        )}
      </main>
    </>
  );
}
createRoot(document.getElementById('root')!).render(<App />);
