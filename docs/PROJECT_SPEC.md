# Project Specification

## 1. Purpose

Build a lightweight local service that monitors GitHub Copilot consumption from VS Code and Copilot CLI, reconciles it with GitHub's personal-account AI-credit billing report, presents a simple dashboard, and exposes usage/budget APIs for agent workflows.

The service is named **AI Budget Manager (AIBM)**.

## 2. Users and operating environment

- Primary operator: one developer on Linux Mint.
- Editor: VS Code with GitHub Copilot.
- CLI: GitHub Copilot CLI.
- Runtime: Docker Compose.
- Access: local browser and local agent processes.
- Default timezone for display: `Asia/Kolkata`; all stored instants and billing-period boundaries use UTC.

Multi-user administration and remote SaaS operation are out of scope.

## 3. Product goals

1. Observe Copilot agent sessions, LLM requests, models, token metrics, tool execution and durations where emitted by OTel.
2. Retrieve account-level AI-credit consumption from GitHub's documented personal billing endpoint.
3. Distinguish GitHub-reported credit usage from local telemetry estimates.
4. Attribute consumption to VS Code/CLI sessions and projects when reliable identifiers exist.
5. Show INR-first and USD-secondary consumption/value statistics.
6. Configure an allowance, warnings, spending policies and agent allocations.
7. Let custom agent workflows query budget state and request authorization.
8. Provide database backup download, upload/import, validation and restore through the dashboard.

## 4. Non-goals

- OpenAI, Anthropic, Gemini, Codex, Claude, Antigravity or any non-Copilot provider.
- A generic LLM gateway or interception proxy.
- Hard blocking of native VS Code Copilot extension requests.
- Automatic editing/injection into the Copilot extension.
- Cloud-hosted service, multi-tenant SaaS or team administration.
- Heavy analytics stack or external BI tools.
- Tracking code completions as AI credits; GitHub states code completions and next-edit suggestions are not billed in AI Credits for paid plans.
- Capturing prompts, generated responses, source code, file contents or tool arguments.

## 5. Subscription and credit defaults

Default account profile for a monthly Copilot Pro+ subscription:

| Setting | Default |
|---|---:|
| Subscription price | USD 39/month |
| Base AI Credits | 3,900/month |
| Flex AI Credits | 3,100/month |
| Total included allowance | 7,000/month |
| Usage value per AI Credit | USD 0.01 |
| Billing reset | 00:00 UTC, first calendar day of month |

The 7,000-credit allowance corresponds to USD 70 of model usage value. It does **not** mean that the subscription costs USD 70; the subscription fee remains USD 39. Base credits are used first, then flex credits. Credits do not roll over.

These values are setup defaults, not immutable constants. Provide settings to adjust plan price, base/flex/total allowance, billing cycle and account type. During onboarding, ask the operator to confirm the values shown by their GitHub account. Do not infer actual billing state from plan name alone.

## 6. Functional requirements

### FR-01 Telemetry ingestion
- Accept OTLP traces and metrics from VS Code and Copilot CLI through a local OTel Collector.
- Accept the currently supported OTLP HTTP transport used by the configured clients.
- Parse the standard GenAI semantic attributes and Copilot-specific attributes without assuming all attributes are always present.
- Store safe metadata only; content capture must remain disabled.
- Persist source, service name, trace ID, span ID, event time, model, token counts, tool name, duration and raw non-content attributes where available.
- Handle new/unknown attributes without failing ingestion.

### FR-02 GitHub billing collection
- Support personal-account endpoint `GET /users/{username}/settings/billing/ai_credit/usage`.
- Use minimum fine-grained PAT permission: `Plan: read`, subject to current GitHub documentation and actual endpoint availability.
- Send a supported `X-GitHub-Api-Version` header configured in settings.
- Poll the current calendar month; allow manual refresh.
- Store complete response snapshots and normalized `usageItems` with retrieval timestamp and response hash.
- Handle 401, 403, 404, 429 and 5xx distinctly; preserve the last successful result.
- Never fabricate account usage when the API is unavailable.

### FR-03 Reconciliation
- Show GitHub-reported credit totals as the account-level source of truth.
- OTel is for session-level attribution and estimated usage, not an additional amount to sum onto GitHub totals.
- Reconcile at model/product/time-period level when the available GitHub response permits it.
- Record data freshness and reconciliation status.
- Support attribution confidence: `direct`, `inferred`, `unattributed`.

### FR-04 Accounting
- Store credits with decimal-safe arithmetic.
- Keep subscription expense, included credit usage value and actual additional billed amount separate. If the available GitHub API response does not explicitly identify an additional charge, show it as unknown/null rather than zero or deriving it from usage value.
- Maintain dated USD/INR snapshots. Use hourly indicative rates when `AIBM_FX_API_KEY` is configured; otherwise use a no-key daily reference provider. Preserve manual override and historical rate references.
- Use the selected historical rate for historical INR values; do not reprice the past silently.
- Keep model-specific token cost estimates explicitly labelled `estimated`.

### FR-05 Dashboard
- Provide Overview, Usage, Sessions, Budget and Settings views.
- Display monthly allowance, used/remaining credits, utilization, subscription expense, usage value and additional billed amount separately.
- Show source freshness and warnings for missing/stale data.
- Support manual refresh.
- Allow budget, threshold, plan, exchange-rate and integration configuration.
- Follow the design system in `UI_SPEC.md`.

### FR-06 Budget policies
- Support monthly allowance and warning thresholds.
- Support agent allocation and reservation.
- Support a fail-closed authorization endpoint for controlled agents.
- Record every allow/deny/stop/revoke decision in the audit log.
- Do not claim control over native VS Code requests.

### FR-07 Backup/export/restore
- Create downloadable full database backups in a documented `.aibm-backup` archive format.
- Backups are manual only; preserve existing archives without automatic retention or deletion.
- Support uploaded backup validation, preview and explicit restore confirmation.
- Create an automatic pre-restore backup.
- Provide CSV export for usage/session tables as a separate reporting export.

### FR-08 Configuration and audit
- Store non-secret configuration in the database.
- Store GitHub PAT in an environment secret or mounted Docker secret, never in SQLite or backup archives.
- Audit settings changes, budget changes, allocations, restore operations and API control actions.

## 7. Non-functional requirements

- Lightweight: one FastAPI app, one OTel Collector, one SQLite database.
- No external database or queue in v1.
- Localhost-only host bindings by default.
- Persistent Docker volume for the database and backup directory.
- SQLite WAL mode; transaction timeouts and bounded write operations.
- One application worker initially.
- API errors must be structured and predictable.
- Automated tests for accounting, billing parsing, OTel parsing, budgets, API permissions, backup and restore.
- Complete behavior must remain useful if billing API access or telemetry is temporarily unavailable.

## 8. Success criteria

AIBM is ready for daily use when it:

1. Receives actual VS Code and Copilot CLI OTel data without recording prompt content.
2. Reads actual personal GitHub AI-credit usage when the account/API permission supports it.
3. Displays account usage and per-session telemetry without double counting.
4. Shows INR/USD conversions using saved rate snapshots.
5. Enforces allocations for processes explicitly launched through a supported controlled runner.
6. Refuses new controlled work when budget state is stale/unavailable or the policy denies it.
7. Creates and successfully restores a verified database backup from the dashboard.
