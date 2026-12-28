# REST API Specification

Base path: `/api/v1` (the OTel ingestion routes are standard OTLP paths at `/v1/traces` and `/v1/metrics`). JSON responses use `application/json` and UTC ISO-8601 timestamps.

## 1. API conventions

- Authentication: `Authorization: Bearer <token>` for API clients. The dashboard uses the
  administrator token in page memory only; do not put the GitHub PAT in browser storage.
- `AIBM_API_READ_TOKEN` grants `read`; `AIBM_API_AGENT_TOKEN` grants `read` and
  `budget:request`; `AIBM_BACKUP_ADMIN_TOKEN` grants all scopes including `budget:admin`
  and `admin`. Tokens are optional but distinct, random and at least 32 characters when set.
  Health and OTLP endpoints remain unauthenticated.
- Use `401` for missing/invalid credentials, `403` for insufficient scope, `404` for missing resources, `409` for conflicts, `422` for validation errors, `429` for rate limits, `503` for unavailable/stale dependency state when authorization cannot safely proceed.
- Error body: `{"error":{"code":"...","message":"...","details":{}}}`.
- Paginate list endpoints with `limit` and `cursor` (or offset for v1 if simpler). Enforce a maximum page size.
- Mutating requests should accept an `Idempotency-Key` header where retrying could create duplicate allocations or operations.

## 2. Dashboard and read APIs

| Method | Path | Scope | Purpose |
|---|---|---|---|
| GET | `/health` | none/local | Process health |
| GET | `/ready` | none/local | DB and required subsystems ready |
| GET | `/dashboard/summary` | `read` | Current month cards, source freshness, warnings |
| GET | `/usage/daily` | `read` | Daily account credit usage and observed telemetry |
| GET | `/usage/models` | `read` | Model breakdown |
| GET | `/usage/sessions` | `read` | Session list/detail filter |
| GET | `/usage/sessions/{id}` | `read` | One session and child spans |
| GET | `/usage/agents` | `read` | Controlled-agent allocation rollups grouped by agent and status |
| GET | `/billing/current` | `read` | Current period snapshot and normalized items |
| GET | `/billing/history` | `read` | Prior periods/snapshots |
| POST | `/billing/refresh` | `admin` | Request a manual GitHub poll |
| POST | `/billing/test` | `admin` | Test the configured GitHub PAT and endpoint |
| GET | `/settings` | `admin` | Non-secret settings only |
| PUT | `/settings` | `admin` | Validate and update settings |
| GET | `/exchange-rate` | `admin` | Active USD/INR rate, mode, provider and refresh status |
| PUT | `/exchange-rate/manual` | `admin` | Save a dated manual rate and pause automatic updates |
| POST | `/exchange-rate/automatic` | `admin` | Resume automatic updates and attempt a refresh |
| POST | `/exchange-rate/disable` | `admin` | Disable automatic updates |
| POST | `/exchange-rate/refresh` | `admin` | Attempt a refresh when automatic mode is active |
| GET | `/budget/status` | `read` | Allowance, usage, reservations and policy state |
| GET | `/budget/policies` | `read` | Current thresholds |
| PUT | `/budget/policies` | `admin` | Update thresholds |

Never return the GitHub PAT, Docker secret contents, API token hashes or internal filesystem paths in API output.

## 3. Agent control APIs

### `POST /agents/authorize`

Scope: `budget:request`.

Request:

```json
{
  "agent_id": "firmware-agent",
  "project_key": "smart-home-gateway",
  "requested_credits": "250",
  "purpose": "Implement MQTT reconnect handling",
  "max_duration_minutes": 45
}
```

Success:

```json
{
  "authorized": true,
  "allocation_id": "alloc_...",
  "reserved_credits": "250",
  "remaining_unreserved_credits": "1750",
  "expires_at": "2026-12-27T12:30:00Z",
  "hard_expires_at": "2026-12-27T13:00:00Z",
  "policy_state": "normal"
}
```

Denial:

```json
{
  "authorized": false,
  "reason_code": "INSUFFICIENT_BUDGET",
  "message": "The requested allocation exceeds the remaining controllable budget."
}
```

Authorization must be transactional and must fail closed if budget data is stale beyond the configured safety window or database/policy evaluation fails. Heartbeats may renew the lease only up to `hard_expires_at`; the controlled launcher independently enforces that fixed deadline.

### Other agent endpoints

| Method | Path | Scope | Purpose |
|---|---|---|---|
| POST | `/agents/{id}/heartbeat` | `budget:request` | Refresh allocation activity |
| GET | `/agents/{id}/allocation` | `budget:request` | Read current allocation |
| POST | `/agents/{id}/allocation/complete` | `budget:request` | Close allocation and submit final session metrics |
| POST | `/agents/{id}/allocation/revoke` | `budget:admin` | Revoke allocation |
| GET | `/agents/{id}/status` | `read` | Allocation status and heartbeat data; requires `allocation_id` query parameter |

Do not expose a generic remote process-kill API in v1. The controlled local launcher owns process termination and polls AIBM for allocation state. AIBM records stop/revoke requests; the runner enforces them.

### `POST /agents/{id}/allocation/complete`

Accept reported metrics as telemetry supplement only:

```json
{
  "allocation_id": "alloc_...",
  "reported_input_tokens": 14000,
  "reported_output_tokens": 5200,
  "reported_credits": "18.42",
  "ended_at": "2026-12-27T12:14:00Z"
}
```

`reported_credits` is optional. When unavailable, persist `consumed_estimate_credits` as null rather than zero. Reported usage is not authoritative GitHub billing data. The controlled CLI launcher's documented OTel signals do not provide a verified per-run credit total; it correlates spans using `aibm.allocation.id` but does not claim credit-based auto-stop.

## 4. Exchange-rate APIs

The hourly provider is Open Exchange Rates when `AIBM_FX_API_KEY` is configured; without it,
AIBM checks Frankfurter's no-key daily reference feed. The key is environment-only and is never
returned by the API. `GET /exchange-rate` reports mode (`auto`, `manual`, or `disabled`), active
snapshot/source, observation time/age, freshness status, last attempt/success and a safe error code. Provider errors
leave the last good snapshot active.

Hourly rates are indicative, not tick-level trading, card settlement or exact invoice rates.
Manual rate updates require a decimal string and UTC observation date; saving one pauses automatic
updates. `POST /exchange-rate/automatic` resumes the configured source and attempts a refresh.

## 5. Backup/export APIs

These routes require the `AIBM_BACKUP_ADMIN_TOKEN` administrator bearer token. Missing backup
administrator configuration returns `503 BACKUP_ADMIN_NOT_CONFIGURED`; invalid credentials return
`401` and repeated failed attempts are rate-limited.

| Method | Path | Scope | Purpose |
|---|---|---|---|
| GET | `/backups` | `admin` | List backup files/history |
| POST | `/backups` | `admin` | Create a manual full backup |
| GET | `/backups/{id}/download` | `admin` | Download verified backup archive |
| POST | `/backups/validate` | `admin` | Upload and validate; stage only, do not restore |
| POST | `/backups/{id}/restore` | `admin` | Confirmed restore of a staged validated archive |
| GET | `/exports/usage.csv` | `admin` | CSV export of selected usage/session period |

`POST /backups/validate?filename=example.aibm-backup` accepts an `application/octet-stream`
raw archive and returns a staged ID and verified manifest. The manifest includes UTC observation
period bounds (or null for empty data), versions and record counts. Staging does not change the
database, and staged IDs do not survive restart. Restore accepts
`{"confirmation":"RESTORE DATABASE"}` and creates a verified pre-restore backup before replacement.
Only the current app/schema version is supported.

CSV requires `kind=sessions|model_usage|billing_items`, plus inclusive UTC `start` and `end`
dates (`YYYY-MM-DD`). Billing items are selected by billing month, including every snapshot for
the selected months; repeated snapshots must not be summed as separate consumption.
`data_source` labels provider-reported versus telemetry-derived values.

Backup scheduling and its former schedule endpoint have been removed. Legacy schedule settings
are ignored; existing backup records and archives remain untouched.

`GET /billing/current` returns the last successful snapshot and its items when available,
alongside the latest attempt and a freshness state. A failed refresh never substitutes telemetry
for official billing. Dashboard telemetry status reports whether any telemetry has been observed
and its last receipt time; a quiet client does not prove that the collector is disconnected.

## 5. OTel ingestion routes

Standard OTLP signal paths:

- `POST /v1/traces`
- `POST /v1/metrics`

Implemented routes accept `application/x-protobuf` and `application/json`, optionally gzip
compressed. Compressed input is limited to 4 MiB and decompressed input to 16 MiB. Responses use
the matching OTLP encoding, including partial-success counts for rejected spans or metric points;
malformed/oversized requests and unavailable storage return errors without echoing payloads.
Gauge, sum and histogram points are supported; unsupported metric types are rejected.
Do not enable logs in v1 unless required; do not export content-bearing log bodies. The OTel
Collector forwards internally; its host listeners are separate from these app routes.

## 6. Budget status response

Return separate values:

```json
{
  "period": "2026-12",
  "currency": {"primary": "INR", "secondary": "USD"},
  "allowance": {
    "base_credits": "3900",
    "flex_credits": "3100",
    "total_credits": "7000"
  },
  "usage": {
    "github_reported_credits": "1234.56",
    "otel_estimated_credits": "1180.20",
    "remaining_reported_credits": "5765.44",
    "reserved_for_controlled_agents": "250"
  },
  "financials": {
    "subscription_usd": "39.00",
    "usage_value_usd": "12.3456",
    "usage_value_inr": "1024.50",
    "additional_billed_usd": null,
    "additional_billed_inr": null,
    "fx_rate_usd_inr": "83.00",
    "fx_rate_observed_at": "2026-12-27T00:00:00Z"
  },
  "policy": {"state": "normal", "recommended_action": "continue"},
  "data_quality": {
    "billing_status": "current",
    "billing_fetched_at": "2026-12-27T10:00:00Z",
    "telemetry_status": "connected",
    "reconciliation_status": "partial"
  }
}
```

Values above are examples only. `additional_billed_*` must be `null`/unknown unless a verified GitHub billing field explicitly reports an actual additional charge; never default missing information to zero or infer it from credit usage value. Do not calculate `remaining_reported_credits` from a telemetry estimate. If GitHub's response does not provide a balance directly, derive remaining credits from configured allowance minus authoritative cumulative consumption for that calendar month and clearly label it as derived.

For GitHub AI-credit items, authoritative consumed credits are `grossQuantity`. The `discountQuantity` is the included/discounted portion and `netQuantity` is the billable remainder; do not use `netQuantity` as total consumption. `netAmount`, when returned, is GitHub's explicitly reported billable amount after discounts.
