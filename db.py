import sqlite3
from flask import g

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, pw_hash TEXT NOT NULL,
  first_name TEXT DEFAULT '', last_name TEXT DEFAULT '', phone TEXT DEFAULT '',
  zip TEXT DEFAULT '', city TEXT DEFAULT '', state TEXT DEFAULT '', resume_url TEXT DEFAULT '',
  created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS ledger(      -- append-only: balance = SUM(amount)
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, amount INTEGER NOT NULL,
  reason TEXT NOT NULL, ref TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS applications(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, job_url TEXT NOT NULL, job_title TEXT, company TEXT,
  run_id TEXT, tsenta_application_id TEXT, status TEXT NOT NULL DEFAULT 'queued',
  sandbox INTEGER NOT NULL DEFAULT 1, refunded INTEGER NOT NULL DEFAULT 0,
  consent_at TEXT NOT NULL, detail TEXT, error TEXT,
  created TEXT DEFAULT CURRENT_TIMESTAMP, updated TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS feed(          -- jobs suggested for a user (cached: each fetched job uses search quota)
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, url TEXT NOT NULL, data TEXT NOT NULL, score INTEGER NOT NULL,
  created TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(user_id, url));
CREATE TABLE IF NOT EXISTS passes(user_id INTEGER NOT NULL, url TEXT NOT NULL, PRIMARY KEY(user_id, url));
CREATE TABLE IF NOT EXISTS saved(user_id INTEGER NOT NULL, url TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(user_id, url));
CREATE TABLE IF NOT EXISTS lanes(          -- Auto Apply "lanes": saved settings only, nothing runs from them yet
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, name TEXT NOT NULL DEFAULT '', roles TEXT DEFAULT '', seniority TEXT DEFAULT '',
  workplace TEXT DEFAULT '', min_quality INTEGER NOT NULL DEFAULT 75, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS tracked(       -- applications the user added by hand (sent elsewhere)
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, company TEXT NOT NULL, title TEXT NOT NULL, url TEXT DEFAULT '',
  stage TEXT NOT NULL DEFAULT 'applied', notes TEXT DEFAULT '', created TEXT DEFAULT CURRENT_TIMESTAMP);
"""

NEW_COLUMNS = {   # table -> {column: definition}, added to databases created by earlier versions
    "users": {"auth_us": "TEXT DEFAULT ''", "needs_sponsor": "TEXT DEFAULT ''", "resume_stored": "INTEGER DEFAULT 0",
              "roles": "TEXT DEFAULT ''", "locations": "TEXT DEFAULT ''", "salary_min": "INTEGER DEFAULT 0",
              "seniority": "TEXT DEFAULT ''", "avoid": "TEXT DEFAULT ''", "skills": "TEXT DEFAULT ''",
              "work_json": "TEXT DEFAULT ''", "edu_json": "TEXT DEFAULT ''", "daily_cap": "INTEGER DEFAULT 10",
              "feed_at": "TEXT DEFAULT ''", "cover_letter": "TEXT DEFAULT ''", "skip_review_ok": "INTEGER DEFAULT 1", "street": "TEXT DEFAULT ''", "linkedin": "TEXT DEFAULT ''",
              "github": "TEXT DEFAULT ''", "portfolio": "TEXT DEFAULT ''", "visa_status": "TEXT DEFAULT ''", "years_exp": "TEXT DEFAULT ''",
              "relocate": "TEXT DEFAULT ''", "run_times": "TEXT DEFAULT '01:30,07:30,13:30,19:30'"},
    "applications": {"stage": "TEXT DEFAULT 'applied'", "no_review": "INTEGER DEFAULT 0"},
}

def get_db(path="app.db"):
    if "db" not in g:
        g.db = sqlite3.connect(path)
        g.db.row_factory = sqlite3.Row
    return g.db

def close_db(_=None):
    db = g.pop("db", None)
    if db:
        db.close()

def init_db(path="app.db"):
    c = sqlite3.connect(path); c.executescript(SCHEMA)
    for table, cols in NEW_COLUMNS.items():
        have = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        for col, decl in cols.items():
            if col not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
    c.commit(); c.close()

def balance(db, uid):
    return db.execute("SELECT COALESCE(SUM(amount),0) FROM ledger WHERE user_id=?", (uid,)).fetchone()[0]
