# Policy and Budget Rules

## 1. Accounting vocabulary

- **Subscription expense:** fixed plan fee, default USD 39/month for monthly Pro+.
- **Included allowance:** configured 7,000 AI Credits per calendar month, comprising 3,900 base + 3,100 flex.
- **Usage value:** consumed AI Credits multiplied by USD 0.01. This measures the model-usage value, not the subscription invoice.
- **Consumed credits:** sum GitHub `grossQuantity` for AI-credit items. `discountQuantity` is the included/discounted portion; `netQuantity` is the billable remainder, not total consumption.
- **Additional billed usage:** use GitHub `netAmount` only when explicitly returned; GitHub documents it as the billable amount after discounts. If no authoritative charge figure is available, display `unknown`/`not reported`, never zero by default. Do not infer this from usage value alone.
- **OTel estimate:** local session-level estimate/telemetry, not the account billing ledger.

## 2. Credit facts and reset

For the monthly Pro+ default:

| Item | Value |
|---|---:|
| Subscription | USD 39 |
| Base | 3,900 credits |
| Flex | 3,100 credits |
| Total | 7,000 credits |
| Usage value per credit | USD 0.01 |
| Total included usage value | USD 70 |

Base is applied before flex. Allowance resets at 00:00 UTC on the first day of each calendar month. Unused credits do not carry forward. All values must remain configurable because plan/account terms can change and annual/legacy accounts may differ.

## 3. Currency

- Primary dashboard currency: INR.
- Secondary currency: USD.
- Store USD/INR rate snapshots with source and observation timestamp.
- With `AIBM_FX_API_KEY`, use Open Exchange Rates' latest USD/INR feed at most hourly. Without a key, use Frankfurter v2 `https://api.frankfurter.dev/v2/rate/USD/INR` at most daily. Both are indicative data, not tick-level trading quotes or card issuer settlement rates.
- Allow manual override and provider disablement from Settings.
- Keep the last valid rate active on provider failure and show its observation time and latest refresh error.
- Historical financial displays use the exchange rate recorded for that snapshot/transaction; do not revalue the past silently.
- A missing current rate must not block credit accounting. Display the last known rate and its age, or show USD only.

## 4. Default policy thresholds

Thresholds apply to authoritative GitHub-reported credit consumption where available. If billing data is stale, apply the safety rules in section 7.

| Utilization | State | Required behavior |
|---:|---|---|
| below 70% | `normal` | Allow controlled agent requests within allocations |
| 70% | `warning` | Dashboard warning; expose advisory to agents |
| 80% | `optimize` | Recommend smaller allocations and model/call efficiency where client supports choice |
| 90% | `restricted` | Deny new high-size allocations; permit only allocations within a configured conservative cap |
| 95% | `approval_required` | Require an explicit admin approval for new allocations |
| 100% | `exhausted` | Deny new controlled allocations |

Thresholds are editable. Never label an advisory model recommendation as an enforced model switch.

## 5. Allocation model

1. An agent requests a credit allocation before starting a controlled run.
2. Policy engine validates remaining allowance, existing reservations, data freshness, request size, purpose and expiry.
3. The allocation is reserved atomically.
4. The controlled launcher associates the allocation ID with the launched CLI process/session.
5. Launcher periodically checks allocation state and estimated usage; it stops its own managed process at the configured limit or on revocation.
6. On completion, it submits final observed metrics and closes the allocation.
7. GitHub billing reconciliation later provides the account-level value; OTel provides trace attribution.

Reserved credits are not subtracted twice. Define `available_for_new_allocations = conservative_remaining_credits - active_reserved_credits`.

The launcher should use a conservative buffer because native/provider telemetry may be delayed. Do not promise exact per-request blocking based on asynchronous telemetry.

## 6. Enforcement boundary

### Enforceable in v1
- API authorization for custom controlled launchers.
- Allocation reservation/release.
- Launcher stopping a CLI process that it started and supervises.
- Enforcing the original allocation hard deadline; heartbeat leases cannot renew past it.
- Denial of future controlled sessions.
- Dashboard alerts and approval requirements.

### Not enforceable by AIBM in v1
- Blocking a request sent internally by the native VS Code Copilot extension.
- Reliably interrupting a native VS Code session at an exact credit boundary.
- Stopping a controlled CLI process at an exact consumed-credit boundary when GitHub CLI telemetry does not provide a verified per-run credit total.
- Changing model selection inside every native Copilot runtime.
- Changing GitHub account-level overage settings through the local service.

Native VS Code/CLI activity that bypasses the controlled launcher is monitored and counted, but it is not guaranteed to be hard-blocked. The operator should also configure GitHub's own billing/extra-usage controls where available.

## 7. Staleness and safe operation

- Define `billing_stale_after_minutes` (default 120) and expose it in settings.
- If billing data is stale, show a warning and deny new controlled runs. Unreconciled OTel
  observations cannot reliably be separated from billing in the current implementation, so they
  are not added to reported usage or subtracted as if known to be non-overlapping.
- `stale_safety_margin_percent` remains configurable but currently has no effect while stale
  billing blocks controlled-agent authorization.
- If billing has never succeeded, do not authorize new controlled runs unless the operator explicitly enables a documented bootstrap mode with a small hard cap.
- If budget state, DB or policy evaluation fails, deny new authorizations (fail closed).
- Do not assume missing telemetry means zero usage.

## 8. Agent permissions

- Read-only agents: summary/status read access only.
- Budget Agent: read usage, request allocations, read allocation state. No access to GitHub PAT or backup restore.
- Admin/operator: manage budgets, policies, GitHub integration, backup and restore.
- Agent allocation maximum, lifetime and per-agent defaults are configurable.

## 9. Audit requirements

Record budget configuration updates, threshold transitions, authorizations, denials, allocations, revocations, completions, stop requests and restore operations. Store reason codes and non-sensitive metadata only.
