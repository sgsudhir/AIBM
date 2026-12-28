# Implementation Plan

Implement in order. Keep each milestone reviewable and testable. Do not start a later milestone until its acceptance criteria pass.

## Phase 0 — Repository foundation

- [x] Create Python package and clean module structure.
- [x] Add `pyproject.toml`, pinned dependencies, formatter/linter/type-check config.
- [x] Add FastAPI app with `/health` and `/ready`.
- [x] Configure SQLAlchemy, SQLite WAL, Alembic and initial migration.
- [x] Add Dockerfile, Compose file, `.dockerignore`, `.gitignore` and health checks.
- [x] Add structured logging with secret/content redaction.

**Exit:** clean build, container starts, DB persists after restart, migrations run explicitly.

## Phase 1 — Database, config and accounting core

- [x] Implement the tables in `DATA_MODEL.md`.
- [x] Add typed application settings and defaults.
- [x] Implement decimal-safe credit and money arithmetic.
- [x] Add calendar-month UTC period service and reset boundary tests.
- [x] Add exchange-rate snapshots with hourly provider polling, no-key daily fallback, manual override and historical preservation.
- [x] Add unit tests for plan allowance/value/INR conversion.

**Exit:** no floating-point accounting; values and reset boundaries are tested.

## Phase 2 — OTel ingestion

- [x] Add OTel Collector configuration and private forwarding pipeline.
- [x] Add AIBM OTLP HTTP traces/metrics endpoints supporting configured OTLP encoding.
- [x] Parse OTel span/metric structures using version-tolerant extraction.
- [x] Normalize model, token, duration, tool and session attributes.
- [x] Add content-field denylist/redaction and payload bounds.
- [x] Add idempotent ingestion and fixtures captured with content capture disabled (sanitized
  trace and metric fixtures from VS Code Local and Copilot CLI, plus synthetic edge cases).
- [x] Configure VS Code settings and Copilot CLI environment in setup docs (VS Code agent and CLI
  tested separately over HTTPS; VS Code Local harness tested over loopback HTTP).

**Exit:** real VS Code and CLI sessions are stored; no prompt or tool argument content is stored; duplicate delivery is idempotent.

## Phase 3 — GitHub personal billing integration

- [x] Add GitHub client with PAT secret loading and API version header.
- [x] Call `GET /users/{username}/settings/billing/ai_credit/usage`.
- [x] Add connection test and clear handling for 401/403/404/429/5xx.
- [x] Normalize `usageItems` including gross/net quantities and model token fields.
- [x] Save immutable snapshots and response hashes.
- [x] Add scheduled polling and manual refresh.
- [x] Reconcile without double counting OTel values.

**Exit:** a real account report is stored, last-successful data survives API outage, freshness is visible.

## Phase 4 — Budget engine and agent APIs

- [x] Implement editable thresholds and current-period status.
- [x] Implement atomic agent allocation/reservation lifecycle.
- [x] Implement `POST /agents/authorize`, heartbeat and completion routes.
- [x] Add idempotency and audit records.
- [x] Add stale-data/fail-closed behavior.
- [x] Build a minimal controlled Copilot CLI launcher from the supported non-interactive invocation,
  with visible verification of the installed CLI, server-enforced hard duration deadline, and
  process-group termination on authorization loss. Enforce duration only; usage-based termination
  is out of scope. Do not promise native VS Code enforcement.

**Exit:** concurrent allocation tests prove no over-reservation; denied requests have stable reason codes.

## Phase 5 — Dashboard

- [x] Implement shared layout, navigation and design tokens from `UI_SPEC.md`.
- [x] Build Overview, Usage, Sessions, Budget, Settings and accessible pre-unlock Help pages.
- [x] Add loading/empty/stale/error states.
- [x] Add local chart rendering; no runtime CDN dependency.
- [x] Add accessible forms and tables.
- [x] Add responsive desktop and mobile layouts.

**Exit:** dashboard is calm, legible, responsive and uses actual API data.

## Phase 6 — Backup, restore and exports

- [x] Implement online SQLite backup API.
- [x] Create `.aibm-backup` archive and manifest/checksum.
- [x] Preserve backup history and historical scheduled archives; new backups are manual only.
- [x] Add upload staging and secure archive validation.
- [x] Add preview and two-step restore confirmation.
- [x] Implement maintenance-mode restore, pre-restore backup and rollback.
- [x] Add CSV usage/session export.

**Exit:** verified restore tests pass, including corrupted archive and rollback cases.
Backups detect configured tokens and common GitHub token patterns but cannot guarantee detection
of arbitrary secrets embedded in stored upstream or user data; see `BACKUP_RESTORE.md`.

## Phase 7 — Hardening and handover

- [x] Complete unit, integration and API tests for implemented features.
- [x] Test Docker restart, data persistence and backup recovery.
- [x] Test stale GitHub API and OTel outage behaviors.
- [x] Pin Docker image and Python dependency versions.
- [x] Write operator setup, token setup and recovery runbooks.
- [x] Review logs and database for content/secrets leakage.
- [x] Update README and examples to match the implemented behavior.

**Exit:** all acceptance criteria pass; known limitations are documented.
Live account-specific GitHub billing has been verified with a configured personal PAT. Live
Copilot Agent Host activity was also observed after the VS Code telemetry setup: chat, agent/tool
spans and Copilot metrics arrived over the HTTPS collector. Those events currently persist with
source `unknown`; the shared `github-copilot` service name does not reliably distinguish VS Code
Agent Host from Copilot CLI, so client attribution remains limited. The deployed Compose build,
migration, loopback ports, health, readiness, OTel ingest, INR presentation, controlled launcher
fail-closed behavior, and authenticated mutation rate limiting are implemented and tested. Secret
scanning cannot prove the absence of arbitrary unknown secrets.
