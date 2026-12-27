# Decisions and Current References

## 1. Fixed decisions

| Topic | Decision |
|---|---|
| Product | AIBM – AI Budget Manager |
| Provider scope | GitHub Copilot only |
| Clients | VS Code Copilot + Copilot CLI |
| Primary billing source | GitHub personal-account AI-credit usage endpoint |
| Session telemetry | OpenTelemetry |
| Backend | Python 3.12+ / FastAPI |
| Database | SQLite + SQLAlchemy + Alembic |
| Frontend | HTML/CSS/vanilla JS; lightweight chart bundle only if needed |
| Dashboard style | Restrained Apple-inspired system utility aesthetic; original design |
| Deployment | Docker Compose on Linux Mint |
| Control model | Observe all; enforce only for explicitly controlled launcher workflows |
| Currency | INR primary, USD secondary |
| Backup | `.aibm-backup` ZIP archive with manifest/checksum, UI import/export |

## 2. Confirmed GitHub Pro+ monthly credit model

Current GitHub individual usage documentation lists Copilot Pro+ at USD 39/month with 3,900 base credits and 3,100 flex credits, 7,000 total. One AI Credit is USD 0.01 of usage value. Base is used first; flex follows. Credits reset at 00:00 UTC on the first of the calendar month and do not carry over.

Do not confuse USD 70 of total usage value with the USD 39 subscription price.

## 3. GitHub personal billing API

Documented endpoint:

```http
GET https://api.github.com/users/{username}/settings/billing/ai_credit/usage
Accept: application/vnd.github+json
Authorization: Bearer <PAT>
X-GitHub-Api-Version: 2026-03-10
```

Fine-grained personal access token permission documented for this user-level endpoint: `Plan` user permission, read. Confirm the endpoint against the actual personal account and current API version during Phase 3. Only the past 24 months are available according to the API docs.

Example `usageItems` fields documented include `product`, `sku`, `model`, `unitType`, `pricePerUnit`, `grossQuantity`, `grossAmount`, `discountQuantity`, `discountAmount`, `netQuantity`, `netAmount`, token input/output/image/cache metrics. Treat optionality as schema-defined and preserve unknown fields.

## 4. OpenTelemetry configuration

VS Code current settings include both Agent Host settings (`chat.agentHost.otel.*`, experimental) and extension-hosted settings (`github.copilot.chat.otel.*`). Use OTLP/HTTP endpoint `http://localhost:4318` and keep content capture false.

Copilot CLI and shared Copilot runtime OTel can be activated through `COPILOT_OTEL_ENABLED=true` and/or `OTEL_EXPORTER_OTLP_ENDPOINT`. Runtime docs list standard GenAI and `github.copilot.*` signals. Exact attributes vary by runtime/harness; use fixtures and a version-tolerant parser.

The VS Code Local harness is deprecated with removal planned for February 2027; implement for the current Copilot harness/Agent Host and extension-hosted telemetry paths, not only Local harness events.

## 5. Exchange-rate source

Default: Frankfurter v2 `GET https://api.frankfurter.dev/v2/rate/USD/INR`. It is a no-key reference-rate API; values are published reference rates and should not be presented as a real-time trading quote or exact card settlement rate. Refresh daily, cache by observation date and allow manual override.

## 6. Upstream references

- GitHub Copilot individual usage-based billing: https://docs.github.com/en/copilot/concepts/billing-and-usage/individuals/billing
- GitHub Copilot plans and allowances: https://docs.github.com/en/copilot/get-started/plans
- GitHub REST billing usage (user endpoint and token permission): https://docs.github.com/en/rest/billing/usage?apiVersion=2026-03-10
- GitHub Copilot OpenTelemetry reference: https://docs.github.com/en/copilot/reference/enterprise-administrators/opentelemetry-reference
- VS Code agent OpenTelemetry monitoring: https://code.visualstudio.com/docs/agents/guides/monitoring-agents
- VS Code AI settings reference: https://code.visualstudio.com/docs/agents/reference/ai-settings
- GitHub Copilot CLI command reference: https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-command-reference
- Frankfurter v2 exchange-rate API: https://frankfurter.dev/

## 7. Verification requirements

Upstream docs and product behavior can change. Before release, verify:
- Actual Pro+ plan and allowance on the user's account (monthly vs annual/legacy).
- Billing API access, permissions and current API version using the real account.
- Actual OTel output from installed VS Code version, active Copilot harness and CLI version.
- Whether each expected token/model/session attribute appears in the actual trace fixtures.
- Whether additional usage and extra-credit purchases are enabled in GitHub account billing settings.

Do not implement undocumented billing endpoints or scrape GitHub web pages as fallback.
