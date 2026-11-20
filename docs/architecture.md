# Intended architecture

## Application boundary

The React client will communicate with a FastAPI service. FastAPI will own validated API contracts and deterministic business rules. Future persistence is planned for Supabase PostgreSQL, and Gemini may support language tasks. Neither integration is present in the foundation.

## Planned LangGraph workflow

The eventual workflow is a five-agent graph. Each node will have a narrow responsibility and pass typed, auditable case state through the graph:

1. **Orchestrator** — controls workflow state, routes cases between steps, applies stopping conditions, and coordinates retries or human review.
2. **Intake** — receives and normalizes dispute materials into a structured case, while preserving source references and uncertainty.
3. **Investigator** — examines the case evidence and identifies possible causes and supporting facts. Any monetary calculations remain deterministic application logic, not LLM outputs.
4. **Communicator** — prepares a proposed customer or payer communication grounded in the approved case facts. Sending requires a later, explicit integration and policy.
5. **Critic** — checks evidence support, policy constraints, calculation references, and completeness; it can return work for revision or flag human review.

The graph should retain provenance for inputs and decisions, avoid treating model output as authoritative financial data, and expose reviewable outcomes through API contracts. Human approval and operational policies will be designed before any external action is enabled.

## Current implementation

The current backend exposes only `GET /health`; it has no live database connection, authentication, agent graph, or external service connections. Go 2 adds a Supabase-compatible schema and optional environment configuration only. The schema uses organization-scoped records and RLS; see `database-design.md` and `data-dictionary.md`. The frontend remains a static product-stage placeholder.
