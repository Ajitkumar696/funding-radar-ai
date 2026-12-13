r"""Read-only SQLite snapshot / compare / show tool (Windows-safe, deterministic).

  python db_snapshot.py snapshot "C:\path with spaces\funding_radar.db" before.json [--ignore tableA,tableB]
  python db_snapshot.py compare  before.json after.json          (exit code 1 if anything changed)
  python db_snapshot.py show     "C:\path\funding_radar.db" [table-name-pattern] [--limit 50]
  python db_snapshot.py selftest

Guarantees:
  * The database is opened read-only (mode=ro) using a properly percent-encoded file URI
    (file:///C:/Users/Name%20With%20Spaces/...), so spaces, #, ?, % and non-ASCII are safe.
  * After opening, the tool verifies that SQLite really opened the file you named. If not, it stops
    instead of snapshotting some other database.
  * Per table: row count + SHA-256 over every row in a stable order. Also hashes the schema
    (tables, indexes, triggers), PRAGMA user_version, and sqlite_sequence (AUTOINCREMENT counters).
  * Nothing is written except the JSON file you name. Stop the dashboard/scheduler while you check,
    otherwise legitimate writes by those processes will show up as changes.
"""
import argparse
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

FORMAT = 2


def db_uri(db_path):
    path = Path(db_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError("database file not found: " + str(path))
    return path.as_uri() + "?mode=ro", path


def open_readonly(db_path):
    uri, path = db_uri(db_path)
    con = sqlite3.connect(uri, uri=True)
    con.text_factory = lambda raw: raw.decode("utf-8", "replace")
    opened = None
    for _seq, name, file in con.execute("PRAGMA database_list"):
        if name == "main":
            opened = file
    if not opened or not os.path.exists(opened) or not os.path.samefile(opened, str(path)):
        con.close()
        raise RuntimeError("SQLite opened a different file than requested: " + repr(opened) + " vs " + str(path))
    return con


def quote(identifier):
    return '"' + identifier.replace('"', '""') + '"'


def _rows_in_stable_order(con, table):
    try:
        return con.execute("SELECT * FROM " + quote(table) + " ORDER BY rowid")
    except sqlite3.OperationalError:                       # WITHOUT ROWID table: order by primary key
        info = con.execute("PRAGMA table_info(" + quote(table) + ")").fetchall()
        keys = [r[1] for r in sorted((r for r in info if r[5] > 0), key=lambda r: r[5])]
        order = keys or [r[1] for r in info]
        return con.execute("SELECT * FROM " + quote(table) + " ORDER BY " + ", ".join(quote(c) for c in order))


def snapshot(db_path, ignore=()):
    ignore = set(ignore)
    con = open_readonly(db_path)
    try:
        schema = con.execute("SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name").fetchall()
        meta = {"user_version": con.execute("PRAGMA user_version").fetchone()[0],
                "schema_sha256": hashlib.sha256(repr(schema).encode("utf-8")).hexdigest()}
        names = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND (name NOT LIKE 'sqlite_%' OR name = 'sqlite_sequence') ORDER BY name")]
        tables = {}
        for name in names:
            if name in ignore:
                continue
            digest, count = hashlib.sha256(), 0
            for row in _rows_in_stable_order(con, name):
                digest.update(repr(row).encode("utf-8", "replace") + b"\n")
                count += 1
            tables[name] = {"rows": count, "sha256": digest.hexdigest()}
        return {"format": FORMAT, "meta": meta, "ignored": sorted(ignore), "tables": tables}
    finally:
        con.close()


def compare(before, after):
    changes = []
    if before.get("meta", {}).get("user_version") != after.get("meta", {}).get("user_version"):
        changes.append(("(database)", "PRAGMA user_version CHANGED", before["meta"]["user_version"], after["meta"]["user_version"]))
    if before["meta"]["schema_sha256"] != after["meta"]["schema_sha256"]:
        changes.append(("(schema)", "SCHEMA CHANGED (table/index/trigger/column definitions)", None, None))
    bt, at = before["tables"], after["tables"]
    for name in sorted(set(bt) | set(at)):
        b, a = bt.get(name), at.get(name)
        if b is None:
            changes.append((name, "TABLE ADDED", None, a["rows"]))
        elif a is None:
            changes.append((name, "TABLE REMOVED", b["rows"], None))
        elif b["rows"] != a["rows"]:
            changes.append((name, "ROW COUNT CHANGED", b["rows"], a["rows"]))
        elif b["sha256"] != a["sha256"]:
            changes.append((name, "ROW CONTENT CHANGED (same count)", b["rows"], a["rows"]))
    return changes


def show(db_path, pattern="%", limit=50):
    con = open_readonly(db_path)
    try:
        names = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE ? ORDER BY name", (pattern,))]
        if not names:
            print("no tables match", repr(pattern))
        for name in names:
            cur = con.execute("SELECT * FROM " + quote(name) + " LIMIT ?", (limit,))
            print("\n== " + name + " ==")
            print(" | ".join(d[0] for d in cur.description))
            for row in cur:
                print(" | ".join("" if v is None else str(v) for v in row))
    finally:
        con.close()


def selftest():
    root = tempfile.mkdtemp()
    awkward = ["plain", "with space", "has#hash", "has%41pct", "caf\u00e9"]
    for folder in awkward:
        os.makedirs(os.path.join(root, folder), exist_ok=True)
        path = os.path.join(root, folder, "t.db")
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE provider_health(provider TEXT PRIMARY KEY, failures INTEGER, next_retry_at TEXT)")
        con.execute("CREATE TABLE opportunities(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT)")
        con.execute("CREATE TABLE kv(k TEXT PRIMARY KEY, v) WITHOUT ROWID")
        con.execute("INSERT INTO provider_health VALUES('A', 1, '2026-12-14')")
        con.execute("INSERT INTO opportunities(title) VALUES('x')")
        con.execute("INSERT INTO kv VALUES('b', 2), ('a', 1)")
        con.commit()
        s0 = snapshot(path)
        assert s0["tables"]["provider_health"]["rows"] == 1, ("wrong database opened for folder " + folder)
        assert s0 == snapshot(path), "snapshot must be deterministic"
        assert compare(s0, snapshot(path)) == [], "identical snapshots must compare equal"
        con.execute("UPDATE provider_health SET failures = 2 WHERE provider = 'A'"); con.commit()
        c = compare(s0, snapshot(path))
        assert [x[0] for x in c] == ["provider_health"] and "CONTENT" in c[0][1], c
        s1 = snapshot(path)
        con.execute("INSERT INTO opportunities(title) VALUES('y')"); con.commit()
        names = sorted(x[0] for x in compare(s1, snapshot(path)))
        assert names == ["opportunities", "sqlite_sequence"], names     # autoincrement counter is tracked too
        s2 = snapshot(path)
        con.execute("DELETE FROM opportunities WHERE title='y'"); con.commit()
        assert compare(s2, snapshot(path)), "insert+delete must not look like 'no change'"
        s3 = snapshot(path)
        con.execute("CREATE INDEX idx_t ON opportunities(title)"); con.commit()
        c = compare(s3, snapshot(path))
        assert [x[0] for x in c] == ["(schema)"], c                     # index-only change is detected
        s4 = snapshot(path)
        con.execute("UPDATE kv SET v = 9 WHERE k = 'a'"); con.commit()
        assert [x[0] for x in compare(s4, snapshot(path))] == ["kv"]    # WITHOUT ROWID table is covered
        assert "opportunities" not in snapshot(path, ignore=["opportunities"])["tables"]
        con.close()
    missing = os.path.join(root, "nope.db")
    try:
        snapshot(missing); raise AssertionError("missing file must raise")
    except FileNotFoundError:
        pass
    assert not os.path.exists(missing), "tool must never create a database file"
    print("selftest OK (" + str(len(awkward)) + " awkward paths: " + ", ".join(repr(a) for a in awkward) + ")")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read-only SQLite snapshot/compare tool")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("snapshot"); p.add_argument("db"); p.add_argument("out"); p.add_argument("--ignore", default="")
    p = sub.add_parser("compare"); p.add_argument("before"); p.add_argument("after")
    p = sub.add_parser("show"); p.add_argument("db"); p.add_argument("pattern", nargs="?", default="%")
    p.add_argument("--limit", type=int, default=50)
    sub.add_parser("selftest")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "selftest":
            selftest(); return 0
        if args.cmd == "snapshot":
            ignore = [x.strip() for x in args.ignore.split(",") if x.strip()]
            result = snapshot(args.db, ignore)              # compute first: never leave a partial output file
            with open(args.out, "w", encoding="utf-8") as handle:
                json.dump(result, handle, indent=2, sort_keys=True)
            print("snapshot written:", args.out); return 0
        if args.cmd == "show":
            show(args.db, args.pattern, args.limit); return 0
        with open(args.before, encoding="utf-8") as b, open(args.after, encoding="utf-8") as a:
            before, after = json.load(b), json.load(a)
        if before.get("format") != FORMAT or after.get("format") != FORMAT:
            print("snapshot files were not made by this version of the tool; re-create both."); return 2
        changes = compare(before, after)
        if not changes:
            print("NO CHANGES: schema and every table identical"); return 0
        for name, what, was, now in changes:
            print("CHANGED:", name, "|", what, "| before =", was, "| after =", now)
        return 1
    except (FileNotFoundError, RuntimeError) as exc:
        print("ERROR:", exc); return 2
    except sqlite3.OperationalError as exc:
        print("SQLite error:", exc)
        print("If the database is in WAL mode, make sure its -wal/-shm files are alongside it and no other tool has it locked.")
        return 2


if __name__ == "__main__":
    sys.exit(main())