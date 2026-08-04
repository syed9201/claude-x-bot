"""Tests for the GET/POST/PATCH/DELETE /football/* JSON API endpoints (Sprint 13A)."""

from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base, get_db
from app.main import app
from app.models.keyword import Keyword, KeywordCategory
from app.models.monitored_account import MonitoredAccount
from app.services.token_manager import AuthenticationRequiredException, get_token_manager

engine = create_engine(
    "sqlite:///:memory:",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestSessionLocal = sessionmaker(bind=engine)

client = TestClient(app)


def _override_get_db() -> Generator[Session, None, None]:
    db = TestSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(autouse=True)
def _isolated_db() -> Generator[None, None, None]:
    Base.metadata.create_all(bind=engine)
    app.dependency_overrides[get_db] = _override_get_db
    yield
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_token_manager, None)
    Base.metadata.drop_all(bind=engine)


class _FailingTokenManager:
    def get_valid_access_token(self, *, force: bool = False) -> str:
        raise AuthenticationRequiredException("X refresh token is invalid or has been revoked")


# -- accounts ------------------------------------------------------------


def test_list_accounts_empty() -> None:
    response = client.get("/football/accounts")

    assert response.status_code == 200
    assert response.json() == []


def test_create_account_returns_201() -> None:
    response = client.post(
        "/football/accounts", json={"username": "FabrizioRomano", "display_name": "Fabrizio Romano"}
    )

    assert response.status_code == 201
    body = response.json()
    assert body["username"] == "FabrizioRomano"
    assert body["enabled"] is True
    assert body["polling_interval_seconds"] == 60


def test_create_account_with_custom_interval_and_priority() -> None:
    response = client.post(
        "/football/accounts",
        json={
            "username": "FabrizioRomano",
            "display_name": "Fabrizio Romano",
            "polling_interval_seconds": 30,
            "priority": 9,
        },
    )

    assert response.status_code == 201
    body = response.json()
    assert body["polling_interval_seconds"] == 30
    assert body["priority"] == 9


def test_create_duplicate_account_returns_409() -> None:
    client.post("/football/accounts", json={"username": "FabrizioRomano", "display_name": "Fabrizio Romano"})

    response = client.post("/football/accounts", json={"username": "FabrizioRomano", "display_name": "Duplicate"})

    assert response.status_code == 409


def test_update_account_toggles_enabled() -> None:
    created = client.post(
        "/football/accounts", json={"username": "FabrizioRomano", "display_name": "Fabrizio Romano"}
    ).json()

    response = client.patch(f"/football/accounts/{created['id']}", json={"enabled": False})

    assert response.status_code == 200
    assert response.json()["enabled"] is False


def test_update_account_polling_interval() -> None:
    created = client.post(
        "/football/accounts", json={"username": "FabrizioRomano", "display_name": "Fabrizio Romano"}
    ).json()

    response = client.patch(f"/football/accounts/{created['id']}", json={"polling_interval_seconds": 300})

    assert response.status_code == 200
    assert response.json()["polling_interval_seconds"] == 300


def test_update_nonexistent_account_returns_404() -> None:
    response = client.patch("/football/accounts/999", json={"enabled": False})

    assert response.status_code == 404


def test_delete_account_returns_204_and_removes_it() -> None:
    created = client.post(
        "/football/accounts", json={"username": "FabrizioRomano", "display_name": "Fabrizio Romano"}
    ).json()

    response = client.delete(f"/football/accounts/{created['id']}")

    assert response.status_code == 204
    assert client.get("/football/accounts").json() == []


def test_delete_nonexistent_account_returns_404() -> None:
    response = client.delete("/football/accounts/999")

    assert response.status_code == 404


def test_system_supports_at_least_50_monitored_accounts() -> None:
    for i in range(50):
        response = client.post("/football/accounts", json={"username": f"Account{i}", "display_name": f"Account {i}"})
        assert response.status_code == 201

    assert len(client.get("/football/accounts").json()) == 50


# -- keywords --------------------------------------------------------------


def test_create_keyword_returns_201() -> None:
    response = client.post("/football/keywords", json={"keyword": "Transfer", "category": "transfer"})

    assert response.status_code == 201
    body = response.json()
    assert body["keyword"] == "Transfer"
    assert body["category"] == "transfer"
    assert body["enabled"] is True


def test_create_duplicate_keyword_returns_409() -> None:
    client.post("/football/keywords", json={"keyword": "Transfer", "category": "transfer"})

    response = client.post("/football/keywords", json={"keyword": "Transfer", "category": "club"})

    assert response.status_code == 409


def test_update_keyword_toggles_enabled() -> None:
    created = client.post("/football/keywords", json={"keyword": "Transfer", "category": "transfer"}).json()

    response = client.patch(f"/football/keywords/{created['id']}", json={"enabled": False})

    assert response.status_code == 200
    assert response.json()["enabled"] is False


def test_update_nonexistent_keyword_returns_404() -> None:
    response = client.patch("/football/keywords/999", json={"enabled": False})

    assert response.status_code == 404


def test_delete_keyword_returns_204_and_removes_it() -> None:
    created = client.post("/football/keywords", json={"keyword": "Transfer", "category": "transfer"}).json()

    response = client.delete(f"/football/keywords/{created['id']}")

    assert response.status_code == 204
    assert client.get("/football/keywords").json() == []


def test_delete_nonexistent_keyword_returns_404() -> None:
    response = client.delete("/football/keywords/999")

    assert response.status_code == 404


# -- stats -------------------------------------------------------------


def test_stats_endpoint_on_empty_database() -> None:
    response = client.get("/football/stats")

    assert response.status_code == 200
    body = response.json()
    assert body["total_monitored_accounts"] == 0
    assert body["online_accounts"] == 0
    assert body["last_collected_tweet"] is None


def test_stats_endpoint_reflects_accounts() -> None:
    client.post("/football/accounts", json={"username": "Account1", "display_name": "Account1"})
    client.post("/football/accounts", json={"username": "Account2", "display_name": "Account2", "enabled": False})

    response = client.get("/football/stats")

    body = response.json()
    assert body["total_monitored_accounts"] == 2
    assert body["online_accounts"] == 1


# -- manual collection trigger --------------------------------------------


def test_collect_endpoint_never_crashes_when_authentication_fails() -> None:
    session = TestSessionLocal()
    session.add(MonitoredAccount(username="FabrizioRomano", display_name="Fabrizio Romano"))
    session.add(Keyword(keyword="Transfer", category=KeywordCategory.TRANSFER))
    session.commit()
    session.close()

    app.dependency_overrides[get_token_manager] = lambda: _FailingTokenManager()

    response = client.post("/football/collect")

    assert response.status_code == 200
    body = response.json()
    assert body["aborted"] is True
    assert body["accounts_polled"] == 0


def test_collect_endpoint_with_no_accounts_or_keywords_is_a_no_op() -> None:
    response = client.post("/football/collect")

    assert response.status_code == 200
    body = response.json()
    assert body["accounts_polled"] == 0
    assert body["tweets_saved"] == 0
