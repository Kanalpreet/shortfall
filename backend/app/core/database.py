"""Optional database configuration; this module never opens a connection."""

from dataclasses import dataclass
import os


@dataclass(frozen=True)
class DatabaseSettings:
    """Supabase/PostgreSQL settings, optional until a financial route is used."""

    database_url: str | None
    supabase_url: str | None
    supabase_anon_key: str | None
    supabase_service_role_key: str | None


def load_database_settings() -> DatabaseSettings:
    """Read configuration from environment without connecting."""
    return DatabaseSettings(
        database_url=os.getenv("DATABASE_URL"),
        supabase_url=os.getenv("SUPABASE_URL"),
        supabase_anon_key=os.getenv("SUPABASE_ANON_KEY"),
        supabase_service_role_key=os.getenv("SUPABASE_SERVICE_ROLE_KEY"),
    )
