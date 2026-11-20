# Shortfall

Shortfall is a foundation for an agentic invoice dispute and payment recovery system. This first milestone establishes the frontend and API shells only; it does not connect to customer data or perform recovery work.

## Project structure

- `frontend/` — React, Vite, TypeScript and Bootstrap 5 interface.
- `backend/` — FastAPI application with a health endpoint.
- `docs/` — intended architecture and staged development roadmap.

## Frontend setup

Requires Node.js and npm.

```bash
cd frontend
npm install
npm run dev
```

Create a production build with `npm run build`.

## Backend setup

Requires Python 3.10 or newer.

```bash
cd backend
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
uvicorn app.main:app --reload
```

The API runs at `http://127.0.0.1:8000`; check `GET /health` for service status. Run the basic API test from `backend/` with `python -m pytest`.

## Configuration

Copy `backend/.env.example` to `backend/.env` when local configuration is needed. Keep credentials out of source control. Supabase, Gemini and Gmail are placeholders for future work and are not connected in this milestone.

## Database foundation (Go 2)

Sequential Supabase PostgreSQL migrations are in `backend/migrations/`. Review `docs/database-design.md` and `docs/data-dictionary.md` before applying them. The API can read optional database settings through `app.core.database`, but no connection is opened and the health endpoint does not require credentials. Never expose `SUPABASE_SERVICE_ROLE_KEY` or `DATABASE_URL` to browser code.

## Current scope

The interface presents the planned Gap Atlas, Cause Lens and Resolution Navigator stages as placeholders. No invoice analysis, financial calculations, agents, database access, authentication, or email integration is implemented yet.
