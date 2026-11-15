# Project conventions

- Inspect existing code and project guidance before modifying files.
- Prefer small, modular implementations that match the current scope.
- Keep financial calculations deterministic and separate from LLM logic.
- Add tests for business logic as it is introduced.
- Never expose or commit secrets; use environment variables and `.env.example` placeholders.
- Do not introduce unnecessary agents, dependencies, or infrastructure.
