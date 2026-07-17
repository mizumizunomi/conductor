"""SQLite-backed run history — survives backend restarts.

A "job" here is one orchestration run (a chat turn, an agent invocation, an
orchestrator plan). Two tables: `jobs` holds a full snapshot of each run so it
can be re-shown after a restart, and `job_events` holds every log line with a
timestamp so a run's transcript can be browsed for any time range. Each call
opens its own short-lived connection — writes are infrequent and SQLite handles
that fine for a single-user local app.
"""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Optional

from . import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    params TEXT,
    status TEXT NOT NULL,
    logs TEXT,
    steps TEXT,
    activity TEXT,
    plan TEXT,
    counts TEXT,
    result TEXT,
    error TEXT,
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL,
    conversation_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_created_at ON jobs(created_at);
-- idx_jobs_conversation is created AFTER the migration adds the column (below),
-- because an existing jobs table won't have conversation_id yet at this point.

CREATE TABLE IF NOT EXISTS job_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    ts REAL NOT NULL,
    kind TEXT NOT NULL,
    message TEXT
);
CREATE INDEX IF NOT EXISTS idx_job_events_job_id ON job_events(job_id);
CREATE INDEX IF NOT EXISTS idx_job_events_ts ON job_events(ts);

-- A conversation is a thread: an ordered series of runs that share context, so
-- the agent sees the earlier turns (Claude/Codex-web style). Runs point at one
-- via jobs.conversation_id.
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    archived_at REAL,
    pinned INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_conversations_updated ON conversations(updated_at);

CREATE TABLE IF NOT EXISTS knowledge_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    evidence TEXT NOT NULL,
    confidence REAL NOT NULL,
    human_verdict TEXT,
    human_note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    created_at REAL NOT NULL,
    reviewed_at REAL,
    UNIQUE(run_id, agent_id)
);
CREATE INDEX IF NOT EXISTS idx_knowledge_status_created
ON knowledge_candidates(status, created_at DESC);

CREATE TABLE IF NOT EXISTS run_evaluations (
    run_id TEXT PRIMARY KEY,
    verdict TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
"""


@contextmanager
def _connect():
    conn = sqlite3.connect(config.HISTORY_DB, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db() -> None:
    config.HISTORY_DB.parent.mkdir(parents=True, exist_ok=True)
    with _connect() as conn:
        conn.executescript(_SCHEMA)
        # Migration: an older jobs table has no conversation_id column. Add it
        # so existing DBs (Roman already has run history) keep working. CREATE
        # TABLE IF NOT EXISTS won't alter an existing table, so do it explicitly.
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)")}
        if "conversation_id" not in cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN conversation_id TEXT")
        if "activity" not in cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN activity TEXT")
        if "plan" not in cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN plan TEXT")
        knowledge_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(knowledge_candidates)")
        }
        if "human_verdict" not in knowledge_cols:
            conn.execute("ALTER TABLE knowledge_candidates ADD COLUMN human_verdict TEXT")
        if "human_note" not in knowledge_cols:
            conn.execute(
                "ALTER TABLE knowledge_candidates ADD COLUMN human_note TEXT NOT NULL DEFAULT ''"
            )
        # Backfill candidates that predate the feedback columns. Accepted and
        # rejected rows keep their explicit review state; only pending evidence
        # from a negatively reviewed run is quarantined.
        conn.execute(
            """
            UPDATE knowledge_candidates
            SET human_verdict=(SELECT verdict FROM run_evaluations WHERE run_id=knowledge_candidates.run_id),
                human_note=COALESCE((SELECT note FROM run_evaluations WHERE run_id=knowledge_candidates.run_id), '')
            WHERE EXISTS (SELECT 1 FROM run_evaluations WHERE run_id=knowledge_candidates.run_id)
            """
        )
        conn.execute(
            """
            UPDATE knowledge_candidates
            SET status='invalidated', reviewed_at=COALESCE(reviewed_at, ?)
            WHERE status='pending' AND human_verdict='needs_work'
            """,
            (time.time(),),
        )
        # Safe for both paths: new DB (column from CREATE TABLE) and migrated DB.
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_jobs_conversation "
            "ON jobs(conversation_id)"
        )
        conv_cols = {r["name"] for r in conn.execute("PRAGMA table_info(conversations)")}
        if "archived_at" not in conv_cols:
            conn.execute("ALTER TABLE conversations ADD COLUMN archived_at REAL")
        if "pinned" not in conv_cols:
            conn.execute("ALTER TABLE conversations ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0")


def import_legacy_runs() -> int:
    """Place pre-thread runs into one visible conversation, once.

    Phase 14 preserved old rows but left conversation_id NULL, which made them
    disappear from the thread-only UI. This migration keeps every run visible.
    """
    conv_id = "legacy-import"
    with _connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n, MIN(created_at) AS first, MAX(created_at) AS last "
            "FROM jobs WHERE conversation_id IS NULL"
        ).fetchone()
        count = int(row["n"] or 0)
        if not count:
            return 0
        first = float(row["first"] or time.time())
        last = float(row["last"] or first)
        conn.execute(
            "INSERT INTO conversations (id,title,created_at,updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET updated_at=excluded.updated_at",
            (conv_id, "Импортированная история", first, last),
        )
        conn.execute(
            "UPDATE jobs SET conversation_id=? WHERE conversation_id IS NULL",
            (conv_id,),
        )
        return count


def upsert_job(job: Any) -> None:
    """Write a full snapshot of `job` (a jobs.Job) into the jobs table."""
    snap = job.to_dict()
    # conversation_id rides in params (set from the ChatRequest); mirror it into
    # its own column so a thread's runs can be queried without JSON scanning.
    conversation_id = (snap.get("params") or {}).get("conversation_id")
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO jobs (id, type, params, status, logs, steps, activity, plan, counts, result,
                              error, created_at, started_at, finished_at, conversation_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                status=excluded.status,
                logs=excluded.logs,
                steps=excluded.steps,
                activity=excluded.activity,
                plan=excluded.plan,
                counts=excluded.counts,
                result=excluded.result,
                error=excluded.error,
                started_at=excluded.started_at,
                finished_at=excluded.finished_at,
                conversation_id=excluded.conversation_id
            """,
            (
                snap["id"],
                snap["type"],
                json.dumps(snap["params"]),
                snap["status"],
                json.dumps(snap["logs"]),
                json.dumps(snap["steps"]),
                json.dumps(snap["activity"]),
                json.dumps(snap["plan"]),
                json.dumps(snap["counts"]),
                json.dumps(snap["result"]),
                snap["error"],
                snap["created_at"],
                snap["started_at"],
                snap["finished_at"],
                conversation_id,
            ),
        )


def add_event(job_id: str, kind: str, message: str) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO job_events (job_id, ts, kind, message) VALUES (?, ?, ?, ?)",
            (job_id, time.time(), kind, message),
        )


def _knowledge_row(row: sqlite3.Row | None) -> Optional[dict]:
    if row is None:
        return None
    return {
        "id": row["id"],
        "run_id": row["run_id"],
        "agent_id": row["agent_id"],
        "kind": row["kind"],
        "title": row["title"],
        "content": row["content"],
        "evidence": json.loads(row["evidence"] or "[]"),
        "confidence": row["confidence"],
        "human_verdict": row["human_verdict"],
        "human_note": row["human_note"],
        "status": row["status"],
        "created_at": row["created_at"],
        "reviewed_at": row["reviewed_at"],
    }


def create_knowledge_candidate(candidate: dict) -> dict:
    """Insert one learning proposal per run/agent and return the durable row."""
    with _connect() as conn:
        evaluation = conn.execute(
            "SELECT verdict, note FROM run_evaluations WHERE run_id=?",
            (candidate["run_id"],),
        ).fetchone()
        verdict = evaluation["verdict"] if evaluation else None
        note = evaluation["note"] if evaluation else ""
        status = "invalidated" if verdict == "needs_work" else "pending"
        conn.execute(
            """
            INSERT OR IGNORE INTO knowledge_candidates
                (run_id, agent_id, kind, title, content, evidence, confidence,
                 human_verdict, human_note, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                candidate["run_id"],
                candidate["agent_id"],
                candidate["kind"],
                candidate["title"],
                candidate["content"],
                json.dumps(candidate.get("evidence") or []),
                float(candidate.get("confidence") or 0),
                verdict,
                str(note or "")[:2_000],
                status,
                time.time(),
            ),
        )
        row = conn.execute(
            "SELECT * FROM knowledge_candidates WHERE run_id=? AND agent_id=?",
            (candidate["run_id"], candidate["agent_id"]),
        ).fetchone()
    return _knowledge_row(row) or {}


def get_knowledge_candidate(candidate_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM knowledge_candidates WHERE id=?", (candidate_id,)
        ).fetchone()
    return _knowledge_row(row)


def list_knowledge_candidates(
    *, status: str = "pending", agent_id: str | None = None, limit: int = 100
) -> list[dict]:
    clauses = ["status = ?"]
    params: list[Any] = [status]
    if agent_id:
        clauses.append("agent_id = ?")
        params.append(agent_id)
    params.append(max(1, min(int(limit), 500)))
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM knowledge_candidates WHERE {' AND '.join(clauses)} "
            "ORDER BY created_at DESC LIMIT ?",
            params,
        ).fetchall()
    return [_knowledge_row(row) or {} for row in rows]


def knowledge_candidates_for_run(run_id: str) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM knowledge_candidates WHERE run_id=? ORDER BY created_at",
            (str(run_id),),
        ).fetchall()
    return [_knowledge_row(row) or {} for row in rows]


def review_knowledge_candidate(candidate_id: int, status: str) -> dict:
    if status not in {"accepted", "rejected"}:
        raise ValueError("invalid knowledge review status")
    with _connect() as conn:
        conn.execute(
            "UPDATE knowledge_candidates SET status=?, reviewed_at=? WHERE id=?",
            (status, time.time(), candidate_id),
        )
        row = conn.execute(
            "SELECT * FROM knowledge_candidates WHERE id=?", (candidate_id,)
        ).fetchone()
    result = _knowledge_row(row)
    if result is None:
        raise ValueError("knowledge candidate not found")
    return result


def save_run_evaluation(run_id: str, verdict: str, note: str = "") -> dict:
    if verdict not in {"useful", "needs_work"}:
        raise ValueError("invalid run verdict")
    now = time.time()
    bounded_note = str(note or "")[:2_000]
    with _connect() as conn:
        run = conn.execute("SELECT status FROM jobs WHERE id=?", (run_id,)).fetchone()
        if run is None:
            raise ValueError("run not found")
        if run["status"] not in {"done", "error", "cancelled"}:
            raise ValueError("an active run cannot be evaluated")
        conn.execute(
            """
            INSERT INTO run_evaluations (run_id, verdict, note, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(run_id) DO UPDATE SET
                verdict=excluded.verdict,
                note=excluded.note,
                updated_at=excluded.updated_at
            """,
            (run_id, verdict, bounded_note, now, now),
        )
        # Human outcome feedback is a hard gate for automated learning. A
        # negative verdict quarantines only still-pending proposals; a later
        # correction to Useful restores those proposals for explicit review.
        conn.execute(
            "UPDATE knowledge_candidates SET human_verdict=?, human_note=? WHERE run_id=?",
            (verdict, bounded_note, run_id),
        )
        if verdict == "needs_work":
            conn.execute(
                "UPDATE knowledge_candidates SET status='invalidated', reviewed_at=? "
                "WHERE run_id=? AND status='pending'",
                (now, run_id),
            )
        else:
            conn.execute(
                "UPDATE knowledge_candidates SET status='pending', reviewed_at=NULL "
                "WHERE run_id=? AND status='invalidated'",
                (run_id,),
            )
        row = conn.execute(
            "SELECT * FROM run_evaluations WHERE run_id=?", (run_id,)
        ).fetchone()
    return dict(row)


def get_run_evaluation(run_id: str) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM run_evaluations WHERE run_id=?", (run_id,)
        ).fetchone()
    return dict(row) if row else None


def list_run_evaluations(limit: int = 2_000) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM run_evaluations ORDER BY updated_at DESC LIMIT ?",
            (max(1, min(int(limit), 10_000)),),
        ).fetchall()
    return [dict(row) for row in rows]


def get_job(job_id: str) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if not row:
        return None
    return {
        "id": row["id"],
        "type": row["type"],
        "params": json.loads(row["params"] or "{}"),
        "status": row["status"],
        "logs": json.loads(row["logs"] or "[]"),
        "steps": json.loads(row["steps"] or "[]"),
        "activity": json.loads(row["activity"] or "[]"),
        "plan": json.loads(row["plan"] or "null"),
        "counts": json.loads(row["counts"] or "{}"),
        "result": json.loads(row["result"] or "null"),
        "error": row["error"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
    }


def max_job_id() -> int:
    """Highest numeric job id already persisted, or 0 if the table is empty.

    Ids are stringified integers; CAST so ordering is numeric ("10" > "9"). Used
    to continue the in-memory counter across restarts so a new run never reuses
    (and silently overwrites) an old run's row.
    """
    with _connect() as conn:
        row = conn.execute("SELECT MAX(CAST(id AS INTEGER)) AS m FROM jobs").fetchone()
    return int(row["m"]) if row and row["m"] is not None else 0


def mark_orphans_interrupted() -> int:
    """Fail any run left `running`/`queued` in the DB on the previous process.

    The in-memory queue dies with the process, but its DB snapshot does not — so
    a run mid-flight at shutdown stays `running` forever and the UI shows a
    phantom busy run. Called once at startup to clear those orphans. Returns the
    number of rows fixed.
    """
    with _connect() as conn:
        cur = conn.execute(
            "UPDATE jobs SET status='error', "
            "error=COALESCE(error,'interrupted: backend restarted'), "
            "finished_at=? "
            "WHERE status IN ('running','queued')",
            (time.time(),),
        )
        return cur.rowcount


def prune_old_jobs(max_age_days: int) -> int:
    """Delete jobs (and their events) older than max_age_days. Returns rows deleted.

    A personal single-user tool has no retention *policy* to speak of — just a
    ceiling so `conductor.db` does not grow forever (Phase 7). Deletes by
    created_at, not finished_at: an ancient job stuck at "running" (a stale
    orphan from a crash long before mark_orphans_interrupted existed, say)
    should not survive forever just because it never finished.
    """
    cutoff = time.time() - max_age_days * 86400
    with _connect() as conn:
        # job_events has no FK cascade (SQLite defaults to none without a
        # pragma), so the child rows are deleted explicitly first.
        conn.execute(
            "DELETE FROM job_events WHERE job_id IN "
            "(SELECT id FROM jobs WHERE created_at < ?)",
            (cutoff,),
        )
        for table in ("knowledge_candidates", "run_evaluations"):
            conn.execute(
                f"DELETE FROM {table} WHERE run_id IN "
                "(SELECT id FROM jobs WHERE created_at < ?)",
                (cutoff,),
            )
        cur = conn.execute("DELETE FROM jobs WHERE created_at < ?", (cutoff,))
        return cur.rowcount


def delete_errored_jobs(only_interrupted: bool = False) -> int:
    """Delete errored runs (and their events). Returns rows deleted.

    `interrupted: backend restarted` runs are pure noise — an in-flight run
    killed by a restart, not a real failure the user cares to see. With
    only_interrupted=True this drops just those; otherwise it clears all
    errored runs. Lets the UI offer a "clean up failures" action rather than
    leaving the transcript littered with dead rows.
    """
    where = "status = 'error'"
    params: list[Any] = []
    if only_interrupted:
        where += " AND error LIKE ?"
        params.append("interrupted%")
    with _connect() as conn:
        conn.execute(
            f"DELETE FROM job_events WHERE job_id IN (SELECT id FROM jobs WHERE {where})",
            params,
        )
        for table in ("knowledge_candidates", "run_evaluations"):
            conn.execute(
                f"DELETE FROM {table} WHERE run_id IN (SELECT id FROM jobs WHERE {where})",
                params,
            )
        cur = conn.execute(f"DELETE FROM jobs WHERE {where}", params)
        return cur.rowcount


def query_jobs(
    since: Optional[float] = None,
    until: Optional[float] = None,
    job_type: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 200,
) -> list[dict]:
    """Return run summaries (no full logs/steps) ordered newest-first."""
    clauses = []
    params: list[Any] = []
    if since is not None:
        clauses.append("created_at >= ?")
        params.append(since)
    if until is not None:
        clauses.append("created_at <= ?")
        params.append(until)
    if job_type:
        clauses.append("type = ?")
        params.append(job_type)
    if status:
        clauses.append("status = ?")
        params.append(status)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = (
        "SELECT id, type, params, status, counts, result, error, "
        "created_at, started_at, finished_at FROM jobs "
        f"{where} ORDER BY created_at DESC LIMIT ?"
    )
    params.append(limit)
    with _connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [
        {
            "id": r["id"],
            "type": r["type"],
            "params": json.loads(r["params"] or "{}"),
            "status": r["status"],
            "counts": json.loads(r["counts"] or "{}"),
            "result": json.loads(r["result"] or "null"),
            "error": r["error"],
            "created_at": r["created_at"],
            "started_at": r["started_at"],
            "finished_at": r["finished_at"],
        }
        for r in rows
    ]


def get_events(
    job_id: str, since: Optional[float] = None, until: Optional[float] = None
) -> list[dict]:
    clauses = ["job_id = ?"]
    params: list[Any] = [job_id]
    if since is not None:
        clauses.append("ts >= ?")
        params.append(since)
    if until is not None:
        clauses.append("ts <= ?")
        params.append(until)
    sql = f"SELECT ts, kind, message FROM job_events WHERE {' AND '.join(clauses)} ORDER BY ts ASC"
    with _connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [{"ts": r["ts"], "kind": r["kind"], "message": r["message"]} for r in rows]


# ---- conversations (threads) -------------------------------------------------

def create_conversation(conv_id: str, title: str, now: float) -> dict:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (conv_id, title, now, now),
        )
    return {"id": conv_id, "title": title, "created_at": now, "updated_at": now}


def touch_conversation(conv_id: str, now: float, title: Optional[str] = None) -> None:
    """Bump updated_at (so the thread rises to the top), optionally set a title.

    Title is only set when currently empty/placeholder — the first real user
    message names the thread, later turns just refresh its timestamp.
    """
    with _connect() as conn:
        if title is not None:
            conn.execute(
                "UPDATE conversations SET updated_at=?, "
                "title=CASE WHEN title='' OR title='Новый чат' THEN ? ELSE title END "
                "WHERE id=?",
                (now, title, conv_id),
            )
        else:
            conn.execute(
                "UPDATE conversations SET updated_at=? WHERE id=?", (now, conv_id)
            )


def rename_conversation(conv_id: str, title: str) -> None:
    with _connect() as conn:
        conn.execute("UPDATE conversations SET title=? WHERE id=?", (title, conv_id))


def archive_conversation(conv_id: str) -> bool:
    with _connect() as conn:
        cur = conn.execute(
            "UPDATE conversations SET archived_at=?, pinned=0 WHERE id=? AND archived_at IS NULL",
            (time.time(), conv_id),
        )
        return cur.rowcount > 0


def restore_conversation(conv_id: str) -> bool:
    with _connect() as conn:
        cur = conn.execute(
            "UPDATE conversations SET archived_at=NULL, updated_at=? WHERE id=? AND archived_at IS NOT NULL",
            (time.time(), conv_id),
        )
        return cur.rowcount > 0


def pin_conversation(conv_id: str, pinned: bool) -> bool:
    with _connect() as conn:
        cur = conn.execute(
            "UPDATE conversations SET pinned=? WHERE id=? AND archived_at IS NULL",
            (1 if pinned else 0, conv_id),
        )
        return cur.rowcount > 0


def delete_conversation(conv_id: str) -> int:
    """Delete a thread and every run/event in it. Returns runs deleted."""
    with _connect() as conn:
        conn.execute(
            "DELETE FROM job_events WHERE job_id IN "
            "(SELECT id FROM jobs WHERE conversation_id=?)",
            (conv_id,),
        )
        for table in ("knowledge_candidates", "run_evaluations"):
            conn.execute(
                f"DELETE FROM {table} WHERE run_id IN "
                "(SELECT id FROM jobs WHERE conversation_id=?)",
                (conv_id,),
            )
        cur = conn.execute("DELETE FROM jobs WHERE conversation_id=?", (conv_id,))
        conn.execute("DELETE FROM conversations WHERE id=?", (conv_id,))
        return cur.rowcount


def list_conversations(limit: int = 200, *, archived: bool = False) -> list[dict]:
    """Threads newest-updated first, each with its run count."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT c.id, c.title, c.created_at, c.updated_at, "
            "c.pinned, c.archived_at, "
            "COUNT(j.id) AS runs "
            "FROM conversations c "
            "LEFT JOIN jobs j ON j.conversation_id = c.id "
            "WHERE c.archived_at IS " + ("NOT NULL " if archived else "NULL ") +
            "GROUP BY c.id ORDER BY c.pinned DESC, c.updated_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [
        {
            "id": r["id"],
            "title": r["title"],
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
            "runs": r["runs"],
            "pinned": bool(r["pinned"]),
            "archived_at": r["archived_at"],
        }
        for r in rows
    ]


def conversation_runs(conv_id: str, limit: int = 500) -> list[dict]:
    """All finished runs in a thread, OLDEST first (chat reading order).

    Includes params (prompt) and result so the frontend can rebuild the
    transcript, and the backend can feed prior turns as context.
    """
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, type, params, status, counts, result, error, "
            "created_at, started_at, finished_at FROM jobs "
            "WHERE conversation_id=? ORDER BY created_at ASC LIMIT ?",
            (conv_id, limit),
        ).fetchall()
    return [
        {
            "id": r["id"],
            "type": r["type"],
            "params": json.loads(r["params"] or "{}"),
            "status": r["status"],
            "counts": json.loads(r["counts"] or "{}"),
            "result": json.loads(r["result"] or "null"),
            "error": r["error"],
            "created_at": r["created_at"],
            "started_at": r["started_at"],
            "finished_at": r["finished_at"],
        }
        for r in rows
    ]
