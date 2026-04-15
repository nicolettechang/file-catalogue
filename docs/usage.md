# Usage examples

This file contains example commands for the scanner and the importer.

Whole workflow

This is the normal end-to-end workflow for the project:

1. Configure roots in `config/example_paths.env`
2. Run a remote scan and fetch the snapshot CSV
3. Import the snapshot into `data/file_catalogue.db`
4. Browse the latest state in Datasette or the tree browser
5. Run remote integrity checks against the same remote files
6. Import integrity results into the same SQLite DB
7. Use history tables and the directory history view to compare scans over time

Example end-to-end commands

```
# Run remote scan
bash scripts/remote_scan_and_fetch.sh \
  -t user@remote \
  -p /home/user/file-catalogue \
  -m python/3.9

# Import fetched snapshot
python3 scripts/import_snapshot.py \
  --input data/scan_<timestamp>.csv \
  --db data/file_catalogue.db

# Browse current state
bash scripts/run_tree_browser.sh
# or
bash scripts/run_datasette.sh

# Run remote integrity checks
bash scripts/remote_check_integrity_and_fetch.sh \
  -t user@remote \
  -p /home/user/file-catalogue \
  --remote-input /tmp/scan_<timestamp>.csv

# Import integrity results
python3 scripts/import_integrity_issues.py \
  --input data/integrity_<timestamp>.csv \
  --db data/file_catalogue.db
```

The sections below break each step out in more detail.

Scheduled weekly refresh

If you want the project to refresh automatically and leave the DB ready for the
tree browser, use the bundled wrapper:

```
bash scripts/weekly_refresh.sh \
  -t user@remote \
  -p /home/user/file-catalogue \
  -m python/3.9
```

This wrapper uses detached remote scan mode, waits for the snapshot to appear,
imports it into `data/file_catalogue.db`, runs remote integrity checks, and
imports those results too.

Example `cron` entry for every Friday at 18:00:

```cron
0 18 * * 5 cd /path/to/file-catalogue && bash scripts/weekly_refresh.sh -t user@remote -p /home/user/file-catalogue -m python/3.9 >> logs/weekly_refresh.log 2>&1
```

Multiple projects in one weekly run

If you want one scheduled run to refresh multiple projects into separate
databases, pass a jobs config file:

```
bash scripts/weekly_refresh.sh \
  -t user@remote \
  -p /home/user/file-catalogue \
  -m python/3.9 \
  --jobs-config config/example_weekly_jobs.env
```

Example jobs config:

```
JOBS="work personal"

ROOTS_work="/home/nchang/work_project"
DB_work="data/work_files.db"

ROOTS_personal="/home/nchang/personal_project"
DB_personal="data/personal_files.db"
```

That lets the same weekly script refresh each project separately while keeping
their snapshots, history, and integrity results in different databases.

Remote-first split workflow

If you want to close your laptop, split the process into:

1. remote prepare
2. later local sync/import

Run this on the remote host, for example from its own `cron` job:

```
bash scripts/remote_prepare_jobs.sh \
  --jobs-config config/example_weekly_jobs.env \
  --output-dir refresh_exports
```

This creates:
- one scan CSV per job
- one integrity CSV per job
- a manifest file such as `refresh_exports/latest_manifest.csv`

Later, when your laptop is on, sync and import everything locally:

```
bash scripts/sync_remote_refresh.sh \
  -t user@remote \
  --jobs-config config/example_weekly_jobs.env \
  --remote-output-dir refresh_exports
```

This keeps project databases separate while avoiding the need to leave your
laptop on overnight.

Scanner (writes CSV snapshot)

Using config/example_paths.env (requires `INDEX_PATHS` set):

```
python3 scripts/scan_remote_files.py
```

Specify roots and excludes on the CLI, follow symlinks, and write to a custom file:

```
python3 scripts/scan_remote_files.py \
  --roots /mnt/archive,/mnt/shared \
  --excludes /mnt/archive/tmp \
  --follow-symlinks \
  --output data/my_scan.csv
```

Importer (reads CSV snapshot and writes to SQLite)

Default usage (write to `data/file_catalogue.db`):

```
python3 scripts/import_snapshot.py --input data/my_scan.csv
```

Specify a different DB path:

```
python3 scripts/import_snapshot.py --input data/my_scan.csv --db data/custom_catalogue.db
```

Browse the catalogue with Datasette

After importing into SQLite, launch the local browser UI:

```
bash scripts/run_datasette.sh
```

Default database:

```
data/file_catalogue.db
```

Use a different SQLite file if needed:

```
bash scripts/run_datasette.sh --db data/custom_catalogue.db --port 8002
```

Clickable directory tree browser

If you want to browse the snapshot like a filesystem tree, start the small
read-only tree browser:

```
bash scripts/run_tree_browser.sh
```

Then open:

```
http://127.0.0.1:8003/
```

This shows the indexed directory tree from SQLite and lets you click into
directories and inspect file metadata. It does not expose file contents.
It also includes a search bar so you can jump to a path or filename quickly.

Notes

- The scanner and importer are separate steps by design. The scanner never writes to the DB.
- The importer creates and updates the catalogue tables in SQLite.
- Datasette is read-only by default in this project wrapper.

Remote wrapper

You can run the scanner on a remote host and fetch the CSV automatically using the provided wrapper script:

```
bash scripts/remote_scan_and_fetch.sh -t user@remote -p /home/user/file-catalogue -R /mnt/archive --follow
```

This will run the scanner on the remote repo path and copy the produced CSV into the local `data/` directory.

If the remote cluster requires loading an environment module (common on HPC systems), pass `-m` with the module name, for example:

```
# load python/3.9 then run scanner remotely
bash scripts/remote_scan_and_fetch.sh -t user@remote -p /home/user/file-catalogue -R /mnt/archive -m python/3.9 --follow
```

Or provide a full pre-command with `-c` (this takes precedence over `-m`):

```
# source site-specific setup then run
bash scripts/remote_scan_and_fetch.sh -t user@remote -p /home/user/file-catalogue -c "source /opt/envs/site_setup.sh" --follow
```

For very large directories, start the scan in detached mode so it keeps running
even if your SSH session disconnects:

```
bash scripts/remote_scan_and_fetch.sh \
  -t user@remote \
  -p /home/user/file-catalogue \
  -R /mnt/archive \
  -m python/3.9 \
  --detach
```

This prints the remote CSV output path and remote log path, then returns
immediately. You can watch the remote log manually:

```
ssh user@remote "tail -f /tmp/scan_20260415T101500Z.log"
```

And fetch the CSV when the detached run is finished:

```
scp user@remote:/tmp/scan_20260415T101500Z.csv data/
```

Integrity checks

Use `scripts/check_integrity.py` to run basic Phase 2 integrity checks on files accessible from the host.

Examples:

```
# Run checks for paths listed in the DB and write issues back to the same DB
python3 scripts/check_integrity.py --db data/file_catalogue.db

# Run checks based on a CSV snapshot and write issues to CSV
python3 scripts/check_integrity.py --input data/scan_20260413T153939Z.csv --output-csv data/integrity_issues.csv
```

The checker detects unreadable files, zero-byte files, missing/corrupt HDF5 and netCDF classic headers.
For full format validation (open and parse HDF5/netCDF) install `h5py`/`netCDF4` and I can extend the checker to use them.

Remote integrity wrapper

If the indexed paths only exist on the remote host, run Phase 2 there and fetch the CSV result back:

```
bash scripts/remote_check_integrity_and_fetch.sh \
  -t user@remote \
  -p /home/user/file-catalogue \
  --remote-input /tmp/scan_20260414T120448Z.csv
```

Or run against a remote SQLite catalogue:

```
bash scripts/remote_check_integrity_and_fetch.sh \
  -t user@remote \
  -p /home/user/file-catalogue \
  --remote-db /path/to/file_catalogue.db
```

Import fetched integrity results into the local SQLite catalogue:

```
python3 scripts/import_integrity_issues.py \
  --input data/integrity_20260414T124920Z.csv \
  --db data/file_catalogue.db
```

Integrity history

Integrity runs are now stored in two tables:

- `integrity_runs`: one row per check run with time, source, and summary counts
- `integrity_issues`: issue rows linked back to a run

This lets you inspect file status over time in Datasette or SQLite, for example:

```sql
SELECT datetime(i.check_time, 'unixepoch') AS checked_at, i.path, i.issue_type
FROM integrity_issues i
WHERE i.path = '/path/to/file'
ORDER BY i.check_time DESC;
```
