"""SQLite storage (data/app.db): audit jobs and results, leads, light AI checks, and API v1 analyses
(an analysis is a job plus its options and the sections that run after the audit: AI presence, AI plan).

Results expire after `ttl_days`; leads are kept. Visitor IPs are stored only as salted hashes."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, url TEXT NOT NULL, lang TEXT NOT NULL, ip_hash TEXT NOT NULL,
    status TEXT NOT NULL, steps TEXT NOT NULL, result TEXT, error TEXT,
    created REAL NOT NULL, updated REAL NOT NULL, expires REAL NOT NULL);
CREATE INDEX IF NOT EXISTS jobs_expires ON jobs(expires);
CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, job_id TEXT, url TEXT,
    email TEXT NOT NULL, name TEXT, phone TEXT, message TEXT, consent INTEGER NOT NULL DEFAULT 0,
    lang TEXT, ip_hash TEXT, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS ai_checks (
    job_id TEXT PRIMARY KEY, email TEXT NOT NULL, lang TEXT NOT NULL, status TEXT NOT NULL,
    result TEXT, error TEXT, created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS analyses (
    id TEXT PRIMARY KEY, options TEXT NOT NULL, sections TEXT NOT NULL, timings TEXT NOT NULL,
    created REAL NOT NULL, updated REAL NOT NULL);
"""


class Store:
    def __init__(self, path: Path | str, ttl_days: int = 30, salt: str = "geo-web", clock=time.time):
        self.path = Path(path)
        self.ttl = ttl_days * 86_400
        self.salt = salt
        self.clock = clock
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        self._last_purge = 0.0

    # ----------------------------------------------------------------- plumbing
    def db(self) -> sqlite3.Connection:
        with self._lock:
            if self._db is None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA journal_mode=WAL")
                db.executescript(SCHEMA)
                self._db = db
            return self._db

    def _exec(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            db = self.db()
            cur = db.execute(sql, args)
            db.commit()
            return cur

    def _one(self, sql: str, args: tuple = ()) -> dict | None:
        with self._lock:
            row = self.db().execute(sql, args).fetchone()
        return dict(row) if row else None

    def ip_hash(self, ip: str) -> str:
        return hashlib.sha256(f"{self.salt}|{ip}".encode()).hexdigest()[:32]

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    # --------------------------------------------------------------------- jobs
    def create_job(self, job_id: str, url: str, lang: str, ip: str, steps: list) -> None:
        now = self.clock()
        self._exec("INSERT INTO jobs (id, url, lang, ip_hash, status, steps, created, updated, expires) "
                   "VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?)",
                   (job_id, url, lang, self.ip_hash(ip), json.dumps(steps), now, now, now + self.ttl))
        self.purge_expired()

    def update_job(self, job_id: str, *, status: str | None = None, steps: list | None = None,
                   result: dict | None = None, error: str | None = None, active_only: bool = False) -> bool:
        """active_only: change the job only while it's queued/running (a finished job stays finished)."""
        sets, args = ["updated = ?"], [self.clock()]
        for col, val in (("status", status), ("error", error)):
            if val is not None:
                sets.append(f"{col} = ?")
                args.append(val)
        if steps is not None:
            sets.append("steps = ?")
            args.append(json.dumps(steps))
        if result is not None:
            sets.append("result = ?")
            args.append(json.dumps(result, ensure_ascii=False))
        cond = " AND status IN ('queued', 'running')" if active_only else ""
        return self._exec(f"UPDATE jobs SET {', '.join(sets)} WHERE id = ?{cond}", (*args, job_id)).rowcount > 0

    def get_job(self, job_id: str) -> dict | None:
        row = self._one("SELECT * FROM jobs WHERE id = ? AND expires > ?", (job_id, self.clock()))
        if row:
            row["steps"] = json.loads(row["steps"] or "[]")
            row["result"] = json.loads(row["result"]) if row["result"] else None
        return row

    def purge_expired(self, force: bool = False) -> int:
        now = self.clock()
        if not force and now - self._last_purge < 3600:
            return 0
        self._last_purge = now
        n = self._exec("DELETE FROM jobs WHERE expires <= ?", (now,)).rowcount
        self._exec("DELETE FROM ai_checks WHERE job_id NOT IN (SELECT id FROM jobs)")
        self._exec("DELETE FROM analyses WHERE id NOT IN (SELECT id FROM jobs)")
        return n

    # -------------------------------------------------------------------- leads
    def add_lead(self, kind: str, email: str, *, job_id: str | None = None, url: str | None = None,
                 name: str = "", phone: str = "", message: str = "", consent: bool = False,
                 lang: str = "he", ip: str = "") -> int:
        cur = self._exec("INSERT INTO leads (kind, job_id, url, email, name, phone, message, consent, lang, "
                         "ip_hash, created) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (kind, job_id, url, email, name, phone, message, int(consent), lang,
                          self.ip_hash(ip) if ip else "", self.clock()))
        return int(cur.lastrowid)

    def leads(self, kind: str | None = None) -> list[dict]:
        with self._lock:
            sql = "SELECT * FROM leads" + (" WHERE kind = ?" if kind else "") + " ORDER BY id"
            return [dict(r) for r in self.db().execute(sql, (kind,) if kind else ()).fetchall()]

    # ---------------------------------------------------------------- AI checks
    def create_ai_check(self, job_id: str, email: str, lang: str, status: str) -> bool:
        """False if this report already has an AI check (one per report)."""
        now = self.clock()
        try:
            self._exec("INSERT INTO ai_checks (job_id, email, lang, status, created, updated) "
                       "VALUES (?, ?, ?, ?, ?, ?)", (job_id, email, lang, status, now, now))
            return True
        except sqlite3.IntegrityError:
            return False

    def update_ai_check(self, job_id: str, *, status: str, result: dict | None = None, error: str = "") -> None:
        self._exec("UPDATE ai_checks SET status = ?, result = ?, error = ?, updated = ? WHERE job_id = ?",
                   (status, json.dumps(result, ensure_ascii=False) if result is not None else None, error,
                    self.clock(), job_id))

    def get_ai_check(self, job_id: str) -> dict | None:
        row = self._one("SELECT * FROM ai_checks WHERE job_id = ?", (job_id,))
        if row:
            row["result"] = json.loads(row["result"]) if row["result"] else None
        return row


    # ------------------------------------------------------------ v1 analyses
    def create_analysis(self, job_id: str, options: dict, sections: dict) -> None:
        """options: include / profile / lang (never the email); sections: name -> {"status", ...}."""
        now = self.clock()
        self._exec("INSERT INTO analyses (id, options, sections, timings, created, updated) VALUES (?, ?, ?, ?, ?, ?)",
                   (job_id, json.dumps(options), json.dumps(sections, ensure_ascii=False), "{}", now, now))

    def update_analysis(self, job_id: str, *, sections: dict | None = None, timings: dict | None = None,
                        only_pending: bool = False) -> bool:
        """Merge `sections` (name -> new section dict) and `timings` into the stored ones. only_pending:
        replace a section only while its status is still 'pending' (a finished section stays finished)."""
        with self._lock:
            row = self._one("SELECT sections, timings FROM analyses WHERE id = ?", (job_id,))
            if row is None:
                return False
            cur, tim = json.loads(row["sections"]), json.loads(row["timings"])
            changed = False
            for name, sec in (sections or {}).items():
                if only_pending and (cur.get(name) or {}).get("status") not in (None, "pending"):
                    continue
                cur[name], changed = sec, True
            if timings:
                tim.update(timings)
                changed = True
            if changed:
                self._exec("UPDATE analyses SET sections = ?, timings = ?, updated = ? WHERE id = ?",
                           (json.dumps(cur, ensure_ascii=False), json.dumps(tim), self.clock(), job_id))
            return changed

    def get_analysis(self, job_id: str) -> dict | None:
        row = self._one("SELECT * FROM analyses WHERE id = ?", (job_id,))
        if row:
            for k in ("options", "sections", "timings"):
                row[k] = json.loads(row[k] or "{}")
        return row
