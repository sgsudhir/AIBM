# Security and Privacy Requirements

## 1. Threat model

AIBM is a local developer utility. It still handles a GitHub token, usage history and local project metadata. Treat it as sensitive.

## 2. Network boundaries

- Bind dashboard/API host port to `127.0.0.1:8080` by default.
- Bind OTel host port to `127.0.0.1:4318` by default.
- Optional local OTLP HTTPS is bound to `127.0.0.1:4319`; the baseline HTTP receiver remains
  available and neither receiver authenticates local senders.
- Collector-to-app traffic uses the private Compose network.
- Do not expose SQLite or the OTel receiver publicly.
- Remote access and reverse proxies are out of scope. Local collector TLS is allowed for Copilot
  runtimes requiring HTTPS; its private key is a secret and must not enter backups or source control.

## 3. GitHub token

- Use a fine-grained personal access token with only `Plan: read` for the personal AI-credit endpoint, if accepted by the account/API.
- Store token in a Docker secret or mounted environment file with restrictive permissions (`0600`).
- Never store token in SQLite, browser local storage, telemetry attributes, logs, API responses or backup archives.
- Provide a connection test that displays only success/failure and a safe error reason.
- On 401/403, do not retry indefinitely; mark integration unauthorized and ask operator to re-check permission/account eligibility.

## 3a. Exchange-rate provider key

- The optional Open Exchange Rates app ID is loaded from `AIBM_FX_API_KEY` as an environment
  secret. It must not be stored in SQLite, returned by settings APIs, written to logs, or included
  in backups.
- Open Exchange Rates sends the app ID as a query parameter. Never log the full request URL or
  provider exception text; expose only a bounded safe error code.
- If the key is not configured, use the no-key Frankfurter daily reference feed.

## 4. AIBM API authentication

- Generate distinct random API tokens. The app computes token hashes in memory for scope checks;
  configured token values remain environment secrets and are not written to SQLite.
- Separate read-only, agent and admin credentials; admin includes budget administration.
- The dashboard uses the admin bearer token in page memory, without cookies or browser storage;
  do not embed admin tokens in frontend code.
- Add CSRF protection to cookie-authenticated mutating routes.
- Rate-limit sensitive mutating operations and validate request size.
- Audit failed authorization attempts without recording bearer tokens.

Current implementation rate-limits failed credential checks and authenticated mutations per
client IP in each app process. The mutation limit defaults to 30 per minute and is configurable
with `AIBM_API_MUTATION_LIMIT_PER_MINUTE`. It does not yet distinguish individual controlled
agents sharing the same agent token. OTLP and backup uploads have explicit body limits.

## 5. Telemetry privacy

- Keep content capture disabled for both VS Code telemetry settings and Copilot runtime environment variables.
- Do not collect prompt/response content, source code, file contents or tool arguments.
- Capture identity only if explicitly needed; default false.
- Avoid storing full workspace paths. Use an operator-assigned project key where practical.
- Drop or redact known content-bearing attributes before persistence, even if a client unexpectedly sends them.
- Drop configured tokens and recognizable GitHub token formats from accepted metadata. This cannot
  identify every unknown secret deliberately placed in otherwise permitted metadata.
- Bound attribute count, string length, event size and retention.

## 6. Database and backups

- File permissions must restrict DB and backup access to the local user/service.
- Backups must exclude all secrets.
- Validate imported archives against ZIP traversal, symlink, compression bomb, member name, checksum and SQLite integrity issues.
- Use a pre-restore backup and atomic replacement.
- Restore must require admin scope and explicit UI confirmation.

## 7. Logging

Logs may include request IDs, status codes, event counts, source names and safe error codes. Do not log Authorization headers, GitHub token, complete OTLP payload, prompt/response content or raw uploaded archive contents.

## 8. Local development

- `.env` and secret files are gitignored.
- Provide `.env.example` with placeholders only.
- Use dependency pinning and a regular image update process.
- Do not use `latest` Docker image tags in the release Compose file.
