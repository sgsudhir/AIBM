# Architecture

## 1. Deployment shape

AIBM is a small single-host application with two containers and one persistent SQLite database file.

```text
VS Code Copilot ---------┐
                         ├── OTLP/HTTP ──> OTel Collector ──> AIBM OTLP routes
Copilot CLI -------------┘                                  │
                                                            v
GitHub AI-credit API ──> scheduled poller ─────────────> Usage processor
                                                            │
                                                            v
                                                Accounting + reconciliation
                                                            │
                                                            v
                                                   SQLite (WAL mode)
                                                            │
                                  ┌─────────────────────────┴──────────────────────┐
                                  v                                                v
                           Web dashboard                                     REST API
                                  │                                                │
                             Operator                                    Agent workflows
```

## 2. Containers

### `aibm`

- FastAPI application.
- Static frontend served by the same application.
- GitHub billing poller and hourly FX poller when its provider key is configured; otherwise the FX poller checks the no-key daily reference provider. Manual mode pauses automatic refresh.
- OTel OTLP ingest routes receiving forwarded collector traffic.
- SQLite database access.
- Backup/export/restore coordinator.
- Run one Uvicorn worker in v1.

### `otel-collector`

- OTLP HTTP receiver bound inside the Docker network.
- Memory limiter and batch processor.
- Forwards traces/metrics to the AIBM application over the private Compose network.
- No public host port required for internal collector-to-app forwarding.
- Host port 4318 is bound to `127.0.0.1` for HTTP. The optional TLS override also binds HTTPS
  port 4319 to loopback, for clients that prohibit cleartext export.

### SQLite

- File stored in the persistent `./data` bind mount or named volume.
- WAL mode, `foreign_keys=ON`, and a bounded `busy_timeout`.
- Not a container and not exposed over the network.

## 3. Host networking

- Dashboard/API: `127.0.0.1:8080 -> aibm:8080`.
- OTel ingress: `127.0.0.1:4318 -> otel-collector:4318`.
- Optional HTTPS ingress: `127.0.0.1:4319 -> otel-collector:4319`; trust is configured per client.
- Collector forwards to `http://aibm:8080` using the collector's OTLP HTTP exporter. The exporter appends the standard signal paths `/v1/traces` and `/v1/metrics`; AIBM implements those routes internally.
- Do not expose ports on `0.0.0.0` by default.

## 4. Telemetry flow

1. VS Code Copilot and Copilot CLI export OTel using OTLP/HTTP.
2. Collector receives, bounds memory and batches data.
3. Collector forwards OTLP payloads to AIBM's OTLP ingest routes over the private Docker network.
4. AIBM parses OTLP protobuf or JSON according to content type; unsupported payloads are rejected with an observable error.
5. The normalizer extracts known GenAI and Copilot attributes using a version-tolerant attribute mapping layer.
6. Raw safe metadata and normalized events are stored idempotently.
7. Session rollups are updated in the same transaction, using observed `chat` spans only.

Do not assume every client emits the same attributes or that session IDs are always present. Keep
allowlisted identifier strings and bounded numeric metadata; discard unknown strings and
content-bearing fields. Metrics are independent observations and do not increment session totals.
Only documented span event names are retained; other names are replaced by `otel.event`. Shared
`github-copilot` service names do not distinguish CLI from Agent Host. An isolated VS Code agent
session and Copilot CLI have exported traces and metrics over HTTPS. A user-selected VS Code
Copilot target exported traces over HTTPS; the Local harness exported traces and metrics over
loopback HTTP. Local harness HTTPS failed in the tested configuration. Other client configurations
remain unverified.

## 5. Billing flow

1. Scheduler calls GitHub personal AI-credit usage endpoint for current year/month.
2. The response is retained with a response hash and fetched timestamp. A response containing a
   configured secret or a recognizable GitHub token is rejected rather than stored.
3. `usageItems` are normalized by model/product/SKU/unit and token fields.
4. Billing summaries are derived from GitHub-reported `grossQuantity`, `netQuantity`, `grossAmount`, `netAmount`, `discount*` and token fields when present.
5. Reconciliation marks the account summary as current/stale/error; it does not merge OTel estimates into actual billing totals.

The exact response fields must be validated against current GitHub documentation and a real account response. Unknown fields must be preserved safely and ignored by calculations until mapped.

## 6. Processing model

Keep a simple architecture:

- FastAPI for synchronous APIs and UI.
- A small asyncio poller for GitHub billing; database backups are manual only.
- SQLAlchemy 2.x for database operations.
- A bounded internal queue is not required initially; if ingestion bursts cause write contention, add a small in-process queue, not Redis/Kafka.
- Use database transactions for event inserts, allocations and restore state.

Do not run separate microservices for accounting, policies or sessions.

## 7. Failure handling

| Failure | Required behavior |
|---|---|
| GitHub API unavailable | Keep last snapshot; mark stale; do not set usage to zero |
| OTel collector unavailable | Dashboard indicates telemetry disconnected; billing poller continues |
| AIBM temporarily unavailable | Collector retries/buffers within configured limits; monitor dropped telemetry |
| SQLite write failure | Return error; controlled authorization fails closed |
| FX provider unavailable | Keep last valid rate and its timestamp; show refresh error and allow manual value |
| Unknown OTel attribute | Preserve safe metadata and continue |
| Bad OTLP payload | Reject and log bounded diagnostic metadata, not payload content |

## 8. Scale and limits

Target one developer, one machine, low hundreds of sessions/month and ordinary Copilot activity. No horizontal scaling is required. If multiple app instances are ever needed, revisit SQLite and process locking before scaling.
