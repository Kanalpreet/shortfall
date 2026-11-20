# Development roadmap

1. **Project foundation (Go 1 complete)** — create the React/Vite/TypeScript and FastAPI shells, basic health check, setup guidance, and architecture notes.
2. **Database foundation (Go 2)** — define the tenant-aware PostgreSQL schema, migration set, RLS, and optional configuration without connecting the API.
3. **Deterministic financial engine (Go 3 complete)** — parse bank CSVs, produce explainable match candidates, and manage explicit payment allocations and balances with integer paise.
4. **Case intake** — build validated document upload and intake flows with provenance, file constraints, and review states.
5. **Investigation workflow** — implement explainable cause analysis and the first LangGraph workflow, keeping calculations in deterministic services.
6. **Resolution experience** — populate the Gap Atlas, Cause Lens, and Resolution Navigator with real, source-backed case data and human review controls.
7. **Communication preparation** — draft supported messages and establish review and approval policy before any sending integration.
8. **Hardening and operations** — add authentication/authorization, auditability, monitoring, security review, and end-to-end coverage before production use.

Each stage should establish its product behavior, API contracts, tests, and operational boundaries before the next stage expands scope.
