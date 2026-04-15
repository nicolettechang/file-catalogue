#!/usr/bin/env python3
"""Minimal read-only directory tree browser for the file catalogue.

Serves a small HTML UI from the local SQLite catalogue so directories can be
clicked through like a filesystem tree. File contents are not exposed; this is
metadata browsing only.
"""

from __future__ import annotations

import argparse
import html
import os
import sqlite3
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import List, Optional
from urllib.parse import parse_qs, quote, urlparse

HIDDEN_NAMES = {
    ".ds_store",
    ".git",
    ".ipynb_checkpoints",
    "__pycache__",
    "thumbs.db",
}

HIDDEN_SUFFIXES = {
    ".pyc",
    ".pyo",
    ".swp",
    ".tmp",
    ".temp",
    "~",
}


def format_mtime(value: Optional[int]) -> str:
    if value in (None, ""):
        return ""
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    except Exception:
        return str(value)


def human_size(value: Optional[int]) -> str:
    if value in (None, ""):
        return ""
    try:
        size = float(value)
    except Exception:
        return str(value)
    units = ["B", "KB", "MB", "GB", "TB"]
    for unit in units:
        if size < 1024.0 or unit == units[-1]:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return str(value)


def format_directory_summary(size_value: Optional[int], file_count: Optional[int], file_type: Optional[str]) -> str:
    size_text = human_size(size_value)
    if file_type != "dir":
        return size_text
    count = 0 if file_count in (None, "") else int(file_count)
    label = "file" if count == 1 else "files"
    if size_text:
        return f"{size_text}, {count} {label}"
    return f"{count} {label}"


def format_delta(value: Optional[int]) -> str:
    if value is None:
        return ""
    if value > 0:
        return f"+{value}"
    return str(value)


def breadcrumb_html(path: str) -> str:
    if not path or path == "/":
        return '<a href="/">roots</a>'

    parts = [p for p in path.split("/") if p]
    crumbs = ['<a href="/">roots</a>']
    current = ""
    for part in parts:
        current = f"{current}/{part}"
        crumbs.append(
            f'<a href="/browse?path={quote(current)}">{html.escape(part)}</a>'
        )
    return " / ".join(crumbs)


def search_form_html(query: str = "") -> str:
    return (
        '<form action="/search" method="get" style="margin: 16px 0 20px 0;">'
        f'<input type="text" name="q" value="{html.escape(query)}" '
        'placeholder="Search by filename or path" '
        'style="width: min(520px, 100%); padding: 10px 12px; border: 1px solid #d9d2c3; border-radius: 8px; font: inherit;"> '
        '<button type="submit" '
        'style="padding: 10px 14px; border: 1px solid #1e6a52; background: #1e6a52; color: white; border-radius: 8px; font: inherit; cursor: pointer;">'
        "Search"
        "</button>"
        "</form>"
    )


def is_noise_entry(name: Optional[str], path: Optional[str]) -> bool:
    name_value = (name or "").strip()
    if not name_value:
        return False

    lower_name = name_value.lower()
    lower_path = (path or "").lower()

    if lower_name in HIDDEN_NAMES:
        return True
    if lower_name.startswith(".") and lower_name not in {".", ".."}:
        return True
    if "checkpoint" in lower_name:
        return True
    if any(lower_name.endswith(suffix) for suffix in HIDDEN_SUFFIXES):
        return True
    if "/.ipynb_checkpoints/" in lower_path or "/__pycache__/" in lower_path:
        return True
    return False


def normalize_sort(sort_key: str, sort_order: str) -> tuple[str, str]:
    allowed_keys = {"name", "type", "size", "mtime"}
    allowed_orders = {"asc", "desc"}
    key = sort_key if sort_key in allowed_keys else "name"
    order = sort_order if sort_order in allowed_orders else "asc"
    return key, order


def next_sort_order(current_key: str, current_order: str, clicked_key: str) -> str:
    if current_key == clicked_key and current_order == "asc":
        return "desc"
    return "asc"


def sort_link(base_path: str, label: str, clicked_key: str, current_key: str, current_order: str, extra_params: Optional[dict[str, str]] = None) -> str:
    next_order = next_sort_order(current_key, current_order, clicked_key)
    params = {"sort": clicked_key, "order": next_order}
    if extra_params:
        params.update(extra_params)
    query = "&".join(f"{quote(str(k))}={quote(str(v))}" for k, v in params.items())
    arrow = ""
    if current_key == clicked_key:
        arrow = " ▲" if current_order == "asc" else " ▼"
    return f'<a href="{base_path}?{query}">{html.escape(label)}{arrow}</a>'


def directory_order_sql(sort_key: str, sort_order: str) -> str:
    direction = "DESC" if sort_order == "desc" else "ASC"
    mapping = {
        "name": f"CASE WHEN file_type = 'dir' THEN 0 ELSE 1 END, lower(name) {direction}, lower(path) ASC",
        "type": f"CASE WHEN file_type = 'dir' THEN 0 ELSE 1 END, lower(file_type) {direction}, lower(name) ASC",
        "size": f"CASE WHEN file_type = 'dir' THEN 0 ELSE 1 END, COALESCE(display_size, -1) {direction}, lower(name) ASC",
        "mtime": f"CASE WHEN file_type = 'dir' THEN 0 ELSE 1 END, COALESCE(mtime, -1) {direction}, lower(name) ASC",
    }
    return mapping[sort_key]


def search_order_sql(sort_key: str, sort_order: str) -> str:
    direction = "DESC" if sort_order == "desc" else "ASC"
    mapping = {
        "name": f"CASE WHEN file_type = 'dir' THEN 0 ELSE 1 END, lower(path) {direction}",
        "type": f"CASE WHEN file_type = 'dir' THEN 0 ELSE 1 END, lower(file_type) {direction}, lower(path) ASC",
        "size": f"CASE WHEN file_type = 'dir' THEN 0 ELSE 1 END, COALESCE(display_size, -1) {direction}, lower(path) ASC",
        "mtime": f"CASE WHEN file_type = 'dir' THEN 0 ELSE 1 END, COALESCE(mtime, -1) {direction}, lower(path) ASC",
    }
    return mapping[sort_key]


def has_directory_aggregates(conn: sqlite3.Connection) -> bool:
    cur = conn.cursor()
    cur.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'directories_current' LIMIT 1"
    )
    return cur.fetchone() is not None


def has_directory_history(conn: sqlite3.Connection) -> bool:
    cur = conn.cursor()
    cur.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'directories_history' LIMIT 1"
    )
    return cur.fetchone() is not None


def detect_roots(conn: sqlite3.Connection) -> List[str]:
    cur = conn.cursor()
    cur.execute(
        """
        SELECT DISTINCT parent_dir
        FROM files_current
        WHERE parent_dir IS NOT NULL
          AND parent_dir != ''
          AND parent_dir NOT IN (SELECT path FROM files_current)
        ORDER BY parent_dir
        """
    )
    roots = [row[0] for row in cur.fetchall() if row[0]]
    if roots:
        return roots

    cur.execute("SELECT DISTINCT parent_dir FROM files_current WHERE parent_dir IS NOT NULL AND parent_dir != '' ORDER BY parent_dir")
    return [row[0] for row in cur.fetchall() if row[0]]


def render_roots(conn: sqlite3.Connection) -> str:
    roots = detect_roots(conn)
    items = []
    for root in roots:
        if is_noise_entry(os.path.basename(root), root):
            continue
        items.append(
            "<li>"
            f'<a href="/browse?path={quote(root)}">{html.escape(root)}</a>'
            "</li>"
        )
    if not items:
        items.append("<li>No catalogue roots found.</li>")
    return (
        "<h1>Catalogue Roots</h1>"
        "<p>Click a root to browse the indexed snapshot as a directory tree.</p>"
        f"{search_form_html()}"
        f"<ul>{''.join(items)}</ul>"
    )


def render_directory(conn: sqlite3.Connection, path: str, sort_key: str, sort_order: str) -> str:
    sort_key, sort_order = normalize_sort(sort_key, sort_order)
    cur = conn.cursor()
    if has_directory_aggregates(conn):
        cur.execute(
            f"""
            SELECT *
            FROM (
                SELECT
                    fc.path,
                    fc.name,
                    fc.file_type,
                    fc.size_bytes,
                    fc.mtime,
                    fc.stat_error,
                    CASE
                        WHEN fc.file_type = 'dir' THEN COALESCE(dc.total_size_bytes, 0)
                        ELSE fc.size_bytes
                    END AS display_size,
                    CASE
                        WHEN fc.file_type = 'dir' THEN COALESCE(dc.file_count, 0)
                        ELSE NULL
                    END AS display_count
                FROM files_current fc
                LEFT JOIN directories_current dc ON dc.path = fc.path
                WHERE fc.parent_dir = ?
            )
            ORDER BY {directory_order_sql(sort_key, sort_order)}
            """,
            (path,),
        )
    else:
        cur.execute(
            f"""
            SELECT *
            FROM (
                SELECT
                    path,
                    name,
                    file_type,
                    size_bytes,
                    mtime,
                    stat_error,
                    CASE
                        WHEN file_type = 'dir' THEN (
                            SELECT COALESCE(SUM(child.size_bytes), 0)
                            FROM files_current child
                            WHERE child.file_type = 'file'
                              AND (child.path = files_current.path OR child.path LIKE files_current.path || '/%')
                        )
                        ELSE size_bytes
                    END AS display_size,
                    CASE
                        WHEN file_type = 'dir' THEN (
                            SELECT COUNT(*)
                            FROM files_current child
                            WHERE child.file_type = 'file'
                              AND (child.path = files_current.path OR child.path LIKE files_current.path || '/%')
                        )
                        ELSE NULL
                    END AS display_count
                FROM files_current
                WHERE parent_dir = ?
            )
            ORDER BY {directory_order_sql(sort_key, sort_order)}
            """,
            (path,),
        )
    rows = cur.fetchall()

    if path != "/":
        parent = os.path.dirname(path.rstrip("/")) or "/"
        up_link = f'<p><a href="/browse?path={quote(parent)}">..</a></p>'
    else:
        up_link = ""

    body_rows = []
    for row_path, name, file_type, size_bytes, mtime, stat_error, display_size, display_count in rows:
        if is_noise_entry(name, row_path):
            continue
        is_dir = file_type == "dir"
        link = (
            f'/browse?path={quote(row_path)}'
            if is_dir
            else f'/file?path={quote(row_path)}'
        )
        display_name = f"{name}/" if is_dir else name
        body_rows.append(
            "<tr>"
            f'<td><a href="{link}">{html.escape(display_name)}</a></td>'
            f"<td>{html.escape(file_type or '')}</td>"
            f"<td>{html.escape(format_directory_summary(display_size, display_count, file_type))}</td>"
            f"<td>{html.escape(format_mtime(mtime))}</td>"
            f"<td>{html.escape(stat_error or '')}</td>"
            "</tr>"
        )

    if not body_rows:
        body_rows.append(
            '<tr><td colspan="5">No child entries found for this directory.</td></tr>'
        )

    return (
        f"<h1>{html.escape(path)}</h1>"
        f"<p>{breadcrumb_html(path)}</p>"
        f"{search_form_html()}"
        f'<p><a href="/history?path={quote(path)}">View directory history</a></p>'
        f"{up_link}"
        "<table>"
        "<thead><tr>"
        f"<th>{sort_link('/browse', 'Name', 'name', sort_key, sort_order, {'path': path})}</th>"
        f"<th>{sort_link('/browse', 'Type', 'type', sort_key, sort_order, {'path': path})}</th>"
        f"<th>{sort_link('/browse', 'Size', 'size', sort_key, sort_order, {'path': path})}</th>"
        f"<th>{sort_link('/browse', 'Modified', 'mtime', sort_key, sort_order, {'path': path})}</th>"
        "<th>Status</th>"
        "</tr></thead>"
        f"<tbody>{''.join(body_rows)}</tbody>"
        "</table>"
    )


def render_file(conn: sqlite3.Connection, path: str) -> str:
    cur = conn.cursor()
    cur.execute(
        """
        SELECT path, name, parent_dir, file_type, extension, size_bytes, mtime,
               owner, group_name, inode, device, symlink_target, stat_error
        FROM files_current
        WHERE path = ?
        LIMIT 1
        """,
        (path,),
    )
    row = cur.fetchone()
    if row is None:
        return f"<h1>Not found</h1><p>No catalogue entry found for {html.escape(path)}.</p>"

    (
        row_path,
        name,
        parent_dir,
        file_type,
        extension,
        size_bytes,
        mtime,
        owner,
        group_name,
        inode,
        device,
        symlink_target,
        stat_error,
    ) = row

    details = [
        ("Path", row_path),
        ("Name", name),
        ("Parent", parent_dir),
        ("Type", file_type),
        ("Extension", extension),
        ("Size", human_size(size_bytes)),
        ("Modified", format_mtime(mtime)),
        ("Owner", owner),
        ("Group", group_name),
        ("Inode", inode),
        ("Device", device),
        ("Symlink target", symlink_target),
        ("Status", stat_error),
    ]
    items = "".join(
        f"<tr><th>{html.escape(str(label))}</th><td>{html.escape('' if value is None else str(value))}</td></tr>"
        for label, value in details
    )
    back_link = (
        f'<p><a href="/browse?path={quote(parent_dir or "/")}">Back to directory</a></p>'
    )
    return (
        f"<h1>{html.escape(row_path)}</h1>"
        f"<p>{breadcrumb_html(parent_dir or '/')}</p>"
        f"{search_form_html()}"
        f"{back_link}"
        f"<table><tbody>{items}</tbody></table>"
        "<p>Contents are not stored locally. This browser shows catalogue metadata only.</p>"
    )


def render_history(conn: sqlite3.Connection, path: str) -> str:
    if not has_directory_history(conn):
        return (
            f"<h1>History</h1>"
            f"<p>No precomputed directory history is available for <code>{html.escape(path)}</code>.</p>"
            "<p>Re-import a snapshot to populate <code>directories_history</code>.</p>"
        )

    cur = conn.cursor()
    cur.execute(
        """
        SELECT scan_time, total_size_bytes, file_count
        FROM directories_history
        WHERE path = ?
        ORDER BY scan_time DESC
        LIMIT 100
        """,
        (path,),
    )
    rows = cur.fetchall()

    if not rows:
        return (
            f"<h1>History</h1>"
            f"<p>No directory history found for <code>{html.escape(path)}</code>.</p>"
        )

    body_rows = []
    previous_size = None
    previous_count = None
    for scan_time, total_size_bytes, file_count in rows:
        size_delta = None if previous_size is None else int(total_size_bytes or 0) - int(previous_size or 0)
        count_delta = None if previous_count is None else int(file_count or 0) - int(previous_count or 0)
        body_rows.append(
            "<tr>"
            f"<td>{html.escape(format_mtime(scan_time))}</td>"
            f"<td>{html.escape(human_size(total_size_bytes))}</td>"
            f"<td>{html.escape(str(file_count or 0))}</td>"
            f"<td>{html.escape(format_delta(size_delta))}</td>"
            f"<td>{html.escape(format_delta(count_delta))}</td>"
            "</tr>"
        )
        previous_size = total_size_bytes
        previous_count = file_count

    return (
        f"<h1>Directory History</h1>"
        f"<p>{breadcrumb_html(path)}</p>"
        f"{search_form_html()}"
        f'<p><a href="/browse?path={quote(path)}">Back to directory</a></p>'
        "<table>"
        "<thead><tr><th>Scan Time</th><th>Total Size</th><th>Files</th><th>Size Delta</th><th>File Delta</th></tr></thead>"
        f"<tbody>{''.join(body_rows)}</tbody>"
        "</table>"
        "<p>`Status` in directory and file views comes from the stored `stat_error` field. "
        "It is blank for normal entries and shows scanner-side metadata problems such as permission or stat failures.</p>"
    )


def render_search(conn: sqlite3.Connection, query: str, sort_key: str, sort_order: str) -> str:
    query = (query or "").strip()
    sort_key, sort_order = normalize_sort(sort_key, sort_order)
    if not query:
        return (
            "<h1>Search</h1>"
            "<p>Enter part of a filename or path.</p>"
            f"{search_form_html()}"
        )

    pattern = f"%{query.lower()}%"
    cur = conn.cursor()
    if has_directory_aggregates(conn):
        cur.execute(
            f"""
            SELECT *
            FROM (
                SELECT
                    fc.path,
                    fc.name,
                    fc.parent_dir,
                    fc.file_type,
                    fc.size_bytes,
                    fc.mtime,
                    CASE
                        WHEN fc.file_type = 'dir' THEN COALESCE(dc.total_size_bytes, 0)
                        ELSE fc.size_bytes
                    END AS display_size,
                    CASE
                        WHEN fc.file_type = 'dir' THEN COALESCE(dc.file_count, 0)
                        ELSE NULL
                    END AS display_count
                FROM files_current fc
                LEFT JOIN directories_current dc ON dc.path = fc.path
                WHERE lower(fc.path) LIKE ?
                   OR lower(fc.name) LIKE ?
            )
            ORDER BY {search_order_sql(sort_key, sort_order)}
            LIMIT 200
            """,
            (pattern, pattern),
        )
    else:
        cur.execute(
            f"""
            SELECT *
            FROM (
                SELECT
                    path,
                    name,
                    parent_dir,
                    file_type,
                    size_bytes,
                    mtime,
                    CASE
                        WHEN file_type = 'dir' THEN (
                            SELECT COALESCE(SUM(child.size_bytes), 0)
                            FROM files_current child
                            WHERE child.file_type = 'file'
                              AND (child.path = files_current.path OR child.path LIKE files_current.path || '/%')
                        )
                        ELSE size_bytes
                    END AS display_size,
                    CASE
                        WHEN file_type = 'dir' THEN (
                            SELECT COUNT(*)
                            FROM files_current child
                            WHERE child.file_type = 'file'
                              AND (child.path = files_current.path OR child.path LIKE files_current.path || '/%')
                        )
                        ELSE NULL
                    END AS display_count
                FROM files_current
                WHERE lower(path) LIKE ?
                   OR lower(name) LIKE ?
            )
            ORDER BY {search_order_sql(sort_key, sort_order)}
            LIMIT 200
            """,
            (pattern, pattern),
        )
    rows = cur.fetchall()

    body_rows = []
    for row_path, name, parent_dir, file_type, size_bytes, mtime, display_size, display_count in rows:
        if is_noise_entry(name, row_path):
            continue
        link = (
            f'/browse?path={quote(row_path)}'
            if file_type == "dir"
            else f'/file?path={quote(row_path)}'
        )
        body_rows.append(
            "<tr>"
            f'<td><a href="{link}">{html.escape(row_path)}</a></td>'
            f"<td>{html.escape(file_type or '')}</td>"
            f"<td>{html.escape(format_directory_summary(display_size, display_count, file_type))}</td>"
            f"<td>{html.escape(format_mtime(mtime))}</td>"
            f"<td>{html.escape(parent_dir or '')}</td>"
            "</tr>"
        )

    if not body_rows:
        body_rows.append('<tr><td colspan="5">No matches found.</td></tr>')

    return (
        f"<h1>Search Results</h1>"
        f"<p>Query: <code>{html.escape(query)}</code></p>"
        f"{search_form_html(query)}"
        "<table>"
        "<thead><tr>"
        f"<th>{sort_link('/search', 'Path', 'name', sort_key, sort_order, {'q': query})}</th>"
        f"<th>{sort_link('/search', 'Type', 'type', sort_key, sort_order, {'q': query})}</th>"
        f"<th>{sort_link('/search', 'Size', 'size', sort_key, sort_order, {'q': query})}</th>"
        f"<th>{sort_link('/search', 'Modified', 'mtime', sort_key, sort_order, {'q': query})}</th>"
        "<th>Parent</th>"
        "</tr></thead>"
        f"<tbody>{''.join(body_rows)}</tbody>"
        "</table>"
    )


def page_template(body: str) -> bytes:
    doc = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>File Catalogue Tree Browser</title>
  <style>
    :root {{
      --bg: #f6f3ec;
      --panel: #fffdf8;
      --ink: #1f2a20;
      --muted: #667067;
      --line: #d9d2c3;
      --accent: #1e6a52;
      --accent-soft: #e2f0ea;
    }}
    body {{
      margin: 0;
      font-family: Georgia, "Times New Roman", serif;
      background: linear-gradient(180deg, #efe7d9 0%, var(--bg) 100%);
      color: var(--ink);
    }}
    main {{
      max-width: 1100px;
      margin: 0 auto;
      padding: 24px;
    }}
    .panel {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 14px;
      padding: 20px 24px;
      box-shadow: 0 14px 40px rgba(52, 42, 22, 0.08);
    }}
    h1 {{
      margin-top: 0;
      font-size: 1.8rem;
    }}
    p, li, td, th {{
      line-height: 1.4;
    }}
    a {{
      color: var(--accent);
      text-decoration: none;
    }}
    a:hover {{
      text-decoration: underline;
    }}
    table {{
      width: 100%;
      border-collapse: collapse;
      margin-top: 16px;
      font-size: 0.97rem;
    }}
    th, td {{
      border-bottom: 1px solid var(--line);
      padding: 10px 8px;
      text-align: left;
      vertical-align: top;
    }}
    th {{
      color: var(--muted);
      font-weight: 600;
    }}
    code {{
      background: var(--accent-soft);
      padding: 2px 5px;
      border-radius: 4px;
    }}
    .topbar {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 16px;
      margin-bottom: 14px;
      color: var(--muted);
    }}
  </style>
</head>
<body>
  <main>
    <div class="panel">
      <div class="topbar">
        <div><strong>File Catalogue</strong> tree browser</div>
        <div><a href="/">Roots</a></div>
      </div>
      {body}
    </div>
  </main>
</body>
</html>
"""
    return doc.encode("utf-8")


def make_handler(db_path: str):
    class TreeBrowserHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            params = parse_qs(parsed.query)
            requested_path = params.get("path", [""])[0]
            sort_key = params.get("sort", ["name"])[0]
            sort_order = params.get("order", ["asc"])[0]

            conn = sqlite3.connect(db_path)
            try:
                if parsed.path == "/":
                    body = render_roots(conn)
                elif parsed.path == "/browse":
                    body = render_directory(conn, requested_path or "/", sort_key, sort_order)
                elif parsed.path == "/file":
                    body = render_file(conn, requested_path)
                elif parsed.path == "/history":
                    body = render_history(conn, requested_path)
                elif parsed.path == "/search":
                    body = render_search(conn, params.get("q", [""])[0], sort_key, sort_order)
                else:
                    self.send_error(404, "Not Found")
                    return
            finally:
                conn.close()

            payload = page_template(body)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args) -> None:
            return

    return TreeBrowserHandler


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a small tree browser for the file catalogue")
    parser.add_argument("--db", default=os.path.join("data", "file_catalogue.db"), help="SQLite DB path")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host")
    parser.add_argument("--port", type=int, default=8003, help="Bind port")
    args = parser.parse_args()

    db_path = os.path.expanduser(args.db)
    if not os.path.exists(db_path):
        raise SystemExit(f"SQLite database not found: {db_path}")

    server = ThreadingHTTPServer((args.host, args.port), make_handler(db_path))
    print(f"Serving tree browser for: {db_path}")
    print(f"Open: http://{args.host}:{args.port}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
