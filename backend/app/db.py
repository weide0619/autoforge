import hashlib
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from .reports import ROOT

MODEL_TOOLS = ("plan", "verify")


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


_write_lock = threading.RLock()


@contextmanager
def connect(write=False):
    path = Path(os.environ.get("AUTOFORGE_DB", ROOT / "data/cases.db"))
    path.parent.mkdir(exist_ok=True, parents=True)
    db = sqlite3.connect(path, timeout=8)
    db.row_factory = sqlite3.Row
    if write:
        _write_lock.acquire()
    try:
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
    finally:
        db.close()
        if write:
            _write_lock.release()


def initialize():
    with connect() as db:
        db.commit()
        db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS cases(
            id TEXT PRIMARY KEY, request_key TEXT UNIQUE NOT NULL, fingerprint TEXT NOT NULL,
            question TEXT NOT NULL,mode TEXT NOT NULL,state TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1,
            source TEXT NOT NULL, snapshot TEXT NOT NULL, result TEXT,created_at INTEGER DEFAULT(unixepoch()));
        CREATE TABLE IF NOT EXISTS attempts(
            case_id TEXT REFERENCES cases, version INTEGER, state TEXT NOT NULL, calls TEXT, error TEXT,
            PRIMARY KEY(case_id,version));
        CREATE TABLE IF NOT EXISTS drafts(
            id TEXT PRIMARY KEY,case_id TEXT REFERENCES cases, revision INTEGER, content TEXT NOT NULL,
            digest TEXT NOT NULL, UNIQUE(case_id,revision));
        CREATE TABLE IF NOT EXISTS decisions(
            draft_id TEXT PRIMARY KEY REFERENCES drafts,reviewer TEXT NOT NULL,decision TEXT NOT NULL,
            digest TEXT NOT NULL,created_at INTEGER DEFAULT(unixepoch()));
        CREATE TABLE IF NOT EXISTS steps(
            case_id TEXT REFERENCES cases, attempt INTEGER, step INTEGER,
            tool TEXT NOT NULL, tool_version TEXT NOT NULL,
            request_digest TEXT NOT NULL, input_digest TEXT NOT NULL,
            state TEXT NOT NULL, result TEXT, tokens INTEGER, reserved INTEGER NOT NULL DEFAULT 0,
            reused INTEGER NOT NULL DEFAULT 0, error TEXT,
            started_at INTEGER DEFAULT(unixepoch()), ended_at INTEGER,
            PRIMARY KEY(case_id,attempt,step));
        CREATE TABLE IF NOT EXISTS batches(
            id TEXT PRIMARY KEY, request_key TEXT UNIQUE NOT NULL, fingerprint TEXT NOT NULL,
            flow_run_id TEXT UNIQUE NOT NULL, snapshot_digest TEXT NOT NULL, source TEXT NOT NULL,
            snapshot TEXT NOT NULL, flow_receipt TEXT NOT NULL, state TEXT NOT NULL,
            created_at INTEGER DEFAULT(unixepoch()));
        CREATE TABLE IF NOT EXISTS batch_cases(
            batch_id TEXT NOT NULL REFERENCES batches, alias TEXT NOT NULL, supplier TEXT NOT NULL,
            lines_json TEXT NOT NULL, state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
            version INTEGER NOT NULL DEFAULT 1, draft_id TEXT, draft_json TEXT, draft_digest TEXT,
            decision TEXT, reviewer TEXT, decision_digest TEXT, decided_at INTEGER, error TEXT,
            updated_at INTEGER DEFAULT(unixepoch()), PRIMARY KEY(batch_id, alias));
        CREATE TABLE IF NOT EXISTS batch_events(
            id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id TEXT NOT NULL REFERENCES batches,
            kind TEXT NOT NULL, alias TEXT, supplier TEXT, detail TEXT NOT NULL,
            created_at INTEGER DEFAULT(unixepoch()));
        CREATE INDEX IF NOT EXISTS batch_event_idx ON batch_events(batch_id, id);
        """)
        db.execute("UPDATE cases SET state='INTERRUPTED' WHERE state='INVESTIGATING'")
        db.execute(
            "UPDATE attempts SET state='INTERRUPTED',error='Restarted, usage unknown' WHERE state='INVESTIGATING'"
        )
        db.execute(
            "UPDATE steps SET state='UNKNOWN',error='Interrupted before completion',ended_at=unixepoch() WHERE state='INTENT'"
        )
        columns = {row["name"] for row in db.execute("PRAGMA table_info(cases)")}
        for name in ("flow_run_id", "flow_digest", "flow_receipt"):
            if name not in columns:
                db.execute(f"ALTER TABLE cases ADD COLUMN {name} TEXT")


class StepLog:
    """Durable step journal for one attempt.

    Each model call is written as INTENT before the request leaves the process
    and completed afterwards. A later attempt reuses a DONE result only when the
    tool, tool version, request digest and snapshot digest all match.
    """

    def __init__(self, case_id, attempt, snapshot):
        self.case_id = case_id
        self.attempt = attempt
        self.snapshot_digest = digest(snapshot)
        with connect() as db:
            row = db.execute("SELECT coalesce(max(step),0) FROM steps WHERE case_id=?", (case_id,)).fetchone()
            self.next = row[0]

    def _keys(self, tool, version, request, inputs):
        return digest([tool, version, request]), digest([self.snapshot_digest, inputs])

    def cached(self, tool, version, request, inputs):
        request_digest, input_digest = self._keys(tool, version, request, inputs)
        with connect() as db:
            row = db.execute(
                "SELECT result FROM steps WHERE case_id=? AND tool=? AND tool_version=? AND request_digest=?"
                " AND input_digest=? AND state='DONE' AND result IS NOT NULL ORDER BY attempt DESC, step DESC LIMIT 1",
                (self.case_id, tool, version, request_digest, input_digest),
            ).fetchone()
        return row["result"] if row else None

    def begin(self, tool, version, request, inputs, reserved=0):
        request_digest, input_digest = self._keys(tool, version, request, inputs)
        with connect(True) as db:
            self.next += 1
            step = self.next
            db.execute(
                "INSERT INTO steps(case_id,attempt,step,tool,tool_version,request_digest,input_digest,state,reserved)"
                " VALUES(?,?,?,?,?,?,?,'INTENT',?)",
                (self.case_id, self.attempt, step, tool, version, request_digest, input_digest, reserved),
            )
        return step

    def complete(self, step, result, tokens=None, reserved=None, reused=False):
        with connect(True) as db:
            db.execute(
                "UPDATE steps SET state='DONE',result=?,tokens=?,reserved=coalesce(?,reserved),reused=?,"
                "ended_at=unixepoch() WHERE case_id=? AND attempt=? AND step=?",
                (result, tokens, reserved, 1 if reused else 0, self.case_id, self.attempt, step),
            )

    def fail(self, step, error, tokens=None, reserved=None):
        with connect(True) as db:
            db.execute(
                "UPDATE steps SET state='FAILED',error=?,tokens=?,reserved=coalesce(?,reserved),"
                "ended_at=unixepoch() WHERE case_id=? AND attempt=? AND step=?",
                (error, tokens, reserved, self.case_id, self.attempt, step),
            )

    def record_reuse(self, tool, version, request, inputs, result):
        step = self.begin(tool, version, request, inputs, reserved=0)
        self.complete(step, result, tokens=0, reused=True)
        return step


def budget_used(db, case_id):
    """Cumulative model calls and reserved bytes across every attempt of a case."""
    row = db.execute(
        "SELECT count(*), coalesce(sum(reserved),0) FROM steps WHERE case_id=? AND tool IN ('plan','verify')"
        " AND state IN ('INTENT','DONE','FAILED','UNKNOWN')",
        (case_id,),
    ).fetchone()
    return row[0], row[1]


def save_draft(db, case_id, version, content, snapshot):

    signature = digest([case_id, version, content, digest(snapshot)])
    db.execute(
        "INSERT INTO drafts VALUES(?,?,?,?,?)", (uuid4().hex, case_id, version, encode(content), signature)
    )


def view(db, row):
    case = dict(row)
    for field in ("snapshot", "fingerprint", "request_key"):
        case.pop(field)
    receipt = case.pop("flow_receipt", None)
    case["flow"] = json.loads(receipt) if receipt else None
    case["result"] = json.loads(case["result"]) if case["result"] else None
    draft = db.execute(
        "SELECT * FROM drafts WHERE case_id=? ORDER BY revision DESC LIMIT 1", (row["id"],)
    ).fetchone()
    if draft:
        case["draft"] = dict(draft) | {"content": json.loads(draft["content"])}
        decision = db.execute("SELECT * FROM decisions WHERE draft_id=?", (draft["id"],)).fetchone()
        if decision:
            case["decision"] = dict(decision)
    case["attempts"] = [
        dict(a)
        for a in db.execute(
            "SELECT version,state,error FROM attempts WHERE case_id=? ORDER BY version", (row["id"],)
        )
    ]
    case["steps"] = [
        dict(s)
        for s in db.execute(
            "SELECT attempt,step,tool,tool_version,state,tokens,reserved,reused,error FROM steps"
            " WHERE case_id=? ORDER BY attempt,step",
            (row["id"],),
        )
    ]
    return case


def linked_case(db, run_id, flow_digest):
    """Return the case already bound to this FlowEngine run and snapshot, if any."""
    return db.execute(
        "SELECT * FROM cases WHERE flow_run_id=? AND flow_digest=?", (run_id, flow_digest)
    ).fetchone()
