# file-catalogue

Lightweight catalogue/index system to index, track, and search files on a remote server without copying data locally.

Project goals
- Index file metadata and locations on remote servers
- Store lightweight snapshots and search indexes (no file contents copied)
- Provide APIs/CLI for querying and updating the catalogue

Repository layout

- config/: runtime configuration examples
- docs/: high-level architecture and notes
- scripts/: small helper scripts and CLI examples
- sql/: example SQL schema and queries
- data/: optional local artifacts (kept out of VCS)
- logs/: runtime logs (kept out of VCS)
- requirements.txt: minimal dependencies

Quick start
1. Create a virtualenv and install dependencies:

   python -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt

2. Edit `config/example_paths.env` to configure paths and DB URL for local development.

Whole workflow
1. Configure scan roots in `config/example_paths.env`.
2. Run a remote scan to produce a CSV snapshot and fetch it locally.
3. Import the snapshot into `data/file_catalogue.db`.
4. Browse the current catalogue in Datasette or the tree browser.
5. Run remote integrity checks when files only exist on the remote host.
6. Import integrity results into the same SQLite DB.
7. Use history tables to compare file or directory state across scans.

Example end-to-end flow

```bash
# 1. Run a remote scan
bash scripts/remote_scan_and_fetch.sh \
  -t user@remote \
  -p /home/user/file-catalogue \
  -m python/3.9

# 2. Import the latest snapshot
python3 scripts/import_snapshot.py \
  --input data/scan_<timestamp>.csv \
  --db data/file_catalogue.db

# 3. Launch a browser UI
bash scripts/run_tree_browser.sh
# or
bash scripts/run_datasette.sh

# 4. Run remote integrity checks
bash scripts/remote_check_integrity_and_fetch.sh \
  -t user@remote \
  -p /home/user/file-catalogue \
  --remote-input /tmp/scan_<timestamp>.csv

# 5. Import integrity results
python3 scripts/import_integrity_issues.py \
  --input data/integrity_<timestamp>.csv \
  --db data/file_catalogue.db
```

Minimal local UI
The project now includes a small Datasette launcher so you can browse the SQLite catalogue in a browser.

Example:

```bash
bash scripts/run_datasette.sh
```

By default this opens `data/file_catalogue.db` on `http://127.0.0.1:8001/`.

You can point it at a different database:

```bash
bash scripts/run_datasette.sh --db data/custom_catalogue.db
```

Long-running remote scans

If a remote scan may take a long time, you can start it in detached mode so it
keeps running even if your terminal or SSH session drops:

```bash
bash scripts/remote_scan_and_fetch.sh \
  -t user@remote \
  -p /home/user/file-catalogue \
  -R /mnt/archive \
  -m python/3.9 \
  --detach
```

This returns immediately and prints the remote output/log paths. After the run
finishes, fetch the CSV with `scp`.

Scheduled automation

The repo also includes a wrapper that automates the full refresh workflow using
detached remote scan mode:

```bash
bash scripts/weekly_refresh.sh \
  -t user@remote \
  -p /home/user/file-catalogue \
  -m python/3.9
```

This wrapper will:
- start a detached remote scan
- wait for the remote snapshot to finish
- fetch and import the snapshot into `data/file_catalogue.db`
- run remote integrity checks
- fetch and import integrity results into the same DB

That makes it suitable for a weekly scheduled job, for example every Friday.

If you want one scheduled run to refresh multiple projects into separate
databases, use a jobs config file:

```bash
bash scripts/weekly_refresh.sh \
  -t user@remote \
  -p /home/user/file-catalogue \
  -m python/3.9 \
  --jobs-config config/example_weekly_jobs.env
```

Each job in that file can define its own scan roots and destination DB, for
example `data/work_files.db` and `data/personal_files.db`.

Remote-first scheduled workflow

If you want to close your laptop, split the workflow in two:

1. Run preparation on the remote host using that host's scheduler
2. Sync and import later from your laptop

Remote prepare step:

```bash
bash scripts/remote_prepare_jobs.sh \
  --jobs-config config/example_weekly_jobs.env \
  --output-dir refresh_exports
```

Later, on your laptop:

```bash
bash scripts/sync_remote_refresh.sh \
  -t user@remote \
  --jobs-config config/example_weekly_jobs.env \
  --remote-output-dir refresh_exports
```

That way the remote machine does the long-running work, and your local machine
only needs to be on for the later sync/import step.

Notes
- This is a catalogue/indexing project, not a backup system.
- Datasette is optional and only reads the local SQLite database.
