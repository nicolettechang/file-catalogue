-- Example SQL schema and sample queries for indexing metadata

-- table to store file metadata (lightweight)
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL,
    filename TEXT NOT NULL,
    size INTEGER,
    mtime INTEGER,
    checksum TEXT,
    source TEXT,
    indexed_at INTEGER
);

-- sample index query: find recent large files
-- SELECT * FROM files WHERE size > 100000000 ORDER BY size DESC LIMIT 100;

-- sample search by filename
-- SELECT * FROM files WHERE filename LIKE '%backup%';

-- integrity history: recent runs
-- SELECT id, datetime(check_time, 'unixepoch') AS checked_at, source_type, source_ref, file_count, issue_count
-- FROM integrity_runs
-- ORDER BY check_time DESC
-- LIMIT 20;

-- integrity history for a single path over time
-- SELECT datetime(i.check_time, 'unixepoch') AS checked_at, i.path, i.issue_type, i.details
-- FROM integrity_issues i
-- WHERE i.path = '/path/to/file'
-- ORDER BY i.check_time DESC;

-- issues seen in the last 7 days
-- SELECT datetime(i.check_time, 'unixepoch') AS checked_at, i.path, i.issue_type
-- FROM integrity_issues i
-- WHERE i.check_time >= strftime('%s', 'now', '-7 days')
-- ORDER BY i.check_time DESC, i.path;
