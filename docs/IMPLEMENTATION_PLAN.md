# Implementation Plan

Implement in order. Keep each milestone reviewable and testable. Do not start a later milestone until its acceptance criteria pass.

## Phase 0 — Repository foundation

- [ ] Create Python package and clean module structure.
- [ ] Add `pyproject.toml`, pinned dependencies, formatter/linter/type-check config.
- [ ] Add FastAPI app with `/health` and `/ready`.
- [ ] Configure SQLAlchemy, SQLite WAL, Alembic and initial migration.
- [ ] Add Dockerfile, Compose file, `.dockerignore`, `.gitignore` and health checks.
- [ ] Add structured logging with secret/content redaction.

**Exit:** clean build, container starts, DB persists after restart, migrations run explicitly.

## Phase 1 — Database, config and accounting core

- [ ] Implement the tables in `DATA_MODEL.md`.
- [ ] Add typed application settings and defaults.
- [ ] Implement decimal-safe credit and money arithmetic.
- [ ] Add calendar-month UTC period service and reset boundary tests.
- [ ] Add exchange-rate snapshot service (manual override first; provider later).
- [ ] Add unit tests for plan allowance/value/INR conversion.

**Exit:** no floating-point accounting; values and reset boundaries are tested.

## Phase 2 — OTel ingestion

- [ ] Add OTel Collector configuration and private forwarding pipeline.
- [ ] Add AIBM OTLP HTTP traces/metrics endpoints supporting configured OTLP encoding.
- [ ] Parse OTel span/metric structures using version-tolerant extraction.
- [ ] Normalize model, token, duration, tool and session attributes.
- [ ] Add content-field denylist/redaction and payload bounds.
- [ ] Add idempotent ingestion and fixtures captured with content capture disabled.
- [ ] Configure VS Code settings and Copilot CLI environment in setup docs.

**Exit:** real VS Code and CLI sessions are stored; no prompt or tool argument content is stored; duplicate delivery is idempotent.

## Phase 3 — GitHub personal billing integration

- [ ] Add GitHub client with PAT secret loading and API version header.
- [ ] Call `GET /users/{username}/settings/billing/ai_credit/usage`.
- [ ] Add connection test and clear handling for 401/403/404/429/5xx.
- [ ] Normalize `usageItems` including gross/net quantities and model token fields.
- [ ] Save immutable snapshots and response hashes.
- [ ] Add scheduled polling and manual refresh.
- [ ] Reconcile without double counting OTel values.

**Exit:** a real account report is stored, last-successful data survives API outage, freshness is visible.

## Phase 4 — Budget engine and agent APIs

- [ ] Implement editable thresholds and current-period status.
- [ ] Implement atomic agent allocation/reservation lifecycle.
- [ ] Implement `POST /agents/authorize`, heartbeat and completion routes.
- [ ] Add scopes, idempotency and audit records.
- [ ] Add stale-data/fail-closed behavior.
- [ ] Build a minimal controlled Copilot CLI launcher only after verifying the CLI's supported invocation and telemetry behavior. Do not promise native VS Code enforcement.

**Exit:** concurrent allocation tests prove no over-reservation; denied requests have stable reason codes.

## Phase 5 — Dashboard

- [ ] Implement shared layout, navigation and design tokens from `UI_SPEC.md`.
- [ ] Build Overview, Usage, Sessions, Budget and Settings pages.
- [ ] Add loading/empty/stale/error states.
- [ ] Add local chart library bundle if needed; no runtime CDN dependency.
- [ ] Add accessible forms and tables.
- [ ] Validate appearance at desktop and mobile widths.

**Exit:** dashboard is calm, legible, responsive and uses actual API data.

## Phase 6 — Backup, restore and exports

- [ ] Implement online SQLite backup API.
- [ ] Create `.aibm-backup` archive and manifest/checksum.
- [ ] Add scheduled retention and backup history.
- [ ] Add upload staging and secure archive validation.
- [ ] Add preview and two-step restore confirmation.
- [ ] Implement maintenance-mode restore, pre-restore backup and rollback.
- [ ] Add CSV usage/session export.

**Exit:** verified restore tests pass, including corrupted archive and rollback cases.

## Phase 7 — Hardening and handover

- [ ] Complete unit, integration and API tests.
- [ ] Test Docker restart, data persistence and backup recovery.
- [ ] Test stale GitHub API and OTel outage behaviors.
- [ ] Pin Docker image and Python dependency versions.
- [ ] Write operator setup, token setup and recovery runbooks.
- [ ] Review logs and database for content/secrets leakage.
- [ ] Update README and examples to match the implemented behavior.

**Exit:** all acceptance criteria pass; known limitations are documented.
