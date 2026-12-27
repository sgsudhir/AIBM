# Instructions for coding agents

## Mission
Implement AIBM strictly according to the handover documents. It is a small personal GitHub Copilot usage monitor and budget controller, not a generic AI analytics platform.

## Mandatory reading
Before coding, read:
1. `README.md`
2. `docs/PROJECT_SPEC.md`
3. `docs/ARCHITECTURE.md`
4. The milestone-specific document relevant to the task.

## Scope controls
- Support only GitHub Copilot usage from VS Code and Copilot CLI.
- Use GitHub's personal-account AI-credit billing endpoint as the account-level billing source.
- Use OpenTelemetry for session/agent/model/tool visibility.
- Do not add other AI providers, MCP integrations, cloud services, Redis, Postgres, Kafka, Celery, Kubernetes, or a general-purpose LLM proxy.
- Do not scrape VS Code internals, extension files, local databases or private web pages.
- Do not attempt to patch or inject into the Copilot extension.
- Do not claim that native VS Code Copilot calls can be blocked by AIBM.

## Engineering rules
- Python 3.12+; FastAPI; SQLAlchemy 2.x; Alembic; SQLite.
- Use typed functions and Pydantic models for API boundaries.
- Use UTC for timestamps and month accounting. Display in configured local timezone (`Asia/Kolkata` by default).
- Use `Decimal` for monetary and credit arithmetic. Do not use binary floating point for accounting.
- Make migrations explicit. Never silently recreate or drop the database.
- Keep raw GitHub billing responses and normalized OTel event attributes for diagnosis, while never storing prompt, response or tool argument content.
- Make ingest idempotent using source IDs/trace-span IDs and deterministic payload hashes where required.
- Separate provider-reported credit usage from OTel-derived estimates. Never add overlapping totals.
- Fail closed when authorizing a controlled agent if the database, policy state or current usage view is unavailable.
- All budget allocation/reservation mutations must be transactional.
- Secrets must not be placed in frontend assets, API responses, logs, source control or backup archives.
- Keep the default app and OTLP endpoints loopback-only on the host.
- Build one app process initially; do not enable multiple Uvicorn workers until concurrency and SQLite locking have been explicitly designed and tested.

## UI rules
- Follow `docs/UI_SPEC.md` exactly.
- Use a restrained, Apple-inspired system interface: clear typography, whitespace, fine dividers, quiet surfaces, one restrained accent color.
- No gradients, glowing borders, glassmorphism, oversized rounded cards, neon colors, AI-generated artwork, animated backgrounds or excessive shadows.
- Use system fonts; do not bundle or redistribute Apple's proprietary fonts or assets.
- Do not use Apple's logo, product icons or imply the UI is an Apple product.
- Prefer semantic HTML, keyboard accessibility, responsive layout and clear empty/error states.

## Backup and restore rules
- Follow `docs/BACKUP_RESTORE.md`.
- Never copy a live SQLite database file as the backup mechanism. Use SQLite's online backup API or an equivalent transactionally consistent method.
- Validate archive paths, size, checksums, manifest and SQLite integrity before restore.
- Create a verified automatic pre-restore backup before replacing the active database.
- Never include `.env`, GitHub PATs, cookies or other secrets in backups.
- Never restore an uploaded archive automatically; require an explicit second confirmation in the UI.

## Development workflow
- Work one milestone at a time from `docs/IMPLEMENTATION_PLAN.md`.
- Write tests with the feature; do not postpone tests until the end.
- Do not add placeholders that report success without real behavior.
- If a documented upstream behavior cannot be verified, implement a visible `unsupported`/`not connected` state and record the uncertainty. Do not invent an API field or OTel attribute.
- Update documentation and examples when a contract changes. Any proposed scope change must be explained before implementation.
- Run formatting, linting, type checks and tests before marking a task complete.

## Definition of done
A task is complete only when its acceptance criteria are met, tests pass, errors are handled, the UI/API behavior is documented and no out-of-scope dependency has been added.
