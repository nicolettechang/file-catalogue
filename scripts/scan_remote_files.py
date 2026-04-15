#!/usr/bin/env python3
"""Remote filesystem scanner (Phase 1)

Walks configured roots and writes a metadata snapshot (CSV).

Design decisions:
- Scanner only writes snapshots (CSV). Importer will read snapshots and write DB.
- Uses standard library only.
"""

from __future__ import annotations

import argparse
import csv
import errno
import os
import sys
import time
from datetime import datetime
from typing import Iterable, List, Optional


def read_env_file(path: str) -> dict:
    """Read simple KEY=VALUE lines and return a dict.

    Ignores lines starting with # and blank lines. Does not expand variables.
    """
    result = {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" not in line:
                    continue
                k, v = line.split("=", 1)
                result[k.strip()] = v.strip()
    except FileNotFoundError:
        return {}
    return result


def split_csv_list(s: Optional[str]) -> List[str]:
    if not s:
        return []
    return [p.strip() for p in s.split(",") if p.strip()]


def iter_roots(cli_roots: Optional[str], env_roots: Optional[str]) -> List[str]:
    if cli_roots:
        return split_csv_list(cli_roots)
    return split_csv_list(env_roots)


def safe_owner_group(st):
    owner = None
    group = None
    try:
        import pwd
        owner = pwd.getpwuid(st.st_uid).pw_name
    except Exception:
        owner = str(st.st_uid)
    try:
        import grp
        group = grp.getgrgid(st.st_gid).gr_name
    except Exception:
        group = str(st.st_gid)
    return owner, group


def scan_path(root: str, excludes: Iterable[str], follow_symlinks: bool):
    """Yield metadata dicts for entries under root.

    Excludes are prefix matches against absolute paths.
    """
    root = os.path.abspath(root)
    if not os.path.exists(root):
        yield {
            "path": root,
            "name": os.path.basename(root),
            "parent_dir": os.path.dirname(root),
            "file_type": "missing",
            "extension": "",
            "size_bytes": "",
            "mtime": "",
            "owner": "",
            "group": "",
            "inode": "",
            "device": "",
            "symlink_target": "",
            "stat_error": "not_found",
        }
        return

    def excluded(path: str) -> bool:
        for e in excludes:
            if not e:
                continue
            # treat exclude as prefix match
            if path.startswith(os.path.abspath(e)):
                return True
        return False

    for dirpath, dirnames, filenames in os.walk(root, followlinks=follow_symlinks, onerror=lambda e: None):
        # consider dirpath
        try:
            abspath = os.path.abspath(dirpath)
        except Exception:
            continue
        if excluded(abspath):
            # prevent walking into excluded dirs
            dirnames[:] = []
            continue

        entries = list(dirnames) + list(filenames)
        for name in entries:
            full = os.path.join(dirpath, name)
            try:
                stat_func = os.stat if follow_symlinks else os.lstat
                st = stat_func(full)
                is_symlink = os.path.islink(full)
                file_type = "unknown"
                if os.path.isdir(full):
                    file_type = "dir"
                elif os.path.isfile(full):
                    file_type = "file"
                elif is_symlink:
                    file_type = "symlink"

                owner, group = safe_owner_group(st)

                size = st.st_size if hasattr(st, "st_size") else ""
                mtime = int(st.st_mtime) if hasattr(st, "st_mtime") else ""
                inode = getattr(st, "st_ino", "")
                device = getattr(st, "st_dev", "")
                ext = os.path.splitext(name)[1].lstrip(".")
                symlink_target = ""
                if is_symlink:
                    try:
                        symlink_target = os.readlink(full)
                    except Exception:
                        symlink_target = ""

                if excluded(os.path.abspath(full)):
                    continue

                yield {
                    "path": os.path.abspath(full),
                    "name": name,
                    "parent_dir": os.path.abspath(dirpath),
                    "file_type": file_type,
                    "extension": ext,
                    "size_bytes": size,
                    "mtime": mtime,
                    "owner": owner,
                    "group": group,
                    "inode": inode,
                    "device": device,
                    "symlink_target": symlink_target,
                    "stat_error": "",
                }
            except Exception as e:
                err = e
                yield {
                    "path": os.path.abspath(full),
                    "name": name,
                    "parent_dir": os.path.abspath(dirpath),
                    "file_type": "error",
                    "extension": "",
                    "size_bytes": "",
                    "mtime": "",
                    "owner": "",
                    "group": "",
                    "inode": "",
                    "device": "",
                    "symlink_target": "",
                    "stat_error": f"{type(err).__name__}: {err}",
                }


def write_csv(output_path: str, rows: Iterable[dict], fieldnames: List[str]):
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    with open(output_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            writer.writerow(r)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Scan remote files and emit metadata CSV snapshot")
    parser.add_argument("--roots", help="Comma-separated roots to scan (overrides config)")
    parser.add_argument("--excludes", help="Comma-separated paths to exclude")
    parser.add_argument("--output", help="Output CSV path (default data/scan_<ts>.csv)")
    parser.add_argument("--follow-symlinks", action="store_true", help="Follow symlinks while scanning")
    parser.add_argument("--config", default="config/example_paths.env", help="Path to env-style config file")
    args = parser.parse_args(argv)

    env = read_env_file(args.config)
    roots = iter_roots(args.roots, env.get("INDEX_PATHS"))
    if not roots:
        print("No roots configured. Provide --roots or set INDEX_PATHS in config/example_paths.env", file=sys.stderr)
        return 2

    excludes = split_csv_list(args.excludes or env.get("EXCLUDE_PATHS") or env.get("EXCLUDES"))

    ts = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    default_out = os.path.join("data", f"scan_{ts}.csv")
    out_path = args.output or default_out

    scan_time = int(time.time())

    # fields to output
    fieldnames = [
        "scan_time",
        "path",
        "name",
        "parent_dir",
        "file_type",
        "extension",
        "size_bytes",
        "mtime",
        "owner",
        "group",
        "inode",
        "device",
        "symlink_target",
        "stat_error",
    ]

    def rows():
        for root in roots:
            for item in scan_path(root, excludes, args.follow_symlinks):
                item_out = {k: item.get(k, "") for k in fieldnames if k != "scan_time"}
                item_out["scan_time"] = scan_time
                yield item_out

    try:
        write_csv(out_path, rows(), fieldnames)
        print(f"Wrote snapshot to {out_path}")
        return 0
    except OSError as e:
        print(f"Failed to write output: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
