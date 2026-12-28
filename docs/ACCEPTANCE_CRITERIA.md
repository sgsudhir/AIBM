# Acceptance Criteria

## A. Setup and deployment

- [x] `docker compose up -d --build` starts the app and collector.
- [x] Dashboard/API port is loopback-bound by default.
- [x] OTel host port is loopback-bound by default.
- [x] Data persists after container restart.
- [x] Alembic migration status is inspectable; no silent destructive DB initialization.

## B. GitHub billing

- [x] App can test a personal PAT with required `Plan: read` access.
- [x] App can retrieve the documented user AI-credit report for the configured month.
- [x] It stores gross/net quantities, amounts, model and token fields when returned.
- [x] Allowance consumption uses gross AI credits; included discounts and net billable amounts remain separately visible.
- [x] 401/403/404/429/5xx are distinguishable in UI and logs.
- [x] Failed refresh does not erase the last successful data.
- [x] Account usage is not synthesized from OTel if GitHub data is unavailable.

## C. OpenTelemetry

- [x] VS Code extension-hosted Local harness telemetry can reach AIBM through the collector
  (loopback HTTP tested; HTTPS did not work in the tested setup).
- [x] VS Code Copilot target telemetry can reach AIBM through the collector (HTTPS tested).
- [x] Copilot CLI telemetry can reach AIBM through the collector (HTTPS tested).
- [x] Ingested spans retain source, IDs, timestamp, model/tokens/tool/duration where emitted.
- [x] Duplicate OTLP delivery does not duplicate rollups.
- [x] Prompt/response content and tool arguments are not persisted.
- [x] Unrecognized attributes do not crash ingestion.

## D. Accounting and budget

- [x] Default Pro+ configuration is 3,900 base + 3,100 flex = 7,000 total.
- [x] One AI Credit usage value is represented as USD 0.01.
- [x] The USD 39 subscription fee is not displayed as USD 70.
- [x] Base-before-flex and UTC monthly reset rules are tested.
- [x] USD/INR conversion uses a dated rate snapshot.
- [x] Automatic FX refresh reports source/time, retains last good data on errors, and supports manual/disabled mode.
- [x] Reported credits, OTel estimates and actual additional billed amount are separate fields.
- [x] Reservations are transactional and cannot exceed available controllable budget.
- [x] Stale/unknown budget state fails closed for controlled-agent authorization.

## E. Agent control

- [x] API returns deterministic authorization/denial responses.
- [x] Idempotent retries do not create duplicate allocations.
- [x] Allocation expiry and revocation work.
- [x] Heartbeats cannot extend an allocation beyond its original hard deadline.
- [x] Unknown controlled-run consumption is stored as unknown, not zero.
- [x] Native VS Code Copilot limitations are clearly disclosed in UI/docs.
- [x] A controlled launcher can check authorization and stop only its own supervised process.
- [x] Credit-based launcher stopping is explicitly unsupported unless documented per-run credit units become available.

## F. Dashboard and UI

- [x] Five views exist: Overview, Usage, Sessions, Budget, Settings.
- [x] Design follows `UI_SPEC.md`; no gradients/glows/glassmorphism.
- [x] Key values use INR primary and USD secondary.
- [x] Billing and telemetry freshness are visible.
- [x] Empty, loading, partial, stale, disconnected and error states exist.
- [x] UI is keyboard accessible and responsive.

## G. Backup/restore

- [x] Manual backups create valid `.aibm-backup` archives; scheduled backups do not run.
- [x] Backup snapshot uses SQLite online backup API.
- [x] Manifest, schema version and checksums are generated.
- [x] Backup creation and upload reject configured credentials and recognized GitHub token
  patterns. Arbitrary unknown secrets in stored upstream/user data are not detectable, so this
  does not constitute a universal secret-free guarantee.
- [x] Upload validation rejects corruption, traversal, symlinks and oversize archives.
- [x] Restore preview displays versions and row counts.
- [x] Restore requires typed confirmation and admin permission.
- [x] Pre-restore backup is created and verified.
- [x] Valid restore recovers data and configuration.
- [x] Failed restore leaves the original DB available or rolls back to it.
- [x] CSV exports label estimates vs official billing values.

## H. Security and maintenance

- [x] No PAT/API token appears in logs, frontend, database or backup.
- [x] DB and backups have restrictive filesystem permissions.
- [x] API scopes are enforced.
- [x] Audit log captures sensitive mutations.
- [x] Automated test suite passes locally.
