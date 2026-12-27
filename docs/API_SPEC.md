# REST API Specification

Base path: `/api/v1` (the OTel ingestion routes are standard OTLP paths at `/v1/traces` and `/v1/metrics`). JSON responses use `application/json` and UTC ISO-8601 timestamps.

## 1. API conventions

- Authentication: `Authorization: Bearer <AIBM_API_TOKEN>` for API clients. Dashboard uses a secure local session or a separately configured local admin token; do not put the GitHub PAT in browser storage.
- Roles/scopes: `read`, `budget:request`, `budget:admin`, `admin`.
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
| GET | `/usage/agents` | `read` | Agent rollups where attributed |
| GET | `/billing/current` | `read` | Current period snapshot and normalized items |
| GET | `/billing/history` | `read` | Prior periods/snapshots |
| POST | `/billing/refresh` | `admin` | Request a manual GitHub poll |
| GET | `/settings` | `admin` | Non-secret settings only |
| PUT | `/settings` | `admin` | Validate and update settings |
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

Authorization must be transactional and must fail closed if budget data is stale beyond the configured safety window or database/policy evaluation fails.

### Other agent endpoints

| Method | Path | Scope | Purpose |
|---|---|---|---|
| POST | `/agents/{id}/heartbeat` | `budget:request` | Refresh allocation activity |
| GET | `/agents/{id}/allocation` | `budget:request` | Read current allocation |
| POST | `/agents/{id}/allocation/complete` | `budget:request` | Close allocation and submit final session metrics |
| POST | `/agents/{id}/allocation/revoke` | `budget:admin` | Revoke allocation |
| GET | `/agents/{id}/status` | `read` | Running/known state reported by controlled runner |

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

Reported usage is not authoritative GitHub billing data. Deduplicate by allocation and idempotency key.

## 4. Backup/export APIs

| Method | Path | Scope | Purpose |
|---|---|---|---|
| GET | `/backups` | `admin` | List backup files/history |
| POST | `/backups` | `admin` | Create a manual full backup |
| GET | `/backups/{id}/download` | `admin` | Download verified backup archive |
| POST | `/backups/validate` | `admin` | Upload and validate; stage only, do not restore |
| POST | `/backups/{id}/restore` | `admin` | Confirmed restore of a staged validated archive |
| GET | `/exports/usage.csv` | `admin` | CSV export of selected usage/session period |

Backup validation returns archive metadata, schema version, application version, included table summary, checksum status and compatibility status. Restore requires a second explicit confirmation and should be auditable.

## 5. OTel ingestion routes

Standard OTLP signal paths:

- `POST /v1/traces`
- `POST /v1/metrics`

Use the official OTLP HTTP payload format. Support protobuf and JSON only for content types explicitly configured. Do not enable logs in v1 unless required; do not export content-bearing log bodies. The OTel Collector forwards internally; host access to these app routes is not required.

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
