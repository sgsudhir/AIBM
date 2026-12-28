const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function dashboard(responses, helpBlocks = []) {
  const elements = new Map();
  function element(selector) {
    if (!elements.has(selector)) {
      elements.set(selector, {
        addEventListener() {},
        setAttribute() {},
        classList: { toggle() {} },
        style: {},
        dataset: {},
        value: "",
        textContent: "",
        innerHTML: "",
      });
    }
    return elements.get(selector);
  }
  const context = vm.createContext({
    document: {
      documentElement: { dataset: {} },
      querySelector: element,
      querySelectorAll: (selector) => selector === ".help-guide pre > code" ? helpBlocks : [],
    },
    localStorage: { getItem: () => null, setItem() {} },
    window: { matchMedia: () => ({ matches: false }) },
    fetch: async (url) => {
      assert.ok(Object.hasOwn(responses, url), `Unexpected request: ${url}`);
      return { ok: true, json: async () => responses[url] };
    },
  });
  element("#fx-manual-form").elements = { observation_date: { value: "" } };
  const script = fs.readFileSync(
    path.join(__dirname, "../src/aibm/static/app.js"),
    "utf8",
  );
  vm.runInContext(script, context);
  return { context, element };
}

const modelRows = {
  official: [{
    model: "model",
    gross_quantity: "6186.779351549",
    discount_quantity: "6174.22564945",
    net_quantity: "12.553702099",
    net_amount: "0.12553702",
  }],
  estimated: [{ model: "estimate", estimated_credits: "0.005", input_tokens: 42 }],
};

test("overview displays rounded values without altering decimal inputs", async () => {
  const summary = {
    used_credits: "6186.779351549",
    discounted_credits: "6174.22564945",
    allowance: { total_credits: "7000" },
    remaining_credits: "813.220648451",
    subscription_usd: "39",
    subscription_inr: "3246.7500",
    usage_value_usd: "61.86779351549",
    usage_value_inr: null,
    additional_billed_usd: "0.12553702",
    additional_billed_inr: null,
    plan_name: "Pro+",
    period: "2026-12",
    policy_state: "normal",
    data_state: "current",
    billing_status: "current",
    recent_sessions: [],
  };
  const { context, element } = dashboard({
    "/api/v1/dashboard/summary": summary,
    "/api/v1/usage/daily": { estimated: [] },
    "/api/v1/usage/models": modelRows,
  });
  await context.loadOverview();
  assert.equal(element("#credits-used").textContent, "6186.78");
  assert.equal(element("#credits-remaining").textContent, "813.22");
  assert.equal(element("#allowance-label").textContent, "of 7000.00 credits · 6174.23 covered/discounted");
  assert.equal(element("#subscription-value").textContent, "₹3,246.75 (39.00 USD)");
  assert.equal(element("#usage-value").textContent, "$61.87");
  assert.equal(element("#additional-billed-value").textContent, "$0.13");
  assert.equal(element("#utilization-label").textContent, "88.38%");
  assert.match(element("#model-table").innerHTML, /6186\.78/);
  assert.match(element("#model-table").innerHTML, /0\.01/);
  assert.equal(summary.used_credits, "6186.779351549");
  assert.equal(context.formatDecimal("12345678901234567890.125"), "12345678901234567890.13");
  assert.equal(context.formatDecimal(null), "—");
});

test("help is available while locked and theme changes preserve icon markup", () => {
  const { context, element } = dashboard({});
  element("#theme-toggle").innerHTML = "<svg></svg>";
  context.switchView("help");
  assert.equal(element("#dashboard-unlock").hidden, true);
  assert.equal(element("#refresh-button").hidden, true);
  context.applyTheme("dark");
  assert.equal(element("#theme-toggle").innerHTML, "<svg></svg>");
  context.switchView("overview");
  assert.equal(element("#dashboard-unlock").hidden, false);
});

test("help command and JSON snippets receive safe syntax highlighting", () => {
  const helpBlocks = [
    {
      textContent: 'docker compose up --detach\nexport AIBM_PATH="$PWD/data"\nPYTHONPATH=src python3 scripts/configure-github-billing.py',
      classList: { add(value) { this.language = value; } },
      innerHTML: "",
    },
    {
      textContent: '{\n  "enabled": true,\n  "endpoint": "https://127.0.0.1"\n}',
      classList: { add(value) { this.language = value; } },
      innerHTML: "",
    },
  ];
  const { context } = dashboard({}, helpBlocks);

  context.highlightHelpCodeBlocks();

  assert.equal(helpBlocks[0].classList.language, "language-bash");
  assert.match(helpBlocks[0].innerHTML, /class="code-command">docker<\/span>/);
  assert.match(helpBlocks[0].innerHTML, /class="code-flag">--detach<\/span>/);
  assert.match(helpBlocks[0].innerHTML, /class="code-variable">AIBM_PATH<\/span>/);
  assert.doesNotMatch(helpBlocks[0].innerHTML, /class="code-flag">-github/);
  assert.match(helpBlocks[1].innerHTML, /class="code-key">&quot;enabled&quot;<\/span>/);
  assert.match(helpBlocks[1].innerHTML, /class="code-literal">true<\/span>/);
  assert.match(helpBlocks[1].innerHTML, /class="code-string">&quot;https:\/\/127\.0\.0\.1&quot;<\/span>/);
});

test("missing billing data does not appear as zero consumption or full remaining allowance", async () => {
  const { context, element } = dashboard({
    "/api/v1/dashboard/summary": {
      used_credits: "0",
      discounted_credits: null,
      allowance: { total_credits: "7000" },
      remaining_credits: "7000",
      subscription_usd: "39",
      usage_value_usd: "0",
      additional_billed_usd: null,
      plan_name: "Pro+",
      period: "2026-12",
      policy_state: "stale",
      data_state: "missing",
      billing_status: "missing",
      recent_sessions: [],
    },
    "/api/v1/usage/daily": { estimated: [] },
    "/api/v1/usage/models": { official: [], estimated: [] },
  });
  await context.loadOverview();
  assert.equal(element("#credits-used").textContent, "—");
  assert.equal(element("#credits-remaining").textContent, "—");
  assert.equal(element("#usage-value").textContent, "—");
  assert.equal(element("#utilization-label").textContent, "—");
  assert.equal(element("#allowance-label").textContent, "Allowance: 7000.00 credits");
});

test("usage, sessions and budget format credits while preserving editable settings", async () => {
  const policy = { warning_percent: "70.1234" };
  const { context, element } = dashboard({
    "/api/v1/usage/daily": { estimated: [] },
    "/api/v1/usage/models": modelRows,
    "/api/v1/usage/sessions?limit=200": [{
      source: "copilot_cli",
      input_tokens: 42,
      output_tokens: 17,
      estimated_credits_available: true,
      estimated_credits: "12.3456",
      attribution_confidence: "direct",
      status: "active",
    }],
    "/api/v1/budget/status": {
      allowance: { base_credits: "3900", flex_credits: "3100", total_credits: "7000" },
      usage: {
        github_reported_credits: "6186.779351549",
        otel_estimated_credits: "0.005",
        reserved_for_controlled_agents: "2.5",
        remaining_unreserved_credits: "810.720648451",
      },
    },
    "/api/v1/budget/policies": policy,
  });
  await context.loadUsage();
  await context.loadSessions();
  await context.loadBudget();
  assert.match(element("#usage-models").innerHTML, /6186\.78/);
  assert.match(element("#sessions-table").innerHTML, /12\.35/);
  assert.match(element("#budget-allowance").innerHTML, /810\.72/);
  assert.match(element("#budget-allowance").innerHTML, /0\.01/);
  assert.equal(element('#policy-form [name="warning_percent"]').value, "70.1234");
});
