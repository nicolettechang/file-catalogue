# Architecture (starter notes)

Goal
----
Index file metadata and locations on remote systems without copying file contents locally.

High-level components
---------------------
- Scanner: walks configured paths (local mounts or remote mounts) and records metadata (path, size, mtime, checksums optional).
- Store: lightweight metadata store (SQLite for small installs, Postgres for larger deployments).
- Search API / CLI: query the metadata store and return results (paths, filters, pagination).

Design notes
------------
- Keep the index small — store metadata only.
- Support snapshotting of metadata (JSON or DB dumps) for audit/history.
- Authentication and remote access are out of scope for initial skeleton.

Next steps
----------
1. Implement a basic scanner that records rows into SQLite.
2. Provide a simple CLI to query by filename prefix and by modification time.
