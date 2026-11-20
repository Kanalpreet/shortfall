from datetime import date
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app.core.auth import AuthenticatedUser, get_current_user
from app.core.auth import get_current_user as auth_dependency
from app.api.financial import get_repository
from app.main import app


class FakeRepository:
    def __init__(self, allowed_organization, user_id):
        self.allowed_organization = allowed_organization
        self.user_id = user_id

    def _authorize(self, organization_id, user_id):
        if organization_id != self.allowed_organization or user_id != self.user_id:
            from app.repositories.postgres import NotMember
            raise NotMember("The authenticated user is not an active member of this organization.")

    def import_bank_transactions(self, **kwargs):
        self._authorize(kwargs["organization_id"], kwargs["user_id"])
        return {
            "import_id": uuid4(), "file_sha256": kwargs["file_sha256"],
            "imported_count": len(kwargs["transactions"]), "duplicate_count": len(kwargs["duplicates"]),
            "debit_count": sum(row.direction == "debit" for row in kwargs["transactions"]),
            "payment_ids": [uuid4() for row in kwargs["transactions"] if row.direction == "credit"],
            "issues": [],
        }

    def get_bank_account_currency(self, *, organization_id, bank_account_id, user_id):
        self._authorize(organization_id, user_id)
        return "INR"

    def list_transactions(self, *, organization_id, user_id, limit):
        self._authorize(organization_id, user_id)
        return []

    def get_match_context(self, *, organization_id, payment_id, user_id):
        self._authorize(organization_id, user_id)
        from app.services.matching import PaymentContext
        return PaymentContext(payment_id, None, 1200, "INR", date(2026, 2, 1), "UTR", None, None), []


def test_api_requires_supabase_user_and_returns_database_unconfigured_without_fake_success(monkeypatch):
    from app.core.database import DatabaseSettings
    monkeypatch.setattr("app.core.auth.load_database_settings", lambda: DatabaseSettings(None, None, None, None))
    with TestClient(app) as client:
        response = client.get(f"/financial/transactions?organization_id={uuid4()}")
    assert response.status_code == 503
    assert "authentication is not configured" in response.json()["detail"]


def test_api_checks_membership_and_imports_traceable_rows(monkeypatch):
    organization_id, user_id = uuid4(), uuid4()
    repository = FakeRepository(organization_id, user_id)
    app.dependency_overrides[get_repository] = lambda: repository
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(user_id)
    try:
        with TestClient(app) as client:
            response = client.post(
                f"/financial/imports/bank-csv?organization_id={organization_id}&bank_account_id={uuid4()}",
                files={"file": ("bank.csv", b"date,reference,amount,direction,currency\n01/02/2026,UTR1,12.34,CR,INR\n", "text/csv")},
            )
            forbidden = client.get(f"/financial/transactions?organization_id={uuid4()}")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json()["imported_count"] == 1
    assert len(response.json()["file_sha256"]) == 64
    assert forbidden.status_code == 403


def test_supabase_token_is_verified_with_user_endpoint(monkeypatch):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from fastapi.security import HTTPAuthorizationCredentials
    from app.core.database import DatabaseSettings

    user_id = uuid4()
    monkeypatch.setattr(
        "app.core.auth.load_database_settings",
        lambda: DatabaseSettings(None, "https://example.supabase.co", "public-anon-key", None),
    )
    captured = {}

    def fake_get(url, headers, timeout):
        captured.update(url=url, headers=headers, timeout=timeout)
        return SimpleNamespace(status_code=200, json=lambda: {"id": str(user_id)})

    monkeypatch.setattr("app.core.auth.httpx.get", fake_get)
    user = auth_dependency(HTTPAuthorizationCredentials(scheme="Bearer", credentials="user-access-token"))
    assert user.id == user_id
    assert captured["url"] == "https://example.supabase.co/auth/v1/user"
    assert captured["headers"]["Authorization"] == "Bearer user-access-token"
    assert captured["headers"]["apikey"] == "public-anon-key"

    monkeypatch.setattr("app.core.auth.httpx.get", lambda *args, **kwargs: SimpleNamespace(status_code=401, json=lambda: {}))
    with pytest.raises(HTTPException) as exc:
        auth_dependency(HTTPAuthorizationCredentials(scheme="Bearer", credentials="expired"))
    assert exc.value.status_code == 401
