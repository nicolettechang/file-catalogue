#!/usr/bin/env python3
"""Lightweight integrity checker (Phase 2)

Performs basic integrity checks on files accessible from this host.
Checks implemented (std-lib only):
- unreadable (cannot open)
- zero-byte files
- HDF5 header presence (magic bytes)
- NetCDF classic header presence (magic bytes)

Outputs findings to a SQLite table `integrity_issues` plus `integrity_runs`
(or CSV if --output CSV).

Note: for deeper format checks (full HDF5/NetCDF parsing) install `h5py`/`netCDF4`.
"""

from __future__ import annotations

import argparse
import csv
import os
import sqlite3
import sys
import time
from typing import Iterable, List, Optional


HDF5_MAGIC = b"\x89HDF\r\n\x1a\n"
NETCDF_MAGIC_PREFIX = b"CDF"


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


def read_head(path: str, n: int) -> bytes:
    with open(path, "rb") as fh:
        return fh.read(n)


def check_file(path: str, deep: bool = False) -> List[tuple]:
    """Return a list of (issue_type, details) tuples for `path`."""
    issues = []
    try:
        st = os.stat(path)
    except Exception as e:
        issues.append(("unreadable", f"stat error: {type(e).__name__}: {e}"))
        return issues

    size = getattr(st, "st_size", None)
    if size == 0:
        issues.append(("zero_size", "file size is zero"))

    # try open and read header
    try:
        head = read_head(path, 16)
    except Exception as e:
        issues.append(("unreadable", f"open/read error: {type(e).__name__}: {e}"))
        return issues

    # HDF5 check
    if head.startswith(HDF5_MAGIC):
        # header present; basic sanity: file length should be > len(magic)
        if size is not None and size < len(HDF5_MAGIC):
            issues.append(("hdf5_corrupt", "file smaller than HDF5 header"))
    else:
        # file extension suggests HDF5 but header missing
        if path.lower().endswith(('.h5', '.hdf5')):
            issues.append(("hdf5_header_missing", "missing HDF5 magic header"))

    # netCDF classic check (CDF\001 or CDF\002)
    if head.startswith(NETCDF_MAGIC_PREFIX):
        # further check: next byte is version 1 or 2
        if len(head) >= 4:
            ver = head[3]
            if ver not in (1, 2):
                issues.append(("netcdf_unexpected_version", f"version byte={ver}"))
    else:
        if path.lower().endswith('.nc'):
            issues.append(("netcdf_header_missing", "missing netCDF classic magic header"))

    return issues


def deep_check_file(path: str, issues: List[tuple]) -> List[tuple]:
    """Perform deeper format-specific checks if libraries are available.

    Returns the extended issues list.
    """
    try:
        import h5py  # type: ignore
        has_h5py = True
    except Exception:
        has_h5py = False

    try:
        import netCDF4  # type: ignore
        has_netcdf4 = True
    except Exception:
        has_netcdf4 = False

    lower = path.lower()
    if lower.endswith((".h5", ".hdf5")) and has_h5py:
        try:
            import h5py  # type: ignore

            with h5py.File(path, "r") as f:
                # attempt to list groups to force some IO
                _ = list(f.keys())
        except Exception as e:
            issues.append(("hdf5_deep_error", f"h5py error: {type(e).__name__}: {e}"))

    if lower.endswith(".nc") and has_netcdf4:
        try:
            import netCDF4  # type: ignore

            with netCDF4.Dataset(path, "r") as ds:
                _ = ds.dimensions.keys()
        except Exception as e:
            issues.append(("netcdf_deep_error", f"netCDF4 error: {type(e).__name__}: {e}"))

    return issues


def iter_paths_from_db(db_path: str) -> Iterable[str]:
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        # Prefer current file rows only; directories are catalogue metadata but
        # are not useful targets for content/header integrity checks.
        cur.execute("SELECT path FROM files_current WHERE file_type = 'file'")
        rows = cur.fetchall()
        if not rows:
            cur.execute("SELECT path FROM files_history WHERE file_type = 'file'")
            rows = cur.fetchall()
        for (p,) in rows:
            yield p
    finally:
        conn.close()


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


def write_issues_db(
    db_path: str,
    issues: List[tuple],
    source_type: str,
    source_ref: str,
    deep: bool,
    file_count: int,
) -> None:
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        ensure_integrity_schema(conn)
        now = int(time.time())
        cur.execute(
            "INSERT INTO integrity_runs (check_time,source_type,source_ref,deep,file_count,issue_count) VALUES (?,?,?,?,?,?)",
            (now, source_type, source_ref, 1 if deep else 0, file_count, len(issues)),
        )
        run_id = cur.lastrowid
        cur.executemany(
            "INSERT INTO integrity_issues (run_id,check_time,path,issue_type,details) VALUES (?,?,?,?,?)",
            [(run_id, now, p, t, d) for (p, t, d) in issues],
        )
        conn.commit()
    finally:
        conn.close()


def write_issues_csv(output_path: str, issues: List[tuple]):
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    now = int(time.time())
    with open(output_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["check_time", "path", "issue_type", "details"])
        for (p, t, d) in issues:
            writer.writerow([now, p, t, d])


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run lightweight integrity checks on files")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--db", help="SQLite DB to read paths from (files_current preferred)")
    group.add_argument("--input", help="CSV snapshot to read paths from")
    parser.add_argument("--deep", action="store_true", help="Perform deep checks using h5py/netCDF4 if installed on host")
    parser.add_argument("--output-db", help="Write issues to this SQLite DB (default: same as --db)")
    parser.add_argument("--output-csv", help="Write issues to CSV instead of DB")
    parser.add_argument("--limit", type=int, help="Limit number of files to check (for testing)")
    args = parser.parse_args(argv)

    paths: List[str] = []
    if args.db:
        for p in iter_paths_from_db(args.db):
            paths.append(p)
            if args.limit and len(paths) >= args.limit:
                break
    else:
        # read CSV snapshot
        with open(args.input, "r", newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            for r in reader:
                if r.get("file_type") != "file":
                    continue
                paths.append(r.get("path"))
                if args.limit and len(paths) >= args.limit:
                    break

    issues = []
    for p in paths:
        if not p:
            continue
        res = check_file(p)
        if args.deep:
            res = deep_check_file(p, res)
        for (t, d) in res:
            issues.append((p, t, d))

    if args.output_csv:
        write_issues_csv(args.output_csv, issues)
        print(f"Wrote {len(issues)} issues to {args.output_csv}")
    else:
        out_db = args.output_db or args.db
        if not out_db:
            print("No output DB specified; use --output-db or --output-csv", file=sys.stderr)
            return 2
        source_type = "database" if args.db else "snapshot_csv"
        source_ref = args.db or args.input or ""
        write_issues_db(out_db, issues, source_type, source_ref, args.deep, len(paths))
        print(
            f"Wrote {len(issues)} issues to {out_db} "
            "(tables: integrity_runs, integrity_issues)"
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
