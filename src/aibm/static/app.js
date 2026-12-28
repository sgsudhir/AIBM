const state = { view: "overview" };
let adminToken = "";

function applyTheme(theme) {
  const dark = theme === "dark";
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  const toggle = document.querySelector("#theme-toggle");
  toggle.setAttribute("aria-pressed", String(dark));
  const label = dark ? "Switch to light theme" : "Switch to dark theme";
  toggle.setAttribute("aria-label", label);
  toggle.setAttribute("title", label);
  localStorage.setItem("aibm-theme", dark ? "dark" : "light");
}

const savedTheme = localStorage.getItem("aibm-theme");
const preferredTheme = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
applyTheme(savedTheme || preferredTheme);

document.querySelector("#theme-toggle").addEventListener("click", () => {
  const dark = document.documentElement.dataset.theme !== "dark";
  applyTheme(dark ? "dark" : "light");
});

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function highlightHelpCodeBlocks() {
  const shellPattern = /(^[ \t]*#.*$)|("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|(\$\{[^}]+\}|\$[A-Za-z_][A-Za-z0-9_]*)|((?<![\w./])--?[A-Za-z][A-Za-z0-9-]*)|(&&|\|\||[|<>])|(\b[A-Z][A-Z0-9_]*(?==))|\b(docker|python3?|openssl|umask|set|printf|export|awk|code|copilot|git|curl|mkdir|cd|sudo|env|rm|cp|mv|tar|find|node)\b/gm;
  const jsonPattern = /("(?:\\.|[^"\\])*"(?=\s*:))|("(?:\\.|[^"\\])*")|(\b(?:true|false|null)\b)|([{}[\],:])/g;

  for (const code of document.querySelectorAll(".help-guide pre > code")) {
    const source = code.textContent;
    const isJson = source.trimStart().startsWith("{");
    code.classList.add(isJson ? "language-json" : "language-bash");
    const pattern = isJson ? jsonPattern : shellPattern;
    let output = "";
    let cursor = 0;
    for (const match of source.matchAll(pattern)) {
      output += escapeHtml(source.slice(cursor, match.index));
      const token = match[0];
      const category = isJson
        ? match[1] ? "key" : match[2] ? "string" : match[3] ? "literal" : "operator"
        : match[1] ? "comment"
          : match[2] ? "string"
            : match[3] ? "variable"
              : match[4] ? "flag"
                : match[5] ? "operator"
                  : match[6] ? "variable"
                    : "command";
      output += `<span class="code-${category}">${escapeHtml(token)}</span>`;
      cursor = match.index + token.length;
    }
    output += escapeHtml(source.slice(cursor));
    code.innerHTML = output;
  }
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(adminToken ? { Authorization: `Bearer ${adminToken}` } : {}),
      ...(options.headers || {}),
    },
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.error?.message || body.message || `Request failed (${response.status})`);
  }
  return response.json();
}

function showStatus(message, kind = "warning") {
  const banner = document.querySelector("#global-status");
  banner.textContent = message;
  banner.hidden = false;
  banner.style.borderColor = kind === "error" ? "var(--error)" : "#e5c56e";
}

function clearStatus() {
  document.querySelector("#global-status").hidden = true;
}

function table(headers, rows) {
  if (!rows.length) return '<p class="empty">No data available.</p>';
  return `<table><thead><tr>${headers.map((h) => `<th>${escapeHtml(h)}</th>`).join("")}</tr></thead><tbody>${rows.map((row) => `<tr>${row.map((cell) => `<td>${escapeHtml(cell)}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
}

const decimalFormatter = new Intl.NumberFormat("en-US", {
  useGrouping: false,
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
const inrFormatter = new Intl.NumberFormat("en-IN", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

function formatDecimal(value) {
  return value == null ? "—" : decimalFormatter.format(value);
}

function formatInr(value) {
  return `₹${inrFormatter.format(value)}`;
}

function renderChart(containerId, items, labelKey, valueKey) {
  const container = document.querySelector(containerId);
  if (!items.length) {
    container.innerHTML = '<p class="empty">No telemetry observations for this period.</p>';
    return;
  }
  const values = items.map((item) => Number(item[valueKey] || 0));
  const max = Math.max(...values, 1);
  container.innerHTML = items.map((item) => {
    const height = Math.max(2, (Number(item[valueKey] || 0) / max) * 150);
    const label = String(item[labelKey] || "").slice(-5);
    return `<div class="bar-column" title="${escapeHtml(item[valueKey])}"><div class="bar" style="height:${height}px"></div><span>${escapeHtml(label)}</span></div>`;
  }).join("");
}

async function loadOverview() {
  document.querySelector("#overview-loading").hidden = false;
  document.querySelector("#overview-content").hidden = true;
  try {
    const [summary, daily, models] = await Promise.all([
      api("/api/v1/dashboard/summary"),
      api("/api/v1/usage/daily"),
      api("/api/v1/usage/models"),
    ]);
    const used = Number(summary.used_credits || 0);
    const allowance = Number(summary.allowance.total_credits || 0);
    const utilization = allowance ? Math.min(100, (used / allowance) * 100) : 0;
    const hasBilling = summary.data_state !== "missing";

    document.querySelector("#credits-used").textContent = hasBilling ? formatDecimal(summary.used_credits) : "—";
    const discountNote = summary.discounted_credits != null
      ? ` · ${formatDecimal(summary.discounted_credits)} covered/discounted`
      : "";
    document.querySelector("#allowance-label").textContent =
      hasBilling
        ? `of ${formatDecimal(summary.allowance.total_credits)} credits${discountNote}`
        : `Allowance: ${formatDecimal(summary.allowance.total_credits)} credits`;
    document.querySelector("#credits-remaining").textContent = hasBilling ? formatDecimal(summary.remaining_credits) : "—";
    document.querySelector("#subscription-value").textContent = summary.subscription_inr != null
      ? `${formatInr(summary.subscription_inr)} (${formatDecimal(summary.subscription_usd)} USD)`
      : `$${formatDecimal(summary.subscription_usd)}`;
    document.querySelector("#usage-value").textContent = !hasBilling
      ? "—"
      : summary.usage_value_inr != null
        ? `${formatInr(summary.usage_value_inr)} (${formatDecimal(summary.usage_value_usd)} USD)`
        : `$${formatDecimal(summary.usage_value_usd)}`;
    document.querySelector("#additional-billed-value").textContent =
      summary.additional_billed_inr != null
        ? `${formatInr(summary.additional_billed_inr)} (${formatDecimal(summary.additional_billed_usd)} USD)`
        : summary.additional_billed_usd != null
          ? `$${formatDecimal(summary.additional_billed_usd)}`
          : "Not reported";
    document.querySelector("#period-label").textContent = `${summary.plan_name} · ${summary.period}`;
    document.querySelector("#policy-state").textContent = summary.policy_state.replaceAll("_", " ");
    document.querySelector("#utilization-fill").style.width = `${utilization}%`;
    document.querySelector("#utilization-label").textContent = hasBilling ? `${formatDecimal(utilization)}%` : "—";

    if (summary.data_state === "missing") showStatus("GitHub billing usage is missing. Account totals are unavailable.", "warning");
    else if (summary.data_state === "stale") showStatus("GitHub billing data is stale. Budget authorization is conservatively restricted.", "warning");
    else if (summary.billing_status !== "current") showStatus("The latest billing refresh failed; showing the last successful data.", "warning");
    else clearStatus();

    document.querySelector("#telemetry-freshness").textContent = summary.telemetry_last_received_at
      ? `Last telemetry received: ${summary.telemetry_last_received_at}. No recent activity does not prove a connection failure.`
      : "No telemetry received yet. Connection status is unknown.";
    renderChart("#daily-chart", daily.estimated, "day", "events");
    document.querySelector("#model-table").innerHTML = table(
      ["Model", "Source", "Credits"],
      [
        ...models.official.map((row) => [
          row.model || "Unknown",
          "GitHub official",
          formatDecimal(row.gross_quantity),
        ]),
        ...models.estimated.map((row) => [
          row.model || "Unknown",
          "OTel estimate",
          formatDecimal(row.estimated_credits),
        ]),
      ].slice(0, 5)
    );
    document.querySelector("#recent-sessions").innerHTML = table(
      ["Started", "Source", "Model", "Tokens", "Confidence"],
      summary.recent_sessions.map((row) => [
        row.started_at || "Unknown",
        row.source,
        row.model_summary || "Unknown",
        `${row.input_tokens}/${row.output_tokens}`,
        row.attribution_confidence,
      ])
    );
    document.querySelector("#overview-loading").hidden = true;
    document.querySelector("#overview-content").hidden = false;
  } catch (error) {
    document.querySelector("#overview-loading").hidden = true;
    showStatus(error.message, "error");
  }
}

async function loadUsage() {
  const banner = document.querySelector("#usage-error");
  try {
    const [daily, models] = await Promise.all([
      api("/api/v1/usage/daily"),
      api("/api/v1/usage/models"),
    ]);
    banner.hidden = true;
    renderChart("#usage-chart", daily.estimated, "day", "events");
    document.querySelector("#usage-models").innerHTML = table(
      ["Model", "Gross consumed", "Discounted", "Billable net", "Billed USD", "Estimated credits", "Input tokens"],
      [
        ...models.official.map((row) => [
          row.model || "Unknown",
          formatDecimal(row.gross_quantity),
          formatDecimal(row.discount_quantity),
          formatDecimal(row.net_quantity),
          formatDecimal(row.net_amount),
          "—",
          "—",
        ]),
        ...models.estimated.map((row) => [
          row.model || "Unknown",
          "—",
          "—",
          "—",
          "—",
          formatDecimal(row.estimated_credits),
          row.input_tokens,
        ]),
      ]
    );
  } catch (error) {
    banner.hidden = false;
    banner.textContent = error.message;
  }
}

async function loadSessions() {
  const source = document.querySelector("#session-source").value;
  try {
    const sessions = await api(`/api/v1/usage/sessions?limit=200${source ? `&source=${encodeURIComponent(source)}` : ""}`);
    document.querySelector("#sessions-table").innerHTML = table(
      ["Start", "Source", "Session", "Model", "Input", "Output", "Estimated credits", "Confidence", "Status"],
      sessions.map((row) => [
        row.started_at || "Unknown",
        row.source,
        row.agent_name || row.external_session_id || "Unidentified",
        row.model_summary || "Unknown",
        row.input_tokens,
        row.output_tokens,
        row.estimated_credits_available ? formatDecimal(row.estimated_credits) : "Unavailable",
        row.attribution_confidence,
        row.status,
      ])
    );
  } catch (error) {
    showStatus(error.message, "error");
  }
}

async function loadBudget() {
  document.querySelector("#budget-loading").hidden = false;
  document.querySelector("#budget-content").hidden = true;
  try {
    const [budget, policy] = await Promise.all([
      api("/api/v1/budget/status"),
      api("/api/v1/budget/policies"),
    ]);
    document.querySelector("#budget-allowance").innerHTML = `
      <dt>Base</dt><dd>${escapeHtml(formatDecimal(budget.allowance.base_credits))}</dd>
      <dt>Flex</dt><dd>${escapeHtml(formatDecimal(budget.allowance.flex_credits))}</dd>
      <dt>Total</dt><dd>${escapeHtml(formatDecimal(budget.allowance.total_credits))}</dd>
      <dt>Reported usage</dt><dd>${escapeHtml(formatDecimal(budget.usage.github_reported_credits))}</dd>
      <dt>OTel estimate</dt><dd>${escapeHtml(formatDecimal(budget.usage.otel_estimated_credits))}</dd>
      <dt>Reserved</dt><dd>${escapeHtml(formatDecimal(budget.usage.reserved_for_controlled_agents))}</dd>
      <dt>Unreserved</dt><dd>${escapeHtml(formatDecimal(budget.usage.remaining_unreserved_credits))}</dd>`;
    for (const [name, value] of Object.entries(policy)) {
      const input = document.querySelector(`#policy-form [name="${name}"]`);
      if (input) input.value = value;
    }
    document.querySelector("#budget-loading").hidden = true;
    document.querySelector("#budget-content").hidden = false;
  } catch (error) {
    document.querySelector("#budget-loading").hidden = true;
    showStatus(error.message, "error");
  }
}

async function loadSettings() {
  try {
    const data = await api("/api/v1/settings");
    document.querySelector("#github-settings").innerHTML = `
      <dt>Account</dt><dd>${escapeHtml(data.github.username || "Not configured")}</dd>
      <dt>API version</dt><dd>${escapeHtml(data.github.api_version)}</dd>
      <dt>Secret configured</dt><dd>${data.github.connected ? "Yes" : "No"}</dd>
      <dt>Poll interval</dt><dd>${escapeHtml(data.billing.poll_interval_seconds)} seconds</dd>
      <dt>Stale after</dt><dd>${escapeHtml(data.billing.stale_after_minutes)} minutes</dd>`;
    for (const [name, value] of Object.entries(data.plan)) {
      const input = document.querySelector(`#plan-form [name="${name}"]`);
      if (input) input.value = value;
    }
    renderExchangeRate(data.fx);
  } catch (error) {
    showStatus(error.message, "error");
  }
}

function renderExchangeRate(fx) {
  const provider = fx.provider === "openexchangerates"
    ? "Open Exchange Rates (hourly)"
    : "Frankfurter (daily reference)";
  const mode = {
    auto: "Automatic",
    manual: "Manual override",
    disabled: "Automatic updates disabled",
  }[fx.mode] || "Unknown";
  document.querySelector("#fx-settings").innerHTML = table(
    ["Setting", "Value"],
    [
      ["Provider", provider],
      ["Mode", mode],
      ["Active USD/INR", fx.rate == null ? "Unavailable" : `1 USD = ${fx.rate} INR`],
      ["Rate source", fx.source || "No rate saved"],
      ["Rate freshness", fx.rate_status || "Unknown"],
      ["Observed at (UTC)", fx.observed_at || "Unknown"],
      ["Last attempt", fx.last_attempt_at || "Not checked"],
      ["Last error", fx.error_code || "None"],
    ]
  );
  document.querySelector("#fx-status").textContent = fx.error_code
    ? `Latest refresh failed (${fx.error_code}); the previous valid rate is retained.`
    : fx.rate == null
      ? "No rate is available yet. USD values remain available."
      : `Next automatic check is no more frequent than every ${fx.poll_interval_seconds} seconds.`;
}

function switchView(view) {
  state.view = view;
  document.querySelectorAll(".nav-link").forEach((link) => link.classList.toggle("active", link.dataset.view === view));
  document.querySelectorAll(".view").forEach((section) => section.classList.toggle("active", section.id === `view-${view}`));
  document.querySelector("#page-title").textContent = view[0].toUpperCase() + view.slice(1);
  document.querySelector("#dashboard-unlock").hidden = Boolean(adminToken) || view === "help";
  document.querySelector("#refresh-button").hidden = !adminToken;
  clearStatus();
  if (!adminToken) return;
  if (view === "overview") loadOverview();
  if (view === "usage") loadUsage();
  if (view === "sessions") loadSessions();
  if (view === "budget") loadBudget();
  if (view === "settings") loadSettings();
}

document.querySelectorAll(".nav-link").forEach((link) => link.addEventListener("click", () => switchView(link.dataset.view)));
document.querySelector("#session-source").addEventListener("change", loadSessions);

document.querySelector("#dashboard-unlock").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = document.querySelector("#dashboard-token");
  const token = input.value;
  const status = document.querySelector("#dashboard-auth-status");
  try {
    const response = await fetch("/api/v1/settings", {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!response.ok) {
      const body = await response.json();
      throw new Error(body.error?.message || `Request failed (${response.status})`);
    }
    adminToken = token;
    input.value = "";
    document.querySelector("#dashboard-unlock").hidden = true;
    document.querySelector("#dashboard-lock").hidden = false;
    status.textContent = "";
    switchView(state.view);
  } catch (error) {
    status.textContent = error.message;
  }
});

document.querySelector("#dashboard-lock").addEventListener("click", () => location.reload());

document.querySelector("#policy-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(event.currentTarget);
  const payload = {};
  for (const [name, value] of form.entries()) {
    const input = event.currentTarget.elements[name];
    payload[name] = input.type === "checkbox" ? input.checked : value;
  }
  try {
    await api("/api/v1/budget/policies", { method: "PUT", body: JSON.stringify(payload) });
    showStatus("Budget policy saved.", "success");
  } catch (error) {
    showStatus(error.message, "error");
  }
});

document.querySelector("#plan-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(event.currentTarget);
  const payload = Object.fromEntries(form.entries());
  payload.account_type = "individual";
  payload.billing_cycle = "calendar_month";
  payload.timezone = "Asia/Kolkata";
  try {
    await api("/api/v1/settings", { method: "PUT", body: JSON.stringify(payload) });
    showStatus("Plan settings saved.");
  } catch (error) {
    showStatus(error.message, "error");
  }
});

async function refreshBilling() {
  try {
    await api("/api/v1/billing/refresh", { method: "POST" });
    showStatus("Billing refresh completed.");
    if (state.view === "overview") loadOverview();
  } catch (error) {
    showStatus(error.message, "error");
  }
}

document.querySelector("#refresh-button").addEventListener("click", refreshBilling);
document.querySelector("#test-billing").addEventListener("click", async () => {
  try {
    const result = await api("/api/v1/billing/test", { method: "POST" });
    showStatus(result.connected ? "GitHub billing connection is available." : `GitHub billing unavailable: ${result.error_code}`);
  } catch (error) {
    showStatus(error.message, "error");
  }
});

const fxManualForm = document.querySelector("#fx-manual-form");
fxManualForm.elements.observation_date.value = new Date().toISOString().slice(0, 10);
fxManualForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(event.currentTarget);
  try {
    const fx = await api("/api/v1/exchange-rate/manual", {
      method: "PUT",
      body: JSON.stringify({
        rate: form.get("rate"),
        observation_date: form.get("observation_date"),
      }),
    });
    renderExchangeRate(fx);
    showStatus("Manual exchange rate saved; automatic updates are paused.", "success");
  } catch (error) {
    showStatus(error.message, "error");
  }
});

document.querySelector("#fx-refresh").addEventListener("click", async () => {
  try {
    const fx = await api("/api/v1/exchange-rate/refresh", { method: "POST" });
    renderExchangeRate(fx);
    showStatus("Exchange-rate refresh completed.", "success");
  } catch (error) {
    await loadSettings();
    showStatus(error.message, "error");
  }
});

document.querySelector("#fx-automatic").addEventListener("click", async () => {
  try {
    const fx = await api("/api/v1/exchange-rate/automatic", { method: "POST" });
    renderExchangeRate(fx);
    showStatus("Automatic exchange-rate updates enabled.", "success");
  } catch (error) {
    await loadSettings();
    showStatus(error.message, "error");
  }
});

document.querySelector("#fx-disable").addEventListener("click", async () => {
  try {
    const fx = await api("/api/v1/exchange-rate/disable", { method: "POST" });
    renderExchangeRate(fx);
    showStatus("Automatic exchange-rate updates disabled.", "success");
  } catch (error) {
    showStatus(error.message, "error");
  }
});

let stagedBackupId = null;
const backupStatus = document.querySelector("#backup-status");

async function backupRequest(path, options = {}) {
  if (!adminToken) throw new Error("Unlock the dashboard first.");
  const response = await fetch(path, {
    ...options,
    headers: { ...options.headers, Authorization: `Bearer ${adminToken}` },
  });
  if (!response.ok) {
    const body = await response.json();
    throw new Error(body.error?.message || `Request failed (${response.status})`);
  }
  return response;
}

function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

document.querySelector("#backup-create").addEventListener("click", async () => {
  backupStatus.textContent = "Creating and verifying backup…";
  try {
    await backupRequest("/api/v1/backups", { method: "POST" });
    backupStatus.textContent = "Backup created and verified.";
  } catch (error) {
    backupStatus.textContent = error.message;
  }
});

document.querySelector("#backup-download").addEventListener("click", async () => {
  try {
    const entries = await (await backupRequest("/api/v1/backups")).json();
    const latest = entries.find((entry) => entry.status === "success" && entry.backup_type === "manual");
    if (!latest) throw new Error("No manual backups are available. Create one first.");
    const response = await backupRequest(`/api/v1/backups/${encodeURIComponent(latest.id)}/download`);
    downloadBlob(await response.blob(), "aibm-backup.aibm-backup");
    backupStatus.textContent = "Verified backup downloaded.";
  } catch (error) {
    backupStatus.textContent = error.message;
  }
});

document.querySelector("#backup-file").addEventListener("change", () => {
  stagedBackupId = null;
  document.querySelector("#backup-restore").hidden = true;
  document.querySelector("#backup-preview").hidden = true;
  document.querySelector("#restore-confirmation").value = "";
  backupStatus.textContent = "Validate the selected backup before restoring.";
});

document.querySelector("#backup-validate").addEventListener("click", async () => {
  stagedBackupId = null;
  document.querySelector("#backup-restore").hidden = true;
  document.querySelector("#backup-preview").hidden = true;
  const file = document.querySelector("#backup-file").files[0];
  if (!file) {
    backupStatus.textContent = "Select a backup archive first.";
    return;
  }
  backupStatus.textContent = "Validating backup; the current database is unchanged…";
  try {
    const response = await backupRequest(
      `/api/v1/backups/validate?filename=${encodeURIComponent(file.name)}`,
      { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: file }
    );
    const data = await response.json();
    stagedBackupId = data.id;
    document.querySelector("#backup-preview").textContent = JSON.stringify(data.manifest, null, 2);
    document.querySelector("#backup-preview").hidden = false;
    document.querySelector("#backup-restore").hidden = false;
    backupStatus.textContent = "Backup validated. An automatic pre-restore backup is required.";
  } catch (error) {
    backupStatus.textContent = error.message;
  }
});

document.querySelector("#backup-restore").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!stagedBackupId) return;
  const confirmation = document.querySelector("#restore-confirmation").value;
  if (confirmation !== "RESTORE DATABASE") {
    backupStatus.textContent = "Type RESTORE DATABASE exactly to confirm.";
    return;
  }
  backupStatus.textContent = "Creating pre-restore backup and restoring; please wait…";
  try {
    const response = await backupRequest(`/api/v1/backups/${encodeURIComponent(stagedBackupId)}/restore`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ confirmation }),
    });
    const result = await response.json();
    stagedBackupId = null;
    document.querySelector("#backup-restore").hidden = true;
    document.querySelector("#restore-confirmation").value = "";
    backupStatus.textContent = `Restore complete. Schema: ${result.manifest.schema_version}.`;
  } catch (error) {
    backupStatus.textContent = error.message;
  }
});

document.querySelector("#csv-export").addEventListener("submit", async (event) => {
  event.preventDefault();
  const query = new URLSearchParams(new FormData(event.currentTarget));
  try {
    const response = await backupRequest(`/api/v1/exports/usage.csv?${query}`);
    downloadBlob(await response.blob(), `${event.currentTarget.elements.kind.value}.csv`);
    document.querySelector("#export-status").textContent = "CSV export downloaded.";
  } catch (error) {
    document.querySelector("#export-status").textContent = error.message;
  }
});

highlightHelpCodeBlocks();
switchView("overview");
