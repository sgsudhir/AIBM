# Data Model

SQLite is the v1 system of record. SQLAlchemy 2.x Core tables are defined in `src/aibm/models.py`
and changed by explicit Alembic migrations. Timestamps are stored as UTC ISO strings with
microseconds and a `Z` suffix; naive datetimes are rejected. Monetary values, credit quantities,
and exchange rates are stored as decimal text and converted using Python `Decimal`, never SQLite
numeric affinity or binary floating point.

## 1. Tables

### `usage_events`

One normalized event/span record. Keep only metadata, never prompt/response/tool-argument content.

| Field | Type / rule | Description |
|---|---|---|
| `id` | UUID/text PK | Internal ID |
| `source` | enum/text | `vscode_agent_host`, `vscode_extension`, `copilot_cli`, `unknown` |
| `service_name` | text nullable | OTel `service.name` |
| `trace_id` | text nullable | OTel trace ID |
| `span_id` | text nullable | OTel span ID |
| `parent_span_id` | text nullable | Parent span |
| `event_name` | text | `otel.span` or an indexed allowlisted span-event name |
| `event_time` | UTC datetime | Original event time |
| `received_at` | UTC datetime | Ingestion time |
| `model` | text nullable | Model identifier |
| `operation` | text nullable | GenAI operation type |
| `tool_name` | text nullable | Tool name only |
| `input_tokens` | integer nullable | Token count |
| `output_tokens` | integer nullable | Token count |
| `cached_tokens` | integer nullable | Cached token count where identifiable |
| `duration_ms` | integer nullable | Duration |
| `safe_attributes_json` | JSON text | Bounded safe attributes only |
| `payload_hash` | text | Deterministic dedupe hash |

Unique constraint: `(source, trace_id, span_id, event_name)` when IDs exist; otherwise use `payload_hash` with a suitable source/time scope. Avoid losing genuinely repeated events.
The fallback unique key is `(source, payload_hash)` when either ID is missing. Ingestion must
construct the hash from the event's distinguishing attributes, including its original time, so
genuinely distinct events do not collapse into one.

### `sessions`

| Field | Type / rule | Description |
|---|---|---|
| `id` | UUID/text PK | Internal session ID |
| `external_session_id` | text nullable | Client session ID, if emitted |
| `source` | text | VS Code / CLI / unknown |
| `project_key` | text nullable | Operator-defined project label; do not capture full workspace paths by default |
| `agent_name` | text nullable | Agent name if emitted or manually assigned |
| `model_summary` | text nullable | Primary/most-used model; derived |
| `started_at` | UTC datetime nullable | First observed time |
| `last_seen_at` | UTC datetime | Latest event |
| `ended_at` | UTC datetime nullable | End/shutdown event if observed |
| `input_tokens` | integer | Aggregated observed tokens |
| `output_tokens` | integer | Aggregated observed tokens |
| `cached_tokens` | integer | Aggregated observed tokens |
| `estimated_credits` | decimal string/numeric | Local estimate; not official billing |
| `estimated_credits_available` | boolean | False until a real estimate is available; stored zero is not a known estimate |
| `attribution_confidence` | enum | `direct`, `inferred`, `unattributed` |
| `status` | enum | `active`, `completed`, `abandoned`, `unknown` |

Session IDs may not be consistent across all runtime variants. Store `null` rather than manufacturing a direct mapping. Use a documented correlation heuristic only when justified and mark it `inferred`.
The `(source, external_session_id)` pair is unique for non-null IDs. Current observed token totals
sum only `chat` spans, not root spans or metric points; session status remains unknown.

### `otel_metric_points`

Stores idempotent gauge, sum and histogram observations with source, service, metric name/type,
unit, UTC interval, temporality, monotonicity, value JSON, safe attributes and a deterministic
payload hash. Metric values are telemetry, not monetary accounting or additional billing usage.

### `model_usage`

Aggregated usage per source/session/model/period. This is a reporting table, not a second ledger to add to `usage_events`.

Fields: `id`, `session_id` nullable FK, `source`, `model`, `period_start`, `period_end`, `input_tokens`, `output_tokens`, `cached_tokens`, `estimated_credits`, `aggregation_version`.

### `billing_snapshots`

Fields: `id`, `account_login`, `period_year`, `period_month`, `fetched_at`, `http_status`, `api_version`, `response_sha256`, `raw_response_json`, `status`, `error_code`, `error_message_safe`, nullable `exchange_rate_id` FK.

Each poll creates a new snapshot. Do not overwrite prior snapshots.

### `billing_items`

Normalized `usageItems` rows linked to a snapshot. `netAmount` for an AI-credit usage row is the reported usage value; do not interpret it as a card charge without explicit billing semantics from GitHub. Fields: `id`, `snapshot_id` FK, `product`, `sku`, `model`, `unit_type`, `price_per_unit`, `gross_quantity`, `gross_amount`, `discount_quantity`, `discount_amount`, `net_quantity`, `net_amount`, `token_input`, `token_output`, `token_image_input`, `token_image_output`, `token_cache_read`, `token_cache_write`, `extra_json`.

Preserve quantities and amounts as decimal-safe strings/Decimal values. A `usageItem` may omit fields; do not coerce missing fields to zero unless the API schema defines that default.

### `budgets`

Fields: `id`, `name`, `period_type` (v1: `calendar_month`), `limit_credits`, `warning_percent`, `restrict_percent`, `approval_percent`, `hard_stop_percent`, `enabled`, `created_at`, `updated_at`.

### `agent_allocations`

Fields: `id`, `agent_id`, `project_key` nullable, `requested_credits`, `reserved_credits`, nullable `consumed_estimate_credits`, `status` (`pending`, `approved`, `active`, `revoked`, `expired`, `completed`), `purpose`, `created_at`, renewable `expires_at`, fixed `hard_expires_at`, `updated_at`.

Allocations reserve part of the remaining controlled-agent budget. They do not create additional allowance. Heartbeats may renew the lease only up to the fixed hard deadline. Unknown consumption remains null, not zero. Use a transaction and a unique/locking strategy to avoid double allocation.

### `exchange_rates`

Fields: `id`, `base_currency` (`USD`), `quote_currency` (`INR`), `rate` decimal, `source` (`manual` or provider identifier), `source_observation_date`, `observed_at`, `created_at`, `is_active`. The optional Open Exchange Rates feed is polled hourly; without its configured secret key, use Frankfurter v2 `GET /v2/rate/USD/INR` at most daily. Preserve provider observation time and keep the last valid snapshot on error.

Historical values must reference the rate ID used for conversion.
Only one USD/INR snapshot may be active at a time. Manual rate updates preserve prior snapshots and
write an audit entry in the same transaction. The conversion service returns the snapshot ID; callers
persisting historical financial values must retain that ID.

### `settings`

Key/value configuration for non-secrets: plan price, base/flex/total credits, billing cycle type, account login, currency, timezone, poll interval, policy defaults, UI preferences. Legacy backup schedule settings are ignored. Use typed validation at the service layer.
The Phase 1 plan uses a validated `plan` JSON value; defaults are returned when that key is absent.
Plan updates and their audit records are committed atomically. Other settings are added as their
features are implemented; `fx_mode` and safe refresh status are persisted here. Provider credentials
do not belong in this table.

### `audit_logs`

Fields: `id`, `created_at`, `actor_type`, `actor_id`, `action`, `resource_type`, `resource_id`, `result`, `reason_code`, `metadata_json`.

Never log tokens, secrets, prompts or full imported backup contents.

### `backup_history`

Fields: `id`, `created_at`, `filename`, `backup_type` (`scheduled`, `manual`, `pre_restore`), `size_bytes`, `sha256`, `status`, `schema_version`, `triggered_by`, `error_message_safe`.
`scheduled` is retained only for existing historical archives; new backups are manual or pre-restore.

## 2. Accounting storage

- Use Python `Decimal` for arithmetic.
- Persist credit quantities as decimal text and use `Decimal` for arithmetic; do not silently round
  provider quantities.
- Persist USD/INR money in minor units or decimal-safe representation. Never perform money arithmetic with `float`.
- Persist exchange rates with adequate decimal precision and a rate reference on converted summaries.
- Keep official values (`netQuantity`, `netAmount`) separate from estimated session values.

## 3. Deletion and retention

- Raw events: configurable retention; default 13 months.
- Billing snapshots: default 24 months, aligned with the API's documented 24-month retrieval window.
- Audit logs: default 24 months.
- Backups: separate configurable rotation in `BACKUP_RESTORE.md`.
- Do not delete recent data automatically without showing the retention policy in Settings.

## 4. Migrations

Every schema change requires an Alembic migration. Restore must check the archive's schema version; older supported backups may be migrated forward, but a backup created by a newer unsupported app version must be rejected.
