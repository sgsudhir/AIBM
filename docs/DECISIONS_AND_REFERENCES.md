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

VS Code current settings include both Agent Host settings (`chat.agentHost.otel.*`, experimental)
and extension-hosted settings (`github.copilot.chat.otel.*`). The shared runtime disables cleartext
OTLP/HTTP even on localhost, so AIBM provides an optional local HTTPS receiver on
`https://127.0.0.1:4319`, with certificate trust configured per client. Keep content capture false.
Synthetic HTTPS forwarding, the VS Code Copilot target, and Copilot CLI 1.0.129 have worked over
HTTPS. The VS Code Local harness exported over loopback HTTP; HTTPS failed in the tested setup.
Other configurations remain unverified.

Copilot CLI and shared Copilot runtime OTel can be activated through `COPILOT_OTEL_ENABLED=true` and/or `OTEL_EXPORTER_OTLP_ENDPOINT`. Runtime docs list standard GenAI and `github.copilot.*` signals. Exact attributes vary by runtime/harness; use fixtures and a version-tolerant parser.

The runtime defaults `service.name` to `github-copilot` for both CLI and Agent Host; it cannot
reliably identify the client. `github.copilot.cost` is a model multiplier, not currency, and
root/child usage can overlap. Do not add these observations to GitHub billing totals.

The VS Code Local harness is deprecated with removal planned for February 2027; implement for the current Copilot harness/Agent Host and extension-hosted telemetry paths, not only Local harness events.

## 5. Exchange-rate source

When `AIBM_FX_API_KEY` is configured, use Open Exchange Rates
`GET https://openexchangerates.org/api/latest.json?symbols=INR` and refresh no more frequently
than hourly by default. Its free plan requires an app ID and allows 1,000 requests/month; the
hourly polling default uses about 720 requests in a 30-day month, before operator-triggered
refreshes. The feed is indicative and hourly, not a tick-level quote, card settlement rate, or
trading rate. Do not log its query URL because the app ID is sent in that query.

Without that key, use Frankfurter v2
`GET https://api.frankfurter.dev/v2/rate/USD/INR` at most daily. It is a no-key reference-rate
API. Preserve immutable historical snapshots, expose source and observation timestamp, retain the
last valid rate on errors, and allow manual override or provider disablement.

## 6. Upstream references

- GitHub Copilot individual usage-based billing: https://docs.github.com/en/copilot/concepts/billing-and-usage/individuals/billing
- GitHub Copilot plans and allowances: https://docs.github.com/en/copilot/get-started/plans
- GitHub REST billing usage (user endpoint and token permission): https://docs.github.com/en/rest/billing/usage?apiVersion=2026-03-10
- GitHub Copilot OpenTelemetry reference: https://docs.github.com/en/copilot/reference/enterprise-administrators/opentelemetry-reference
- VS Code agent OpenTelemetry monitoring: https://code.visualstudio.com/docs/agents/guides/monitoring-agents
- VS Code AI settings reference: https://code.visualstudio.com/docs/agents/reference/ai-settings
- GitHub Copilot CLI command reference: https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-command-reference
- Frankfurter v2 exchange-rate API: https://frankfurter.dev/
- Open Exchange Rates latest endpoint: https://docs.openexchangerates.org/reference/latest-json
- Open Exchange Rates plan details: https://openexchangerates.org/signup/free
- Open Exchange Rates data frequency and rate limitations: https://openexchangerates.org/faq

## 7. Verification requirements

Upstream docs and product behavior can change. Before release, verify:
- Actual Pro+ plan and allowance on the user's account (monthly vs annual/legacy).
- Billing API access, permissions and current API version using the real account.
- Actual OTel output from installed VS Code version, active Copilot harness and CLI version.
- Whether each expected token/model/session attribute appears in the actual trace fixtures.
- Whether additional usage and extra-credit purchases are enabled in GitHub account billing settings.

Do not implement undocumented billing endpoints or scrape GitHub web pages as fallback.
