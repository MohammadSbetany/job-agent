"""SQLite storage. One connection per thread, safe for the scanner and the bot together."""
from __future__ import annotations

import json
import sqlite3
import threading
import time

from . import config

_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies(
  key TEXT PRIMARY KEY, name TEXT NOT NULL, url TEXT, ats TEXT, board TEXT, region TEXT,
  extra TEXT DEFAULT '{}', origin TEXT, status TEXT DEFAULT 'new', fails INTEGER DEFAULT 0,
  last_ok INTEGER, last_try INTEGER, last_error TEXT, jobs_open INTEGER DEFAULT 0,
  alerted INTEGER DEFAULT 0, added_at INTEGER, note TEXT, final INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS dir_boards(
  key TEXT PRIMARY KEY, ats TEXT, board TEXT, region TEXT, name TEXT,
  last_try INTEGER DEFAULT 0, fails INTEGER DEFAULT 0, visited INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS jobs(
  uid TEXT PRIMARY KEY, kind TEXT, company TEXT, company_key TEXT, title TEXT, location TEXT,
  loc_class TEXT, url TEXT, posted_at INTEGER, first_seen INTEGER, description TEXT, dept TEXT,
  backlog INTEGER DEFAULT 0, state TEXT DEFAULT 'pending', skip_reason TEXT, priority INTEGER DEFAULT 5,
  decided_by TEXT, tier TEXT, score INTEGER, reason TEXT, analysis TEXT, fingerprint TEXT,
  dup_of TEXT, attempts INTEGER DEFAULT 0, scored_at INTEGER, alerted_at INTEGER, summary_at INTEGER,
  posted_kind TEXT);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state, priority, first_seen);
CREATE INDEX IF NOT EXISTS jobs_fp ON jobs(fingerprint);
CREATE INDEX IF NOT EXISTS jobs_summary ON jobs(summary_at, scored_at);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS profile_versions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, profile TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS pending(
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, payload TEXT, ts INTEGER);
"""


def db() -> sqlite3.Connection:
    con = getattr(_local, "con", None)
    if con is None or getattr(_local, "path", None) != str(config.DB_FILE):
        config.ensure_dirs()
        con = sqlite3.connect(str(config.DB_FILE), timeout=60, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=60000")
        con.executescript(SCHEMA)
        if "note" not in {r[1] for r in con.execute("PRAGMA table_info(companies)")}:
            con.execute("ALTER TABLE companies ADD COLUMN note TEXT")
        if "final" not in {r[1] for r in con.execute("PRAGMA table_info(companies)")}:
            con.execute("ALTER TABLE companies ADD COLUMN final INTEGER DEFAULT 0")   # 1 = every way to read it was tried
        if "posted_kind" not in {r[1] for r in con.execute("PRAGMA table_info(jobs)")}:
            con.execute("ALTER TABLE jobs ADD COLUMN posted_kind TEXT")     # databases made before this column
            con.execute("UPDATE jobs SET posted_kind='updated' WHERE company_key LIKE 'comeet:%'")
        _local.con = con
        _local.path = str(config.DB_FILE)
    return con


def close() -> None:
    con = getattr(_local, "con", None)
    if con is not None:
        con.close()
        _local.con = None


def now() -> int:
    return int(time.time())


# ---------------------------------------------------------------- key/value

def kv_get(k: str, default=None):
    row = db().execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row["v"])
    except ValueError:
        return default


def kv_set(k: str, v) -> None:
    db().execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                 (k, json.dumps(v, ensure_ascii=False)))


_kv_lock = threading.Lock()


def kv_incr(k: str, by: int = 1) -> int:
    with _kv_lock:                               # several postings are read at the same time
        n = int(kv_get(k, 0) or 0) + by
        kv_set(k, n)
        return n


# ---------------------------------------------------------------- companies

def company_key(ats: str, board: str, region: str = "", name: str = "") -> str:
    if ats:
        return "%s:%s:%s" % (ats, (board or "").lower(), region or "")
    from .text import norm
    return "site:" + norm(name)


def upsert_company(name, url, det=None, origin="user", reactivate=False) -> tuple:
    """Add a company. Returns (key, status) where status is added|exists|unsupported|restored."""
    det = det or {}
    ats = det.get("ats", "")
    key = company_key(ats, det.get("board", ""), det.get("region", ""), name)
    row = db().execute("SELECT * FROM companies WHERE key=?", (key,)).fetchone()
    if row:
        if row["status"] == "removed" and reactivate:
            db().execute("UPDATE companies SET status=?, fails=0 WHERE key=?",
                         ("new" if ats else "unsupported", key))
            return key, "restored"
        if ats == "comeet" and det.get("extra"):
            extra = json.loads(row["extra"] or "{}")
            merged = dict(det["extra"])
            merged.update({k: v for k, v in extra.items() if v})
            db().execute("UPDATE companies SET extra=? WHERE key=?", (json.dumps(merged), key))
        return key, "exists"
    db().execute(
        "INSERT INTO companies(key,name,url,ats,board,region,extra,origin,status,added_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (key, name, url, ats, det.get("board", ""), det.get("region", ""),
         json.dumps(det.get("extra") or {}), origin, "new" if ats else "unsupported", now()))
    return key, ("added" if ats else "unsupported")


def companies(where: str = "1=1", args=()) -> list:
    return db().execute("SELECT * FROM companies WHERE %s ORDER BY name COLLATE NOCASE" % where, args).fetchall()


# ---------------------------------------------------------------- jobs

def job(uid: str):
    return db().execute("SELECT * FROM jobs WHERE uid=?", (uid,)).fetchone()


def insert_job(j: dict) -> bool:
    cols = ("uid", "kind", "company", "company_key", "title", "location", "loc_class", "url", "posted_at",
            "first_seen", "description", "dept", "backlog", "state", "skip_reason", "priority",
            "decided_by", "tier", "score", "reason", "analysis", "fingerprint", "dup_of", "scored_at",
            "posted_kind")
    cur = db().execute("INSERT OR IGNORE INTO jobs(%s) VALUES(%s)" % (",".join(cols), ",".join("?" * len(cols))),
                       tuple(j.get(c) for c in cols))
    return cur.rowcount == 1


def update_job(uid: str, **fields) -> None:
    if not fields:
        return
    sets = ",".join("%s=?" % k for k in fields)
    db().execute("UPDATE jobs SET %s WHERE uid=?" % sets, tuple(fields.values()) + (uid,))


def add_pending(kind: str, payload) -> int:
    cur = db().execute("INSERT INTO pending(kind,payload,ts) VALUES(?,?,?)",
                       (kind, json.dumps(payload, ensure_ascii=False), now()))
    return cur.lastrowid


def take_pending(pid: int):
    row = db().execute("SELECT * FROM pending WHERE id=?", (pid,)).fetchone()
    if not row:
        return None
    db().execute("DELETE FROM pending WHERE id=?", (pid,))
    return row["kind"], json.loads(row["payload"])
