# AI Budget Manager (AIBM)

AIBM is a small, local-first monitor for **your own GitHub Copilot account**, using GitHub's
personal-account AI-credit billing endpoint and optional OpenTelemetry from VS Code and Copilot CLI.
It runs a FastAPI application and SQLite database locally with Docker Compose.

## ✨ Highlights

- **Understand usage:** see gross credits consumed, covered/discounted credits, remaining
  allowance, estimated usage value and any GitHub-reported net billable amount separately.
- **See optional activity:** explore session, model and tool metadata from supported telemetry
  clients. Telemetry estimates are not official billing and are never added to GitHub totals.
- **Set budgets:** configure your own plan and review policy and allocation status.
- **Keep your data:** create and download verified backups manually; restore only after validation
  and explicit confirmation. No backup schedule or automatic retention is enabled.
- **Use a local interface:** light/dark themes, responsive layout and an in-app Help guide.

> **Important limitations:** Native VS Code Copilot requests cannot be blocked by AIBM. The
> controlled CLI launcher enforces its original maximum duration and stops its own process on
> authorization loss, but cannot stop at an exact consumed-credit boundary. Copilot OTel token and
> cost-multiplier signals are not a verified per-run credit total. Session details can mix events
> from different sessions of the same source; telemetry can be incomplete. FX data is hourly and
> indicative, not a tick-level quote or card settlement rate.

## 🚀 Installation: step by step

These commands use a Bash terminal on Linux (for example Ubuntu or Linux Mint). Windows users can
use WSL with Docker integration. The in-app **Help** page contains the same setup guide and is
available before unlocking the dashboard.

### 1. Install the prerequisites

1. Install [VS Code](https://code.visualstudio.com/). Open Extensions, search for **GitHub
   Copilot**, install it and sign in with the GitHub account you want to monitor. You need
   Copilot access and an account whose GitHub billing endpoint can be accessed.
2. Install Git, Python 3, OpenSSL and [Docker with Compose](https://docs.docker.com/compose/install/).
   Start Docker and ensure your user can run Docker commands.
3. Copy this repository's clone address from its GitHub page and use **Git: Clone** from the VS
   Code Command Palette, or download and extract the ZIP. Select **File → Open Folder**, choose
   the repository, then open **Terminal → New Terminal**. Run the commands below from that folder.

Shell examples use fenced `bash` blocks so GitHub and other Markdown renderers apply command
syntax highlighting. Keep the `bash` language tag when editing or adding shell command examples.

Check the prerequisites:

```bash
docker --version
docker compose version
python3 --version
openssl version
```

### 2. Create private credentials

Create a unique administrator token for the dashboard and backups. This creates `.env` with
owner-only permissions and refuses to overwrite an existing file:

```bash
umask 077
(
  set -o noclobber
  printf 'AIBM_BACKUP_ADMIN_TOKEN=%s\n' "$(openssl rand -hex 32)" > .env
)
```

If `.env` already exists, preserve it and securely add a unique random
`AIBM_BACKUP_ADMIN_TOKEN` of at least 32 characters instead. Do not replace an existing token
accidentally. On GitHub, open your profile menu → **Settings → Developer settings → Personal
access tokens → Fine-grained tokens**. Generate a token for your personal account, choose an
expiration and grant the account permission **Plan: read**, where available. Copy it securely.
Account and API access depend on GitHub's current permissions. Enter the GitHub username and PAT
into the local prompt:

```bash
PYTHONPATH=src python3 scripts/configure-github-billing.py
```

The PAT is not echoed, and the helper stores it with the username in owner-only `.env`. Never
paste credentials into chat, screenshots or source control. The GitHub PAT and administrator
token are different: only the administrator token belongs in the dashboard unlock form.
Backups exclude `.env`; keep credentials separately in secure storage.

### 3. Build and start

```bash
docker compose build aibm
docker compose run --rm --no-deps aibm alembic upgrade head
docker compose up -d
```

Open [http://127.0.0.1:8080/](http://127.0.0.1:8080/). To display your administrator token
locally for the unlock form, run the following and copy it privately:

```bash
awk -F= '/^AIBM_BACKUP_ADMIN_TOKEN=/{print substr($0,index($0,"=")+1)}' .env
```

Unlock, open **Settings → GitHub billing**, test the connection, then use the refresh icon at the
top. Check and update the plan name, price and credit allowance for your actual account; the
defaults are not suitable for every plan. The admin token remains only in the current page until
Lock or reload.

If port 8080 or 4318 is occupied, set `AIBM_HOST_PORT` or `AIBM_OTLP_HOST_PORT` in `.env`,
recreate the containers, and use the selected port. Data and backups persist in Docker volumes.
When updating AIBM, create a manual backup first and repeat the build and explicit migration
commands; startup never applies migrations. `http://127.0.0.1:8080/health` reports liveness;
`/ready` checks database access and migration state. Use your selected port if changed.

```bash
docker compose ps
docker compose logs --tail=100 aibm
docker compose down
```

`down` stops containers without removing their volumes. Keep the dashboard and OTLP receiver
loopback-only. API routes require a scoped token; health and OTLP routes are unauthenticated.
Do not use the local OTLP receiver with untrusted senders.

### 4. Read the dashboard

- **Overview:** gross credits used and remaining allowance, covered/discounted credits,
  subscription, gross usage value and additional billed amount. Usage value is not a card charge.
- **Usage and Sessions:** official GitHub billing and optional local telemetry are distinct
  sources and are never summed. Telemetry may be incomplete or unattributed. Export CSV in Usage.
- **Budget:** review allowance and policy. Native VS Code calls cannot be blocked; the experimental
  controlled launcher enforces its original maximum duration but cannot stop at a verified credit
  boundary.
- **Currency:** Settings shows the automatic USD/INR source, observation time and manual override.
  Hourly Open Exchange Rates needs an API key; without it, AIBM uses a daily Frankfurter reference
  rate. USD is shown when a rate is unavailable.

Billing periods use UTC. Plan defaults include monthly Pro+ at USD 39, 3,900 base plus 3,100 flex
credits and USD 0.01 per credit; confirm GitHub's current terms and your own account before using
these defaults. Full precision is retained for accounting, even though the UI displays two decimals.
GitHub billing refreshes every 300 seconds by default; set
`AIBM_BILLING_POLL_INTERVAL_SECONDS=0` to disable automatic polling.

### 5. Optional telemetry

GitHub billing works without telemetry. For session, agent, model and tool visibility, follow
[the optional VS Code and CLI telemetry steps](#optional-copilot-telemetry) below.

### 6. Back up and restore

In **Settings → Database backups**, select **Create backup**, then **Download latest manual
backup** and store it securely outside the Docker volumes. There is no scheduled backup.
To restore, select an archive and **Validate backup**, review the preview, then type
`RESTORE DATABASE` to confirm replacement. AIBM first creates and verifies a safety backup.
Run one app worker and no external database writers during restore. Only matching app and schema
versions are supported; existing older scheduled archives are preserved. See
[backup and recovery](#backup-and-recovery) for safety and recovery details.

### 7. Troubleshooting

- **App not ready:** check `docker compose ps` and logs, run the explicit migration and check ports.
- **Cannot unlock:** use this installation's administrator token, not the GitHub PAT. Recreate
  the app container after changing credentials.
- **Billing unavailable:** verify username, PAT permissions and account support, then test and
  refresh. A failed refresh preserves the last successful snapshot.
- **No telemetry:** check the collector, endpoints, certificate path and client settings; restart
  the client with the correct environment. Observability varies by client and session.

Never post credentials or raw sensitive telemetry when asking for help.

## Advanced token configuration

Set `AIBM_BACKUP_ADMIN_TOKEN` to a unique, random value of at least 32 characters before starting
the application. This is the dashboard and backup administrator token; it must differ from the
GitHub PAT and any other API tokens. For example, generate a restricted file outside the project:

```bash
mkdir -p -m 700 "$HOME/.config/aibm"
(umask 077; set -o noclobber; openssl rand -base64 48 > "$HOME/.config/aibm/backup-admin-token")
export AIBM_BACKUP_ADMIN_TOKEN="$(<"$HOME/.config/aibm/backup-admin-token")"
```

Keep the file private and do not overwrite an existing token unintentionally. Reload the
environment variable before every manual start or Compose recreation. Alternatively, keep Compose
configuration in a protected `.env` file; it must never be committed or included in backups.
Enter the administrator token on the dashboard unlock screen. It is retained only in the current
page and must be entered again after reload. Select Lock to clear the page.

Optional `AIBM_API_READ_TOKEN` and `AIBM_API_AGENT_TOKEN` grant read-only and controlled-agent
access respectively; each must be a distinct random value of at least 32 characters. The agent
token also grants read access. The administrator token grants all API permissions, including
backup and exports; there is no separate budget-administrator token. Missing credentials fail
closed and failed attempts are rate-limited per client IP in each app process.

For personal GitHub billing, set `AIBM_GITHUB_USERNAME` and `AIBM_GITHUB_PAT` in the environment
before starting Compose or the local app. Use a fine-grained personal PAT with `Plan: read` where
supported; never enter it in the dashboard or put it in source control. The account and endpoint
must actually support access. Settings provides connection testing and manual refresh; a failure
retains the last successful snapshot. Compose forwards the environment variables listed in
`.env.example`. Treat environment files and process environments as sensitive. To enter a PAT
without putting it in shell history or chat, run
`PYTHONPATH=src python3 scripts/configure-github-billing.py`; it
prompts for the PAT without echoing it and writes `.env` with owner-only permissions. Then
recreate the app container and run `./scripts/verify-github-billing.py`.

For hourly USD/INR updates, optionally create an Open Exchange Rates account and set
`AIBM_FX_API_KEY` in the owner-only `.env` file (or another protected environment source). Do not
put the key in the dashboard or a command line. The free plan provides 1,000 requests per month;
AIBM polls at most hourly by default, while manual refreshes may use additional requests. Without
this key, AIBM automatically checks Frankfurter's no-key daily reference feed once per day. The
Settings → USD/INR exchange rate section shows the active source, last observation and errors. A
manual rate pauses automatic updates; select **Use automatic rate** to resume or **Disable automatic
updates** to stop them. Published rates are indicative and not trading, card settlement or exact
invoice values. If a provider fails, the last valid snapshot remains active.

## Backup and recovery

For local development, set `AIBM_BACKUP_DIRECTORY` to a writable directory. Compose persists
archives in `aibm_backups`. No scheduled backups or automatic pruning occur; older scheduled
archives and historical records remain available. A verified pre-restore safety backup is still
mandatory.

Run exactly one application worker and no external database writers during restore. Staged
uploads are usable only until the process restarts. Only archives matching the current application
and schema versions can be restored. If automatic recovery fails, maintenance remains active:
stop the app, preserve the database and backup directory, and recover from a verified pre-restore
archive before restarting. Inspect and validate the archive on an isolated copy using a matching
AIBM version; do not overwrite the only remaining database or safety backup.

To check a safety archive without touching the original database, create a separate empty database
with the same app version, start a separate AIBM instance against it on another loopback port, and
use its Settings screen to validate and restore the archive. Confirm its data and make another
backup before deciding how to recover the original. Never copy a live SQLite database.

Archives exclude environment files and detect configured secrets and common GitHub token formats,
but cannot identify every unknown secret that might have been entered into database fields or
returned by GitHub. Protect backups as sensitive account data. CSV exports are reporting-only,
label their source, and are not restorable. See `docs/BACKUP_RESTORE.md` for details.

## Optional Copilot telemetry

The shared Copilot runtime disables cleartext HTTP export even on localhost. To enable the
additional local HTTPS receiver, from the repository root run:

```bash
./scripts/create-otel-certificate.sh
export AIBM_OTEL_UID="$(id -u)" AIBM_OTEL_GID="$(id -g)"
export AIBM_OTEL_TLS_DIR="$PWD/secrets/otel"
docker compose -f docker-compose.yml -f docker-compose.tls.yml.example up -d
```

For later restarts with HTTPS, export the three variables again and include both Compose files in
the `up -d` command. The ordinary Compose command alone does not enable the HTTPS override.

The helper requires OpenSSL and creates a new restricted directory with `server.crt` and its private
key. It refuses to overwrite an existing directory. Protect the key, do not commit or back it up,
and keep the same certificate until clients are updated with a replacement. The collector runs as
the specified host UID/GID so it can read the key. The override adds `127.0.0.1:4319` for HTTPS;
the baseline HTTP receiver on `127.0.0.1:4318` remains enabled for local clients. Neither receiver
authenticates local senders. Forwarding to AIBM uses HTTP on the private Compose network.

For Copilot CLI, install and authenticate it using
[GitHub's Copilot documentation](https://docs.github.com/en/copilot), then start it from a
separate terminal in the repository configured as follows (use an absolute certificate path):

```bash
export COPILOT_OTEL_ENABLED=true
export OTEL_EXPORTER_OTLP_ENDPOINT=https://127.0.0.1:4319
export OTEL_EXPORTER_OTLP_CERTIFICATE="$PWD/secrets/otel/server.crt"
export OTEL_SERVICE_NAME=aibm-copilot-cli
export OTEL_INSTRUMENTATION_GENAI_CAPTURE_CONTENT=NO_CONTENT
export OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=false
export COPILOT_OTEL_CAPTURE_CONTENT=false
export COPILOT_OTEL_CAPTURE_IDENTITY=false
copilot
```

For VS Code, open the Command Palette, select **Preferences: Open User Settings (JSON)** and
merge the following entries (also in `config/vscode-settings.example.json`) into your existing
JSON object. Do not add a second object. Agent Host settings do not apply from workspace settings.

```json
{
  "chat.agentHost.otel.enabled": true,
  "chat.agentHost.otel.exporterType": "otlp-http",
  "chat.agentHost.otel.otlpEndpoint": "https://127.0.0.1:4319",
  "chat.agentHost.otel.captureContent": false,
  "github.copilot.chat.otel.enabled": true,
  "github.copilot.chat.otel.exporterType": "otlp-http",
  "github.copilot.chat.otel.otlpEndpoint": "https://127.0.0.1:4319",
  "github.copilot.chat.otel.captureContent": false,
  "github.copilot.chat.otel.captureIdentity": false
}
```

Close all VS Code processes, then start a fresh process from a terminal in the repository:

```bash
export OTEL_EXPORTER_OTLP_CERTIFICATE="$PWD/secrets/otel/server.crt"
export OTEL_INSTRUMENTATION_GENAI_CAPTURE_CONTENT=NO_CONTENT
export OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=false
export COPILOT_OTEL_CAPTURE_CONTENT=false
export COPILOT_OTEL_CAPTURE_IDENTITY=false
code .
```

For extension-hosted Node exporters, `export NODE_EXTRA_CA_CERTS="$PWD/secrets/otel/server.crt"`
before starting VS Code may also be necessary; it does not affect the shared runtime's native
exporter. Managed settings and inherited environment variables can override user settings.
Do not set the CLI-specific service name globally for VS Code. Open a Copilot session and check
Overview or Sessions; a quiet client does not prove a connection failure.

An isolated VS Code agent session and Copilot CLI 1.0.129 exported traces and metrics through
HTTPS with content capture disabled. A VS Code session using the **Copilot** target was also
tested in a separate profile. A separate **Local** harness test successfully used HTTP on
`127.0.0.1:4318`; HTTPS export from that harness did not work in the tested setup.
For Local harness only, use `http://127.0.0.1:4318` as the extension-hosted endpoint (or
`COPILOT_OTEL_ENDPOINT`) and keep content and identity capture disabled. Do not apply that
HTTP endpoint to the shared runtime: it disables cleartext export. Other client configurations
remain unverified. Such sessions may consume Copilot credits. Telemetry attribution can be
incomplete as described below.

The app retains allowlisted string metadata and bounded safe numeric attributes, not arbitrary
span names or content fields. It stores supported gauge, sum and histogram points separately from
spans; other metric types receive OTLP partial rejection. Session token counts sum observed
`chat` spans and may still overlap between independently instrumented wrappers. Shared default
`github-copilot` telemetry is classified as `unknown`; extension `copilot-chat` can include multiple
harnesses. No OTel estimate is official GitHub billing or an additional amount to add to it.
Some VS Code spans omit a conversation ID, so session attribution is unavailable for those spans;
session details can currently mix events from different sessions of the same source.
The regression fixtures in `tests/fixtures/otel` are minimal sanitized reconstructions of
observed client traces and metrics, not raw captures: IDs, timestamps, model names and values
were replaced, and nonessential attributes and content were removed before saving.

### Local development

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
mkdir -p data
export AIBM_DATABASE_PATH="$PWD/data/aibm.db"
export AIBM_BACKUP_DIRECTORY="$PWD/backups"
export AIBM_BACKUP_ADMIN_TOKEN="$(<"$HOME/.config/aibm/backup-admin-token")"
.venv/bin/alembic upgrade head
.venv/bin/uvicorn aibm.main:app --host 127.0.0.1 --port 8080 --no-access-log
```

Run checks with `.venv/bin/ruff format --check .`, `.venv/bin/ruff check .`,
`.venv/bin/mypy`, and `.venv/bin/pytest`. The container installs pinned runtime dependencies from
`requirements.lock`; update the lock alongside dependency changes.
Dashboard formatting tests also run with `node --test tests/test_dashboard_formatting.cjs`.
Container images are pinned by digest in `Dockerfile` and `docker-compose.yml`; update and
revalidate those pins deliberately.

### Controlled Copilot CLI launcher

A supervised launcher is available at `scripts/run-controlled-copilot.py`. It verifies an AIBM
allocation before starting Copilot CLI, periodically heartbeats that allocation, and terminates
only its own process group if authorization is lost, the heartbeat fails, or the fixed original
allocation deadline is reached. The server will not let heartbeats renew beyond that deadline.

Example:

```bash
export AIBM_API_AGENT_TOKEN="<distinct agent token>"
export AIBM_URL="http://127.0.0.1:8080"
.venv/bin/python scripts/run-controlled-copilot.py \
  "Review the staged changes" \
  --requested-credits 10 \
  --allow-tool="shell(git:*)"
```

The launcher requires an installed Copilot CLI executable (`copilot` in `PATH`, or
`--copilot-executable`). It disables telemetry prompt/response content capture and tags its OTel
resource with the allocation ID for attribution. It does not claim to enforce native VS Code or
Copilot CLI sessions that bypass the launcher. GitHub's documented CLI telemetry does not provide
a verified per-run credit total, so credit-based auto-stop is unavailable; unknown usage is stored
as unknown, not zero. `--reported-credits` is optional and is an operator-reported estimate only.

### Deployment and live verification

Use the repository-provided, account-neutral verification helpers:

```bash
./scripts/verify-deployment.sh
./scripts/verify-github-billing.py
./scripts/verify-controlled-cli.sh
```

`verify-deployment.sh` builds Compose, applies migrations explicitly, starts loopback-bound
services, and waits for readiness. Set `AIBM_HOST_PORT` or `AIBM_OTLP_HOST_PORT` when the default
loopback ports are already in use. Docker daemon access is required.

`verify-github-billing.py` performs no writes and prints only a safe connection/error state.
It requires `AIBM_GITHUB_USERNAME` and `AIBM_GITHUB_PAT` supplied through the environment.
It never prints the PAT.

`verify-controlled-cli.sh` only checks that a supported Copilot CLI executable is installed and
responds to `--help`; it does not send a prompt or consume credits.

### Accounting services

The Python services in `aibm.accounting`, `aibm.settings_service`, and `aibm.exchange_rates`
provide the accounting core. Plan defaults are returned when no plan has been saved; saving a
validated plan persists it and an audit record together. Automatic USD/INR rates are stored as
immutable historical snapshots. Conversion returns the rate ID used, and a missing rate is never
assumed to be zero.

Amounts are `Decimal`, never floats. UTC month periods are half-open `[start, end)` intervals;
subscription expense, credit usage value, and any additional billed amount remain separate.

For example, after starting the containers, the following records an **illustrative** manual rate
and pauses automatic updates. Prefer the Settings form for routine use.
Replace `83.00` with the actual observed rate before running it:

```bash
docker compose exec -T aibm python - <<'PY'
from datetime import UTC, datetime
from decimal import Decimal
from aibm.config import Settings
from aibm.database import create_database_engine
from aibm.exchange_rates import save_manual_rate

engine = create_database_engine(Settings())
now = datetime.now(UTC)
rate = save_manual_rate(engine, Decimal("83.00"), now.date(), now, actor_id="operator")
print("Saved exchange-rate snapshot:", rate.id)
engine.dispose()
PY
```

## 📚 Project documentation

| Document | Purpose |
|---|---|
| [Project specification](docs/PROJECT_SPEC.md) | Requirements and product boundaries |
| [Architecture](docs/ARCHITECTURE.md) | Components and data flows |
| [Data model](docs/DATA_MODEL.md) | SQLite entities and accounting storage |
| [API specification](docs/API_SPEC.md) | API contract and authentication |
| [Policy and budget](docs/POLICY_AND_BUDGET.md) | Credit accounting and enforcement limits |
| [UI specification](docs/UI_SPEC.md) | Interface and accessibility |
| [Backup and restore](docs/BACKUP_RESTORE.md) | Archive validation and recovery |
| [Security and privacy](docs/SECURITY_PRIVACY.md) | Secret and telemetry handling |
| [Implementation plan](docs/IMPLEMENTATION_PLAN.md) | Ordered milestones |
| [Acceptance criteria](docs/ACCEPTANCE_CRITERIA.md) | Testable completion criteria |
| [Decisions and references](docs/DECISIONS_AND_REFERENCES.md) | Decisions and upstream references |
| [Agent instructions](AGENTS.md) | Repository contributor guardrails |

Configuration examples include [VS Code telemetry settings](config/vscode-settings.example.json),
[collector configuration](config/otel-collector.yaml.example),
[local HTTPS collector configuration](config/otel-collector-tls.yaml.example),
[Compose TLS override](docker-compose.tls.yml.example), and [.env.example](.env.example).
Use `docker-compose.yml`; `docker-compose.yml.example` is a historical, non-functional target.
