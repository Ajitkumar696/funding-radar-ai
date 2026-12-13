"""Additive migration for an EXISTING Funding Radar SQLite DB.
Creates only fr_* tables. Never alters or drops your tables."""
SCHEMA = """
CREATE TABLE IF NOT EXISTS fr_programme(
  id TEXT PRIMARY KEY, name TEXT, agency TEXT, instrument TEXT, ceiling_lakh REAL,
  stage TEXT, applicants TEXT, flags TEXT, recurrence TEXT,
  typical_open_months TEXT,            -- ESTIMATE only, never confirmation
  portal_url TEXT, user_locked INTEGER DEFAULT 0,
  verification_status TEXT NOT NULL DEFAULT 'unverified');
CREATE TABLE IF NOT EXISTS fr_call_state(
  opportunity_key TEXT PRIMARY KEY,    -- your canonical dedup key
  provider TEXT, programme_id TEXT, page_kind TEXT,
  status TEXT, status_reason TEXT, effective_deadline TEXT,
  last_verified_at TEXT, needs_review INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS fr_evidence(
  opportunity_key TEXT, field TEXT, value TEXT, quote TEXT,
  UNIQUE(opportunity_key, field));
CREATE TABLE IF NOT EXISTS fr_review_queue(
  url TEXT, reason TEXT, provider TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(url, reason));
CREATE TABLE IF NOT EXISTS fr_llm_usage(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, provider TEXT, url TEXT, model TEXT,
  prompt_tokens INTEGER, completion_tokens INTEGER, total_tokens INTEGER,
  estimated INTEGER, outcome TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);

CREATE TABLE IF NOT EXISTS fr_ml_predictions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL,
  provider_id TEXT,
  source_url TEXT NOT NULL,
  title TEXT,
  predicted_category TEXT NOT NULL,
  class_probabilities TEXT,
  uncertain INTEGER NOT NULL DEFAULT 1,
  manual_review_recommended INTEGER NOT NULL DEFAULT 1,
  model_version TEXT,
  dataset_type TEXT,
  production_ready INTEGER NOT NULL DEFAULT 0,
  advisory_only INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL,
  UNIQUE(run_id, source_url)
);
CREATE INDEX IF NOT EXISTS idx_fr_ml_predictions_run
  ON fr_ml_predictions(run_id);
CREATE INDEX IF NOT EXISTS idx_fr_ml_predictions_review
  ON fr_ml_predictions(manual_review_recommended, uncertain);
"""

def apply(con):
    con.executescript(SCHEMA)
    programme_columns = {r[1] for r in con.execute("PRAGMA table_info(fr_programme)")}
    if "verification_status" not in programme_columns:
        con.execute("ALTER TABLE fr_programme ADD COLUMN verification_status TEXT NOT NULL DEFAULT 'unverified'")
    con.commit()


# ---------- safety tooling for YOUR production DB ----------
import re as _re
_IDENT = _re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

def dry_run_check(db_path):
    """Applies the migration to a COPY (sqlite backup API) and proves your own tables are untouched.
    Original is opened read-only. Safe to run against production."""
    import sqlite3, tempfile, os, shutil
    tmp = tempfile.mkdtemp()
    try:
        src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        dst = sqlite3.connect(os.path.join(tmp, "copy.db")); src.backup(dst); src.close()
        def snap(c):
            q = ("SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' "
                 "AND name NOT LIKE 'fr\\_%' ESCAPE '\\' "
                 "AND (tbl_name NOT LIKE 'fr\\_%' ESCAPE '\\') ORDER BY type,name")
            schema = [tuple(r) for r in c.execute(q)]
            tables = [r[1] for r in schema if r[0] == "table"]
            rows = {}
            for t in tables:
                try:
                    selected = c.execute(f'SELECT * FROM "{t}" ORDER BY rowid')
                except sqlite3.OperationalError:
                    selected = c.execute(f'SELECT * FROM "{t}"')
                rows[t] = [tuple(row) for row in selected]
            return schema, rows
        collisions = [r[0] for r in dst.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'fr\\_%' ESCAPE '\\'")]
        before = snap(dst); apply(dst); after = snap(dst)
        return {"your_tables": sorted(r[1] for r in before[0] if r[0] == "table"),
                "your_tables_unchanged": before == after,
                "schemas_and_rows_unchanged": before == after,
                "integrity_check": dst.execute("PRAGMA integrity_check").fetchone()[0],
                "pre_existing_fr_tables": collisions, "fr_tables_created": sorted(
                    r[0] for r in dst.execute("SELECT name FROM sqlite_master WHERE name LIKE 'fr\\_%' ESCAPE '\\' AND type='table'"))}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

def sync_report(con, opp_table, key_col):
    """Compare fr_call_state with YOUR opportunity table (names are validated identifiers)."""
    if not (_IDENT.match(opp_table) and _IDENT.match(key_col)): raise ValueError("bad identifier")
    missing = [r[0] for r in con.execute(
        f'SELECT "{key_col}" FROM "{opp_table}" WHERE "{key_col}" NOT IN (SELECT opportunity_key FROM fr_call_state)')]
    orphan = [r[0] for r in con.execute(
        f'SELECT opportunity_key FROM fr_call_state WHERE opportunity_key NOT IN (SELECT "{key_col}" FROM "{opp_table}")')]
    return {"opportunities_without_state": missing, "orphan_state_keys": orphan}

def delete_orphan_state(con, opp_table, key_col, dry_run=True):
    orphans = sync_report(con, opp_table, key_col)["orphan_state_keys"]
    if not dry_run:
        con.executemany("DELETE FROM fr_call_state WHERE opportunity_key=?", [(k,) for k in orphans])
        con.executemany("DELETE FROM fr_evidence WHERE opportunity_key=?", [(k,) for k in orphans]); con.commit()
    return orphans

if __name__ == "__main__":
    import sys, json
    if len(sys.argv) == 3 and sys.argv[1] == "check":
        print(json.dumps(dry_run_check(sys.argv[2]), indent=2))
    else:
        print("usage: python migrate.py check /path/to/funding_radar.db   (never modifies the original)")
