"""The record: runs, every step, and every human decision. Steps and decisions can only be added,
and a finished run can't be altered; the database itself refuses anything else."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, request_id TEXT NOT NULL, model TEXT NOT NULL, started TEXT NOT NULL,
  finished TEXT, status TEXT NOT NULL DEFAULT 'running', ruling TEXT, facts TEXT, flags TEXT, note TEXT,
  steps INTEGER, tokens_in INTEGER, tokens_out INTEGER, cost_usd REAL, seconds REAL);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES runs(id), at TEXT NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS decisions(id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES runs(id), at TEXT NOT NULL, reviewer TEXT NOT NULL,
  action TEXT NOT NULL CHECK(action IN ('approve','change','reject')), final_answer TEXT, note TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS runs_fixed BEFORE UPDATE ON runs WHEN OLD.status <> 'running' BEGIN SELECT RAISE(ABORT,'a finished run cannot be changed'); END;
CREATE TRIGGER IF NOT EXISTS runs_kept BEFORE DELETE ON runs BEGIN SELECT RAISE(ABORT,'runs cannot be deleted'); END;
CREATE TRIGGER IF NOT EXISTS events_fixed BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT,'steps cannot be changed'); END;
CREATE TRIGGER IF NOT EXISTS events_kept BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT,'steps cannot be deleted'); END;
CREATE TRIGGER IF NOT EXISTS decisions_fixed BEFORE UPDATE ON decisions BEGIN SELECT RAISE(ABORT,'decisions cannot be changed'); END;
CREATE TRIGGER IF NOT EXISTS decisions_kept BEFORE DELETE ON decisions BEGIN SELECT RAISE(ABORT,'decisions cannot be deleted'); END;
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def _db():
    config.RECORDS.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(config.RECORDS, timeout=20)
    db.row_factory = sqlite3.Row
    try:
        db.executescript(_SCHEMA)
        with db:
            yield db
    finally:
        db.close()


def start(request_id: str, model: str) -> int:
    with _db() as db:
        return db.execute("INSERT INTO runs(request_id,model,started) VALUES(?,?,?)", (request_id, model, _now())).lastrowid


def event(run_id: int, kind: str, data: dict) -> None:
    with _db() as db:
        db.execute("INSERT INTO events(run_id,at,kind,data) VALUES(?,?,?,?)", (run_id, _now(), kind, json.dumps(data, ensure_ascii=False)))


def finish(run_id: int, status: str, *, ruling=None, facts=None, flags=None, note="", steps=0, tokens_in=0, tokens_out=0, cost_usd=0.0, seconds=0.0) -> None:
    with _db() as db:
        db.execute("UPDATE runs SET finished=?,status=?,ruling=?,facts=?,flags=?,note=?,steps=?,tokens_in=?,tokens_out=?,cost_usd=?,seconds=? WHERE id=?",
                   (_now(), status, json.dumps(ruling, ensure_ascii=False) if ruling else None, json.dumps(facts or []), json.dumps(flags or []),
                    note, steps, tokens_in, tokens_out, cost_usd, seconds, run_id))


def decide(run_id: int, reviewer: str, action: str, note: str = "", final_answer: str | None = None) -> None:
    """Record a person's decision. Approving keeps the drafted answer; changing or rejecting needs a reason."""
    run_ = run(run_id)
    if not run_ or run_["status"] not in ("ready", "escalated"):
        raise ValueError("This run is not waiting for a decision.")
    if latest_decision(run_id):
        raise ValueError("This run already has a decision.")
    if not reviewer.strip():
        raise ValueError("Enter your name.")
    if action == "approve":
        if not run_["ruling"]:
            raise ValueError("There is no drafted answer to approve. Set the answer yourself.")
        final_answer = run_["ruling"]["answer"]
    elif not note.strip():
        raise ValueError("Say why.")
    if action == "change" and final_answer not in ("yes", "no", "only_if"):
        raise ValueError("Pick the new answer.")
    with _db() as db:
        db.execute("INSERT INTO decisions(run_id,at,reviewer,action,final_answer,note) VALUES(?,?,?,?,?,?)",
                   (run_id, _now(), reviewer.strip(), action, None if action == "reject" else final_answer, note.strip()))


def _run(row) -> dict:
    r = dict(row)
    for k in ("ruling", "facts", "flags"):
        r[k] = json.loads(r[k]) if r[k] else ([] if k != "ruling" else None)
    return r


def run(run_id: int) -> dict | None:
    with _db() as db:
        row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    return _run(row) if row else None


def runs(request_id: str | None = None) -> list[dict]:
    with _db() as db:
        rows = db.execute("SELECT * FROM runs " + ("WHERE request_id=? " if request_id else "") + "ORDER BY id DESC",
                          (request_id,) if request_id else ()).fetchall()
    return [_run(r) for r in rows]


def events(run_id: int) -> list[dict]:
    with _db() as db:
        return [{**dict(r), "data": json.loads(r["data"])} for r in db.execute("SELECT * FROM events WHERE run_id=? ORDER BY id", (run_id,))]


def latest_decision(run_id: int) -> dict | None:
    with _db() as db:
        row = db.execute("SELECT * FROM decisions WHERE run_id=? ORDER BY id DESC LIMIT 1", (run_id,)).fetchone()
    return dict(row) if row else None


def close_interrupted() -> None:
    """At start-up: a run still marked 'running' was cut off."""
    with _db() as db:
        db.execute("UPDATE runs SET status='failed', finished=?, note='The program stopped before this run finished.' WHERE status='running'", (_now(),))
