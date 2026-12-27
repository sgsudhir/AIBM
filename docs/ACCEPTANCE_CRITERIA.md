# Acceptance Criteria

## A. Setup and deployment

- [ ] `docker compose up -d --build` starts the app and collector.
- [ ] Dashboard/API port is loopback-bound by default.
- [ ] OTel host port is loopback-bound by default.
- [ ] Data persists after container restart.
- [ ] Alembic migration status is inspectable; no silent destructive DB initialization.

## B. GitHub billing

- [ ] App can test a personal PAT with required `Plan: read` access.
- [ ] App can retrieve the documented user AI-credit report for the configured month.
- [ ] It stores gross/net quantities, amounts, model and token fields when returned.
- [ ] 401/403/404/429/5xx are distinguishable in UI and logs.
- [ ] Failed refresh does not erase the last successful data.
- [ ] Account usage is not synthesized from OTel if GitHub data is unavailable.

## C. OpenTelemetry

- [ ] VS Code extension-hosted telemetry can reach AIBM through the collector.
- [ ] VS Code Agent Host telemetry can reach AIBM through the collector.
- [ ] Copilot CLI telemetry can reach AIBM through the collector.
- [ ] Ingested spans retain source, IDs, timestamp, model/tokens/tool/duration where emitted.
- [ ] Duplicate OTLP delivery does not duplicate rollups.
- [ ] Prompt/response content and tool arguments are not persisted.
- [ ] Unrecognized attributes do not crash ingestion.

## D. Accounting and budget

- [ ] Default Pro+ configuration is 3,900 base + 3,100 flex = 7,000 total.
- [ ] One AI Credit usage value is represented as USD 0.01.
- [ ] The USD 39 subscription fee is not displayed as USD 70.
- [ ] Base-before-flex and UTC monthly reset rules are tested.
- [ ] USD/INR conversion uses a dated rate snapshot.
- [ ] Reported credits, OTel estimates and actual additional billed amount are separate fields.
- [ ] Reservations are transactional and cannot exceed available controllable budget.
- [ ] Stale/unknown budget state fails closed for controlled-agent authorization.

## E. Agent control

- [ ] API returns deterministic authorization/denial responses.
- [ ] Idempotent retries do not create duplicate allocations.
- [ ] Allocation expiry and revocation work.
- [ ] Native VS Code Copilot limitations are clearly disclosed in UI/docs.
- [ ] A controlled launcher can check authorization and stop only its own supervised process.

## F. Dashboard and UI

- [ ] Five views exist: Overview, Usage, Sessions, Budget, Settings.
- [ ] Design follows `UI_SPEC.md`; no gradients/glows/glassmorphism.
- [ ] Key values use INR primary and USD secondary.
- [ ] Billing and telemetry freshness are visible.
- [ ] Empty, loading, partial, stale, disconnected and error states exist.
- [ ] UI is keyboard accessible and responsive.

## G. Backup/restore

- [ ] Manual and scheduled backups create valid `.aibm-backup` archives.
- [ ] Backup snapshot uses SQLite online backup API.
- [ ] Manifest, schema version and checksums are generated.
- [ ] Backup archive excludes credentials and secrets.
- [ ] Upload validation rejects corruption, traversal, symlinks and oversize archives.
- [ ] Restore preview displays versions and row counts.
- [ ] Restore requires typed confirmation and admin permission.
- [ ] Pre-restore backup is created and verified.
- [ ] Valid restore recovers data and configuration.
- [ ] Failed restore leaves the original DB available or rolls back to it.
- [ ] CSV exports label estimates vs official billing values.

## H. Security and maintenance

- [ ] No PAT/API token appears in logs, frontend, database or backup.
- [ ] DB and backups have restrictive filesystem permissions.
- [ ] API scopes are enforced.
- [ ] Audit log captures sensitive mutations.
- [ ] Automated test suite passes in CI/local environment.
