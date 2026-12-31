import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from .reports import ROOT


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


@contextmanager
def connect(write=False):
    path = Path(os.environ.get("AUTOFORGE_DB", ROOT / "data/cases.db"))
    path.parent.mkdir(exist_ok=True, parents=True)
    db = sqlite3.connect(path, timeout=8)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
    finally:
        db.close()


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
        """)
        db.execute("UPDATE cases SET state='INTERRUPTED' WHERE state='INVESTIGATING'")
        db.execute(
            "UPDATE attempts SET state='INTERRUPTED',error='Restarted, usage unknown' WHERE state='INVESTIGATING'"
        )


def save_draft(db, case_id, version, content, snapshot):

    signature = digest([case_id, version, content, digest(snapshot)])
    db.execute(
        "INSERT INTO drafts VALUES(?,?,?,?,?)", (uuid4().hex, case_id, version, encode(content), signature)
    )


def view(db, row):
    case = dict(row)
    for field in ("snapshot", "fingerprint", "request_key"):
        case.pop(field)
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
    return case
