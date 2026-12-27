# AI Budget Manager (AIBM)

A small, local-first service for tracking GitHub Copilot usage across VS Code and Copilot CLI, reconciling it against GitHub AI Credit billing reports, displaying usage in a restrained dashboard, and authorizing agent work against configurable budgets.

> **Implementation status:** specification and handover package only. No production application code is included yet.

## Product boundaries

- Provider scope: GitHub Copilot only.
- Clients: VS Code Copilot and GitHub Copilot CLI.
- Usage collection: OpenTelemetry plus GitHub's personal-account AI-credit usage API.
- Backend: Python + FastAPI.
- Persistence: SQLite.
- UI: server-served HTML/CSS/vanilla JavaScript; restrained Apple-inspired system UI, not a branded clone.
- Deployment: Docker Compose on Linux Mint/Ubuntu.
- Control: budget status and API authorization for controlled agent launchers. Native VS Code Copilot requests cannot be hard-blocked by this service.
- Backup: complete database export/import with validation, pre-restore safety backup and audit record.

No OpenAI API, Claude, Gemini, Antigravity, general-purpose provider gateway, or cloud SaaS integration is in scope.

## Start with VS Code Copilot

1. Open this folder in VS Code.
2. Read `AGENTS.md` and `docs/PROJECT_SPEC.md` before changing files.
3. Work through `docs/IMPLEMENTATION_PLAN.md` in order. Do not implement all milestones in one pass.
4. Use `docs/ACCEPTANCE_CRITERIA.md` as the definition of done.
5. Begin with the task in `prompts/PHASE_0_AND_1_PROMPT.md`.

## Handover map

| File | Purpose |
|---|---|
| `AGENTS.md` | Instructions and guardrails for coding agents |
| `docs/PROJECT_SPEC.md` | Product requirements and exclusions |
| `docs/ARCHITECTURE.md` | Runtime architecture and data flows |
| `docs/DATA_MODEL.md` | SQLite entities, keys and accounting storage |
| `docs/API_SPEC.md` | REST API contract |
| `docs/POLICY_AND_BUDGET.md` | Credit accounting, budget policies and enforcement limits |
| `docs/UI_SPEC.md` | Visual design and dashboard behavior |
| `docs/BACKUP_RESTORE.md` | Database backup, export, import and restore requirements |
| `docs/SECURITY_PRIVACY.md` | Secrets, telemetry privacy and operational security |
| `docs/IMPLEMENTATION_PLAN.md` | Ordered development milestones |
| `docs/ACCEPTANCE_CRITERIA.md` | Testable completion criteria |
| `docs/DECISIONS_AND_REFERENCES.md` | Fixed decisions and current upstream references |
| `config/vscode-settings.example.json` | Example VS Code OTel configuration |
| `config/otel-collector.yaml.example` | OTel Collector baseline |
| `.env.example` | Local configuration template |
| `docker-compose.yml.example` | Docker Compose starting point |
| `examples/openapi.yaml` | Initial OpenAPI contract |

## Key accounting facts

For a monthly Copilot Pro+ plan, current GitHub documentation lists:

- Subscription price: **USD 39/month**.
- Included monthly allowance: **7,000 AI Credits**.
- Base allowance: **3,900 credits**.
- Flex allowance: **3,100 credits**.
- One AI Credit represents **USD 0.01** of model usage value.
- Base credits are consumed before flex credits; the allowance resets at 00:00 UTC on the first day of each calendar month and does not roll over.

The allowance's usage value is USD 70, but the subscription fee remains USD 39. Do not present the $70 usage value as a card charge. Store INR as the primary display currency and USD as the secondary currency, using a dated exchange-rate snapshot (default provider: Frankfurter v2; manual override available).

All plan values are editable configuration defaults. Confirm the actual account plan and allowance during setup; never assume the account is monthly rather than annual/legacy billing.

## Quick start after implementation

The completed application should support:

```bash
docker compose up -d --build
docker compose logs -f aibm
```

Default dashboard: `http://127.0.0.1:8080`.

For initial setup, copy `docker-compose.yml.example` to `docker-compose.yml`, copy `config/otel-collector.yaml.example` to `config/otel-collector.yaml`, copy `.env.example` to `.env`, and create `secrets/github_token.txt` with restrictive permissions.

Keep the app bound to loopback by default. Do not publish the dashboard, API or OTLP receiver directly to the internet.
