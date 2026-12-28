# Database Backup, Export, Import and Restore

## 1. Scope

Backup/restore is a first-class v1 feature. The operator must be able to create/download a complete database backup, upload a prior AIBM backup, validate it, inspect a preview and explicitly restore it from the dashboard.

Also provide CSV export for usage/session reporting. CSV is not a restorable backup.

## 2. Backup archive format

Extension: `.aibm-backup` (ZIP container).

Required members:

```text
manifest.json
 database.sqlite
 checksums.sha256
```

The archive can omit leading whitespace shown above; `database.sqlite` must be at the archive root. No arbitrary extracted paths are allowed.

### `manifest.json`

```json
{
  "format": "aibm-backup",
  "format_version": 1,
  "app_version": "0.1.0",
  "schema_version": "0001_initial",
  "created_at": "2026-12-27T10:00:00Z",
  "database_file": "database.sqlite",
  "database_sha256": "<sha256>",
  "record_counts": {
    "sessions": 120,
    "usage_events": 1840,
    "billing_snapshots": 22
  },
  "data_period_start": "2026-12-01T10:00:00Z",
  "data_period_end": "2026-12-27T09:00:00Z",
  "includes_secrets": false
}
```

Values are examples. The manifest must be generated from the actual backup and must not contain credentials, PATs or API tokens.
The nullable observation period covers session start/last-seen, usage event and billing snapshot
times. It is not a billing-period total.

## 3. Creating a consistent backup

- Use Python `sqlite3.Connection.backup()` (SQLite online backup API) or an equivalent consistent snapshot method.
- Do not use a plain filesystem copy of the live `.db` file as the backup mechanism, especially with WAL enabled.
- Run `PRAGMA integrity_check` on the snapshot.
- Generate SHA-256 for the database file and archive members.
- Add manifest and checksum file, then create the archive.
- Write to a temporary file and atomically rename to final destination only after validation.
- Save a `backup_history` row with path, type, size, hash, schema version and result.

## 4. Manual backups

- Create and download backups manually from Settings; there is no backup schedule or automatic pruning.
- Keep the required automatic pre-restore safety backup.
- Preserve existing archives and history, including backups made by older scheduled versions.
- The backup directory is persistent and outside the database file path; Compose uses a named volume.

## 5. Upload and validation workflow

Upload must stage the archive without changing the active database.

Validation steps:
1. Enforce maximum upload size (configurable; default 250 MB).
2. Accept only `.aibm-backup` extension and verify ZIP structure.
3. Reject path traversal, absolute paths, duplicate member names, symlinks and unexpected members.
4. Enforce uncompressed size/member limits to mitigate ZIP bombs.
5. Parse and validate `manifest.json`.
6. Verify SHA-256 checksum(s).
7. Extract database to a temporary directory.
8. Run `PRAGMA integrity_check` and confirm it returns `ok`.
9. Inspect Alembic schema version and app compatibility.
10. Return a preview: backup time, app/schema version, data period, table row counts, checksum and validation state.

A backup made by a newer app/schema version that this installation cannot read must be rejected. Supported older schemas may be migrated forward in the staging area before restore. Never downgrade the active DB schema.

Current implementation accepts only the exact current application and schema versions; it does
not migrate older archives. Staging is process-local and is invalidated on restart. The operator
must validate an archive again after restarting.

## 6. Restore workflow

Restore is destructive and must require a second explicit confirmation.

1. Operator selects a previously validated staged backup.
2. UI displays the backup preview and warns that current data will be replaced.
3. Operator types `RESTORE DATABASE` and confirms.
4. App enters maintenance mode and rejects all non-read-only writes, including new agent allocations and scheduled billing writes.
5. Pause background writes and wait for in-flight DB transactions to finish.
6. Create a verified automatic `pre_restore` backup of the current database using the online backup API.
7. Checkpoint WAL and close/dispose all SQLAlchemy connections.
8. Copy staged DB to a temporary file in the same filesystem as active DB; validate integrity and schema again.
9. Atomically replace active DB file. Preserve the previous file as a safety artifact until restore verification succeeds.
10. Reinitialize database engine/session factory, run supported migrations, and perform a small read/write verification transaction.
11. Record restore result in audit log and backup history. Resume background writes and normal API writes only after verification succeeds.
12. On failure, restore the pre-restore database atomically and return to normal service if possible; otherwise remain in maintenance mode and report recovery instructions.

Run one application worker in v1 to make maintenance and restore coordination predictable. The restore coordinator must be protected by a process-wide lock. Do not run restore by directly deleting the active DB while a SQLAlchemy connection is open.

## 7. CSV export

Provide CSV exports for:
- Sessions for a selected date range.
- Model usage for a selected date range.
- Billing items for a selected billing period.

CSV exports must identify whether a numeric field is official GitHub billing data or locally estimated telemetry. Include UTF-8, a header row and ISO timestamps. CSV import is not supported in v1 because it cannot safely reconstruct the relational ledger.

## 8. Secrets and privacy

Never include `.env`, GitHub PAT, AIBM API tokens, cookies, session signing keys or Docker secrets in the archive. Secrets are configured separately after restore. The manifest must explicitly state `includes_secrets: false`.

The archive contains only the database snapshot and generated metadata, not configuration files.
Creation and upload fail when a configured GitHub/API token or a common GitHub token pattern
is found in the snapshot. This scan cannot recognize every unknown credential or arbitrary secret
that a user or an upstream response might have put into database fields. Do not enter secrets in
those fields, review raw upstream data practices, and protect backup files as sensitive data.

Prompt/response content must not exist in the database, so it cannot appear in backups.

## 9. Acceptance tests

- Backup while app is receiving telemetry produces an integrity-valid snapshot.
- Backup can be downloaded and re-uploaded.
- Corrupt checksum is rejected.
- ZIP path traversal and oversized archives are rejected.
- Newer unsupported schema is rejected without changing active DB.
- Valid backup restores all expected tables and configuration.
- Existing DB is automatically backed up before restore.
- Restore failure leaves or recovers the original DB.
- Restore is audited and maintenance mode is exited only after verification.
- No secrets are present in archive members or manifest.
