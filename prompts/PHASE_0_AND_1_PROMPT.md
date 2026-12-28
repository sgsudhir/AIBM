# Initial Copilot implementation prompt

This is a historical handover prompt, not the current implementation instruction. Phase 0 has
since been implemented separately; follow `docs/IMPLEMENTATION_PLAN.md` for Phase 1 instead.

You are implementing AIBM in this repository. Read `AGENTS.md`, `README.md`, `docs/PROJECT_SPEC.md`, `docs/ARCHITECTURE.md`, `docs/DATA_MODEL.md`, `docs/POLICY_AND_BUDGET.md` and `docs/IMPLEMENTATION_PLAN.md` first.

Implement **Phase 0 and Phase 1 only**. Do not start OTel ingestion, GitHub API integration, dashboard pages or agent enforcement yet.

Requirements:
1. Create the Python 3.12+ project using FastAPI, SQLAlchemy 2.x, Alembic and SQLite.
2. Provide typed configuration, structured logging with redaction, `/health` and `/ready`.
3. Configure SQLite WAL, foreign keys and a bounded busy timeout.
4. Create the initial Alembic migration for the database entities in `docs/DATA_MODEL.md` (it is acceptable to create only the entities needed in this phase, but include a migration plan for the remaining tables).
5. Implement decimal-safe credit and money utilities.
6. Implement UTC calendar-month boundaries and the default Pro+ settings: USD 39 subscription, 3,900 base credits, 3,100 flex credits, 7,000 total credits and USD 0.01 usage value per credit.
7. Add unit tests for the above calculations and reset boundaries.
8. Add Dockerfile, `.dockerignore`, `.gitignore`, the root `docker-compose.yml.example` as a real `docker-compose.yml`, and `.env.example`. Pin container image versions; do not use `latest`.
9. Keep host ports loopback-bound and do not add unnecessary services.

Before coding, provide a short implementation plan. Then implement only these phases, run tests/lint/type checks, and report changed files, commands run, results, limitations and the exact next milestone. Do not weaken a requirement to make a test pass. Do not add frontend frameworks or unrelated dependencies.
