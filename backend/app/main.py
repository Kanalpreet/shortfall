"""Shortfall FastAPI entry point."""

from fastapi import FastAPI

from app.api.financial import install_error_handlers
from app.api.financial import router as financial_router
from app.api.health import router as health_router

app = FastAPI(title="Shortfall API", version="0.1.0")
app.include_router(health_router)
app.include_router(financial_router)
install_error_handlers(app)
