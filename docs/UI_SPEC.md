# UI Specification — restrained Apple-inspired dashboard

## 1. Design intent

The interface should feel like a polished native system utility: calm, precise, typographic and data-led. It may take broad inspiration from Apple's restrained product/settings pages and macOS utility interfaces, but it must be an original AIBM design and must not copy Apple's proprietary assets, logos, fonts or branded components.

**Do not build a generic “AI dashboard” aesthetic.** No gradients, glows, neon, glassmorphism, floating blobs, 3D illustrations, oversized cards or animated backgrounds.

## 2. Visual design tokens

### Light theme (v1 default)

| Token | Value / guidance |
|---|---|
| Page background | `#F5F5F7` or a similarly quiet neutral |
| Main surface | `#FFFFFF` |
| Primary text | `#1D1D1F` |
| Secondary text | `#6E6E73` |
| Divider | `#D2D2D7` at subtle opacity |
| Accent | restrained blue, e.g. `#0071E3` |
| Success | muted green; status only |
| Warning | muted amber; status only |
| Error | muted red; status only |
| Radius | 8–12 px for controls/panels; avoid pill-shaped everything |
| Shadow | none or extremely subtle elevation only where necessary |

Use CSS custom properties so a future theme can be introduced without redesigning components.

### Typography

Use system fonts only:

```css
font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
```

Do not bundle SF Pro or other proprietary font files. Establish a clear scale: 12–13 px metadata, 14–16 px body, 20–28 px page/section titles, 30–38 px key KPI values. Avoid huge hero headings that waste dashboard space.

### Layout and components

- Desktop: narrow left navigation rail or compact top navigation; content area with a reasonable max width.
- Mobile/narrow windows: collapse navigation and stack data sections.
- Favor whitespace, alignment, hairline dividers and simple rectangular regions.
- KPI figures may sit directly on the page or in flat white surfaces; avoid a grid of heavily shadowed rounded cards.
- Use one accent color for links, selected navigation and primary action only.
- Icons should be simple line icons from a small consistent icon set or CSS; no emoji icons in the main interface.
- Charts should have subtle grid lines, restrained series colors, readable labels and no gradient fills.
- Use tabular numerals for credits and currency.
- Show credit amounts, currency amounts and percentages to two decimal places. This is display
  formatting only: keep full precision in accounting, API responses, exports and editable inputs.

## 3. Navigation

1. **Overview** — current-month KPI and status.
2. **Usage** — daily trends and model mix.
3. **Sessions** — session list, details and attribution confidence.
4. **Budget** — allowance, thresholds, allocations and policy.
5. **Settings** — GitHub connection, plan and manual backup/restore.
6. **Help** — complete installation, operation, optional telemetry and recovery guide, available before unlocking.

Avoid nested menus for v1.

## 4. Overview page

Above the fold:
- Current plan and period.
- Credits used / 7,000 and remaining.
- Utilization bar (simple solid fill).
- Subscription expense, usage value and additional billed amount as distinct metrics.
- GitHub billing freshness and OTel connection state.

Below the fold:
- Daily consumption chart (last 30 days).
- Model usage table.
- Recent sessions with client source and attribution confidence.
- One clear alert area for stale data, threshold warning or integration errors.
- Icon-only, accessibly labelled theme, lock and billing refresh actions.

Do not imply OTel-derived session estimates are exact account billing values.

## 5. Usage and Sessions pages

Usage filters: period, model, source. Show credits, token counts and estimated/official designation.

Session table columns: start time, source, agent/session label, model, duration, input/output/cached tokens, estimated credits, attribution confidence. Clicking opens details with a tree of spans/tool calls. Do not display prompt or response text.

## 6. Budget page

Show base, flex and total allowance separately; consumed and remaining; active allocations and unallocated reserve; thresholds and state. Settings are editable using clear labels and helper text. Include a plain explanation that native VS Code Copilot cannot be hard-blocked by AIBM.

## 7. Settings page

Sections:
- GitHub account / PAT connection status (never reveal secret after save).
- Plan and allowance settings.
- USD/INR exchange rate, source/observation timestamp, automatic/manual/disabled mode, refresh
  status and manual override. Clearly label hourly rates as indicative, not trading or settlement
  rates.
- OTel connection status and setup instructions.
- Polling and data-retention settings.
- Manual backup creation and download; no backup scheduling or automatic retention.
- Database import/restore.

## 8. Backup/restore UI

- Button: `Create backup`.
- Button: `Download latest manual backup`.
- Upload control accepts only `.aibm-backup`.
- Upload first validates and shows a preview: created date, AIBM version, schema version, database integrity, checksum and record counts.
- Restore is a separate explicit destructive action. Require a typed confirmation phrase such as `RESTORE DATABASE`.
- Before restore, show the automatic pre-restore backup status.
- During restore show a maintenance/progress view and block normal writes.
- On completion, show success, new schema version and restart/reload status.
- If validation fails, explain why and leave the active database untouched.

## 9. Interaction and accessibility

- Every interactive control has a visible focus state and keyboard support.
- Labels are explicit; controls are not identified by placeholder text alone.
- Use semantic headings, buttons, tables and form elements.
- Status is expressed with text as well as color.
- Respect reduced-motion settings; no required animation.
- Provide loading, empty, stale, partial-data, disconnected and error states.

## 10. Frontend implementation limits

Use server-served HTML, CSS and vanilla JavaScript for v1. A small chart library may be bundled locally; do not depend on a remote CDN at runtime. Keep assets small and avoid a heavy SPA framework unless a concrete implementation need is demonstrated and approved.
