#!/usr/bin/env python3
"""Import a CSV snapshot into a local SQLite database.

This importer maintains:
- `files_history` (append-only snapshots)
- `files_current` (current view, upserted by device+inode+path)
- `files_changes` (compact changelog of added/modified/deleted rows)
- `directories_current` (precomputed directory aggregates for fast browsing)
- `directories_history` (directory aggregates per scan for history/compare views)

Design: Uses only the standard library and keeps operations explicit (per-row
change detection) so the changelog is compact and easy to inspect.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sqlite3
import sys
import time
from typing import Dict, Iterable, List, Optional


CREATE_HISTORY_SQL = """
CREATE TABLE IF NOT EXISTS files_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_time INTEGER,
    path TEXT,
    name TEXT,
    parent_dir TEXT,
    file_type TEXT,
    extension TEXT,
    size_bytes INTEGER,
    mtime INTEGER,
    owner TEXT,
    group_name TEXT,
    inode INTEGER,
    device INTEGER,
    symlink_target TEXT,
    stat_error TEXT
);
"""

CREATE_CURRENT_SQL = """
CREATE TABLE IF NOT EXISTS files_current (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_time INTEGER,
    path TEXT,
    name TEXT,
    parent_dir TEXT,
    file_type TEXT,
    extension TEXT,
    size_bytes INTEGER,
    mtime INTEGER,
    owner TEXT,
    group_name TEXT,
    inode INTEGER,
    device INTEGER,
    symlink_target TEXT,
    stat_error TEXT,
    UNIQUE(device,inode,path)
);
"""

CREATE_CHANGES_SQL = """
CREATE TABLE IF NOT EXISTS files_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    change_time INTEGER,
    scan_time INTEGER,
    change_type TEXT,
    path TEXT,
    name TEXT,
    parent_dir TEXT,
    file_type TEXT,
    extension TEXT,
    size_bytes INTEGER,
    mtime INTEGER,
    owner TEXT,
    group_name TEXT,
    inode INTEGER,
    device INTEGER,
    symlink_target TEXT,
    stat_error TEXT,
    old_json TEXT,
    new_json TEXT
);
"""

CREATE_DIRECTORIES_CURRENT_SQL = """
CREATE TABLE IF NOT EXISTS directories_current (
    path TEXT PRIMARY KEY,
    scan_time INTEGER,
    total_size_bytes INTEGER,
    file_count INTEGER
);
"""

CREATE_DIRECTORIES_HISTORY_SQL = """
CREATE TABLE IF NOT EXISTS directories_history (
    path TEXT,
    scan_time INTEGER,
    total_size_bytes INTEGER,
    file_count INTEGER,
    PRIMARY KEY (path, scan_time)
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


def row_to_tuple(fieldnames: List[str], row: Dict[str, str]):
    # Order must match insert columns (excluding id)
    return (
        coerce_int(row.get("scan_time")),
        row.get("path") or None,
        row.get("name") or None,
        row.get("parent_dir") or None,
        row.get("file_type") or None,
        row.get("extension") or None,
        coerce_int(row.get("size_bytes")),
        coerce_int(row.get("mtime")),
        row.get("owner") or None,
        row.get("group") or None,
        coerce_int(row.get("inode")),
        coerce_int(row.get("device")),
        row.get("symlink_target") or None,
        row.get("stat_error") or None,
    )


def iter_csv_rows(input_path: str) -> Iterable[Dict[str, str]]:
    with open(input_path, "r", newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        for r in reader:
            yield r


def ancestor_directories(path: str) -> List[str]:
    """Return ancestor directories for a file path, nearest first."""
    current = os.path.dirname(path)
    results: List[str] = []
    while current and current not in results:
        results.append(current)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return results


def rebuild_directory_aggregates(cur: sqlite3.Cursor) -> None:
    """Recompute directory totals from files_current for fast UI browsing."""
    cur.execute("DELETE FROM directories_current")

    cur.execute("SELECT scan_time, path, file_type, size_bytes FROM files_current")
    rows = cur.fetchall()

    dir_info: Dict[str, Dict[str, int | None]] = {}

    for scan_time, path, file_type, size_bytes in rows:
        if not path:
            continue
        if file_type == "dir":
            info = dir_info.setdefault(
                path,
                {"scan_time": scan_time, "total_size_bytes": 0, "file_count": 0},
            )
            if info["scan_time"] is None or (scan_time is not None and scan_time > info["scan_time"]):
                info["scan_time"] = scan_time

    for scan_time, path, file_type, size_bytes in rows:
        if not path or file_type != "file":
            continue
        for directory in ancestor_directories(path):
            info = dir_info.setdefault(
                directory,
                {"scan_time": scan_time, "total_size_bytes": 0, "file_count": 0},
            )
            info["total_size_bytes"] = int(info["total_size_bytes"] or 0) + int(size_bytes or 0)
            info["file_count"] = int(info["file_count"] or 0) + 1
            if info["scan_time"] is None or (scan_time is not None and scan_time > info["scan_time"]):
                info["scan_time"] = scan_time

    cur.executemany(
        "INSERT INTO directories_current (path,scan_time,total_size_bytes,file_count) VALUES (?,?,?,?)",
        [
            (
                path,
                info["scan_time"],
                int(info["total_size_bytes"] or 0),
                int(info["file_count"] or 0),
            )
            for path, info in dir_info.items()
        ],
    )


def rebuild_directory_history(cur: sqlite3.Cursor, scan_time: int) -> None:
    """Recompute directory totals for a specific scan and store them in history."""
    cur.execute("DELETE FROM directories_history WHERE scan_time = ?", (scan_time,))
    cur.execute(
        """
        SELECT path, file_type, size_bytes
        FROM files_history
        WHERE scan_time = ?
        """,
        (scan_time,),
    )
    rows = cur.fetchall()

    dir_info: Dict[str, Dict[str, int]] = {}

    for path, file_type, size_bytes in rows:
        if not path:
            continue
        if file_type == "dir":
            dir_info.setdefault(path, {"total_size_bytes": 0, "file_count": 0})

    for path, file_type, size_bytes in rows:
        if not path or file_type != "file":
            continue
        for directory in ancestor_directories(path):
            info = dir_info.setdefault(directory, {"total_size_bytes": 0, "file_count": 0})
            info["total_size_bytes"] += int(size_bytes or 0)
            info["file_count"] += 1

    cur.executemany(
        "INSERT INTO directories_history (path,scan_time,total_size_bytes,file_count) VALUES (?,?,?,?)",
        [
            (path, scan_time, info["total_size_bytes"], info["file_count"])
            for path, info in dir_info.items()
        ],
    )


def import_snapshot(input_path: str, db_path: str) -> int:
    if not os.path.exists(input_path):
        print(f"Input snapshot not found: {input_path}", file=sys.stderr)
        return 2

    os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)

    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        cur.execute(CREATE_HISTORY_SQL)
        cur.execute(CREATE_CURRENT_SQL)
        cur.execute(CREATE_CHANGES_SQL)
        cur.execute(CREATE_DIRECTORIES_CURRENT_SQL)
        cur.execute(CREATE_DIRECTORIES_HISTORY_SQL)
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_directories_current_scan_time ON directories_current(scan_time)"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_directories_history_scan_time ON directories_history(scan_time)"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_directories_history_path ON directories_history(path)"
        )

        history_insert_sql = (
            "INSERT INTO files_history (scan_time,path,name,parent_dir,file_type,extension,"
            "size_bytes,mtime,owner,group_name,inode,device,symlink_target,stat_error)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
        )

        current_upsert_sql = (
            "INSERT INTO files_current (scan_time,path,name,parent_dir,file_type,extension,"
            "size_bytes,mtime,owner,group_name,inode,device,symlink_target,stat_error)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(device,inode,path) DO UPDATE SET "
            "scan_time=excluded.scan_time, size_bytes=excluded.size_bytes, mtime=excluded.mtime,"
            " owner=excluded.owner, group_name=excluded.group_name, file_type=excluded.file_type,"
            " extension=excluded.extension, parent_dir=excluded.parent_dir,"
            " symlink_target=excluded.symlink_target, stat_error=excluded.stat_error"
        )

        changes_insert_sql = (
            "INSERT INTO files_changes (change_time,scan_time,change_type,path,name,parent_dir,file_type,extension,"
            "size_bytes,mtime,owner,group_name,inode,device,symlink_target,stat_error,old_json,new_json)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
        )

        # load existing current rows into memory to detect deletions and modifications
        cur.execute(
            "SELECT id,scan_time,path,name,parent_dir,file_type,extension,size_bytes,mtime,owner,group_name,inode,device,symlink_target,stat_error FROM files_current"
        )
        existing = {}
        for r in cur.fetchall():
            (rid, rscan, rpath, rname, rparent, rtype, rext, rsize, rmtime, rowner, rgroup, rinode, rdevice, rsymlink, rstat) = r
            key = f"{rdevice or ''}|{rinode or ''}|{rpath or ''}"
            existing[key] = {
                "id": rid,
                "scan_time": rscan,
                "path": rpath,
                "name": rname,
                "parent_dir": rparent,
                "file_type": rtype,
                "extension": rext,
                "size_bytes": rsize,
                "mtime": rmtime,
                "owner": rowner,
                "group_name": rgroup,
                "inode": rinode,
                "device": rdevice,
                "symlink_target": rsymlink,
                "stat_error": rstat,
            }

        count = 0
        scan_now = int(time.time())
        for row in iter_csv_rows(input_path):
            tup = row_to_tuple(list(row.keys()), row)

            # append to history
            cur.execute(history_insert_sql, tup)

            # build key and new dict
            device = tup[11]
            inode = tup[10]
            path = tup[1]
            key = f"{device or ''}|{inode or ''}|{path or ''}"

            new_fields = {
                "scan_time": tup[0],
                "path": tup[1],
                "name": tup[2],
                "parent_dir": tup[3],
                "file_type": tup[4],
                "extension": tup[5],
                "size_bytes": tup[6],
                "mtime": tup[7],
                "owner": tup[8],
                "group_name": tup[9],
                "inode": tup[10],
                "device": tup[11],
                "symlink_target": tup[12],
                "stat_error": tup[13],
            }

            if key in existing:
                old = existing.pop(key)
                # detect changes in a selection of fields
                diffs = {}
                for f in ["size_bytes", "mtime", "owner", "group_name", "file_type", "extension", "parent_dir", "symlink_target", "stat_error"]:
                    if (old.get(f) is None and new_fields.get(f) is not None) or (old.get(f) is not None and new_fields.get(f) is None) or (old.get(f) != new_fields.get(f)):
                        diffs[f] = {"old": old.get(f), "new": new_fields.get(f)}

                if diffs:
                    cur.execute(
                        changes_insert_sql,
                        (
                            int(time.time()),
                            tup[0],
                            "modified",
                            new_fields["path"],
                            new_fields["name"],
                            new_fields["parent_dir"],
                            new_fields["file_type"],
                            new_fields["extension"],
                            new_fields["size_bytes"],
                            new_fields["mtime"],
                            new_fields["owner"],
                            new_fields["group_name"],
                            new_fields["inode"],
                            new_fields["device"],
                            new_fields["symlink_target"],
                            new_fields["stat_error"],
                            json.dumps(old),
                            json.dumps(new_fields),
                        ),
                    )

                # upsert current
                cur.execute(current_upsert_sql, tup)
            else:
                # new file
                cur.execute(current_upsert_sql, tup)
                cur.execute(
                    changes_insert_sql,
                    (
                        int(time.time()),
                        tup[0],
                        "added",
                        new_fields["path"],
                        new_fields["name"],
                        new_fields["parent_dir"],
                        new_fields["file_type"],
                        new_fields["extension"],
                        new_fields["size_bytes"],
                        new_fields["mtime"],
                        new_fields["owner"],
                        new_fields["group_name"],
                        new_fields["inode"],
                        new_fields["device"],
                        new_fields["symlink_target"],
                        new_fields["stat_error"],
                        None,
                        json.dumps(new_fields),
                    ),
                )

            count += 1

        # any remaining in `existing` were not seen in this snapshot -> deleted
        for key, old in existing.items():
            cur.execute(
                changes_insert_sql,
                (
                    int(time.time()),
                    scan_now,
                    "deleted",
                    old.get("path"),
                    old.get("name"),
                    old.get("parent_dir"),
                    old.get("file_type"),
                    old.get("extension"),
                    old.get("size_bytes"),
                    old.get("mtime"),
                    old.get("owner"),
                    old.get("group_name"),
                    old.get("inode"),
                    old.get("device"),
                    old.get("symlink_target"),
                    old.get("stat_error"),
                    json.dumps(old),
                    None,
                ),
            )
            # remove from current
            cur.execute("DELETE FROM files_current WHERE id = ?", (old.get("id"),))

        snapshot_scan_time = None
        cur.execute("SELECT scan_time FROM files_current ORDER BY scan_time DESC LIMIT 1")
        latest_current = cur.fetchone()
        if latest_current and latest_current[0] is not None:
            snapshot_scan_time = int(latest_current[0])

        rebuild_directory_aggregates(cur)
        if snapshot_scan_time is not None:
            rebuild_directory_history(cur, snapshot_scan_time)
        conn.commit()

        print(
            f"Imported {count} rows into {db_path} "
            "(history + current + directory aggregates + directory history) and recorded changes"
        )
        return 0
    finally:
        conn.close()


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="Import CSV snapshot into SQLite DB")
    parser.add_argument("--input", required=True, help="Path to CSV snapshot produced by scanner")
    parser.add_argument("--db", default="data/file_catalogue.db", help="SQLite DB path to write into")
    args = parser.parse_args(argv)

    return import_snapshot(args.input, args.db)


if __name__ == "__main__":
    raise SystemExit(main())
