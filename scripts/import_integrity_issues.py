#!/usr/bin/env python3
"""Import an integrity issues CSV into a local SQLite database.

The CSV format matches the output from scripts/check_integrity.py:
- check_time
- path
- issue_type
- details

Design:
- append-only import into `integrity_runs` and `integrity_issues`
- standard library only
- minimal validation so remote-fetched CSVs can be loaded easily
"""

from __future__ import annotations

import argparse
import csv
import os
import sqlite3
import sys
import time
from typing import Dict, Iterable, Optional


CREATE_INTEGRITY_RUNS_SQL = """
CREATE TABLE IF NOT EXISTS integrity_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    check_time INTEGER,
    source_type TEXT,
    source_ref TEXT,
    deep INTEGER,
    file_count INTEGER,
    issue_count INTEGER
);
"""

CREATE_INTEGRITY_ISSUES_SQL = """
CREATE TABLE IF NOT EXISTS integrity_issues (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER,
    check_time INTEGER,
    path TEXT,
    issue_type TEXT,
    details TEXT
);
"""


def coerce_int(value: Optional[str]) -> Optional[int]:
    if value is None:
        return None
    value = value.strip()
    if value == "":
        return None
    try:
        return int(value)
    except Exception:
        return None


def iter_csv_rows(input_path: str) -> Iterable[Dict[str, str]]:
    with open(input_path, "r", newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            yield row


def ensure_integrity_schema(conn: sqlite3.Connection) -> None:
    cur = conn.cursor()
    cur.execute(CREATE_INTEGRITY_RUNS_SQL)
    cur.execute(CREATE_INTEGRITY_ISSUES_SQL)

    cur.execute("PRAGMA table_info(integrity_issues)")
    columns = {row[1] for row in cur.fetchall()}
    if "run_id" not in columns:
        cur.execute("ALTER TABLE integrity_issues ADD COLUMN run_id INTEGER")

    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_integrity_runs_check_time ON integrity_runs(check_time)"
    )
    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_integrity_issues_run_id ON integrity_issues(run_id)"
    )
    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_integrity_issues_path_check_time ON integrity_issues(path, check_time)"
    )


def import_issues(input_path: str, db_path: str) -> int:
    if not os.path.exists(input_path):
        print(f"Input integrity CSV not found: {input_path}", file=sys.stderr)
        return 2

    os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)

    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        ensure_integrity_schema(conn)

        insert_sql = (
            "INSERT INTO integrity_issues (run_id,check_time,path,issue_type,details) "
            "VALUES (?,?,?,?,?)"
        )

        rows = []
        count = 0
        for row in iter_csv_rows(input_path):
            path = (row.get("path") or "").strip()
            issue_type = (row.get("issue_type") or "").strip()
            details = row.get("details") or None
            check_time = coerce_int(row.get("check_time"))

            if not path or not issue_type:
                continue

            rows.append((check_time, path, issue_type, details))
            count += 1

        run_check_time = next((row[0] for row in rows if row[0] is not None), int(time.time()))
        cur.execute(
            "INSERT INTO integrity_runs (check_time,source_type,source_ref,deep,file_count,issue_count) VALUES (?,?,?,?,?,?)",
            (run_check_time, "imported_csv", input_path, None, None, count),
        )
        run_id = cur.lastrowid

        for check_time, path, issue_type, details in rows:
            cur.execute(insert_sql, (run_id, check_time, path, issue_type, details))

        conn.commit()
        print(
            f"Imported {count} integrity issues into {db_path} "
            "(tables: integrity_runs, integrity_issues)"
        )
        return 0
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Import integrity issues CSV into SQLite")
    parser.add_argument("--input", required=True, help="Integrity issues CSV to import")
    parser.add_argument(
        "--db",
        default=os.path.join("data", "file_catalogue.db"),
        help="SQLite DB path (default: data/file_catalogue.db)",
    )
    args = parser.parse_args()
    return import_issues(args.input, args.db)


if __name__ == "__main__":
    raise SystemExit(main())
