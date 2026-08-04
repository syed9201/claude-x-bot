"""Tests for the Football Monitoring dashboard HTML routes (Sprint 13A)."""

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


def test_football_page_renders_200() -> None:
    response = client.get("/dashboard/football")

    assert response.status_code == 200
    assert "Football Monitoring" in response.text
    assert "Monitored Accounts" in response.text
    assert "Keywords" in response.text


def test_football_page_lists_seeded_accounts_and_keywords() -> None:
    session = TestSessionLocal()
    session.add(MonitoredAccount(username="FabrizioRomano", display_name="Fabrizio Romano"))
    session.add(Keyword(keyword="Here We Go", category=KeywordCategory.TRANSFER))
    session.commit()
    session.close()

    response = client.get("/dashboard/football")

    assert "FabrizioRomano" in response.text
    assert "Here We Go" in response.text


def test_stats_fragment_renders() -> None:
    response = client.get("/dashboard/football/fragments/stats")

    assert response.status_code == 200
    assert "Total Monitored Accounts" in response.text


def test_accounts_fragment_renders_empty_state() -> None:
    response = client.get("/dashboard/football/fragments/accounts")

    assert response.status_code == 200
    assert "No monitored accounts configured" in response.text


def test_keywords_fragment_renders_empty_state() -> None:
    response = client.get("/dashboard/football/fragments/keywords")

    assert response.status_code == 200
    assert "No keywords configured" in response.text


def test_add_account_form_creates_account_and_strips_at_sign() -> None:
    response = client.post(
        "/dashboard/football/accounts/add",
        data={"username": "@FabrizioRomano", "display_name": "Fabrizio Romano", "polling_interval_seconds": "45"},
    )

    assert response.status_code == 200
    assert "FabrizioRomano" in response.text

    accounts = client.get("/football/accounts").json()
    assert accounts[0]["username"] == "FabrizioRomano"
    assert accounts[0]["polling_interval_seconds"] == 45


def test_add_duplicate_account_form_does_not_crash() -> None:
    client.post(
        "/dashboard/football/accounts/add", data={"username": "FabrizioRomano", "display_name": "Fabrizio Romano"}
    )

    response = client.post(
        "/dashboard/football/accounts/add", data={"username": "FabrizioRomano", "display_name": "Duplicate"}
    )

    assert response.status_code == 200
    assert len(client.get("/football/accounts").json()) == 1


def test_toggle_account_flips_enabled_state() -> None:
    created = client.post(
        "/football/accounts", json={"username": "FabrizioRomano", "display_name": "Fabrizio Romano"}
    ).json()
    assert created["enabled"] is True

    response = client.post(f"/dashboard/football/accounts/{created['id']}/toggle")

    assert response.status_code == 200
    updated = client.get("/football/accounts").json()[0]
    assert updated["enabled"] is False


def test_update_account_interval_form() -> None:
    created = client.post(
        "/football/accounts", json={"username": "FabrizioRomano", "display_name": "Fabrizio Romano"}
    ).json()

    response = client.post(
        f"/dashboard/football/accounts/{created['id']}/interval", data={"polling_interval_seconds": "180"}
    )

    assert response.status_code == 200
    updated = client.get("/football/accounts").json()[0]
    assert updated["polling_interval_seconds"] == 180


def test_delete_account_form_removes_it() -> None:
    created = client.post(
        "/football/accounts", json={"username": "FabrizioRomano", "display_name": "Fabrizio Romano"}
    ).json()

    response = client.post(f"/dashboard/football/accounts/{created['id']}/delete")

    assert response.status_code == 200
    assert client.get("/football/accounts").json() == []


def test_add_keyword_form_creates_keyword() -> None:
    response = client.post(
        "/dashboard/football/keywords/add", data={"keyword": "Here We Go", "category": "transfer"}
    )

    assert response.status_code == 200
    assert "Here We Go" in response.text


def test_toggle_keyword_flips_enabled_state() -> None:
    created = client.post("/football/keywords", json={"keyword": "Transfer", "category": "transfer"}).json()

    response = client.post(f"/dashboard/football/keywords/{created['id']}/toggle")

    assert response.status_code == 200
    updated = client.get("/football/keywords").json()[0]
    assert updated["enabled"] is False


def test_delete_keyword_form_removes_it() -> None:
    created = client.post("/football/keywords", json={"keyword": "Transfer", "category": "transfer"}).json()

    response = client.post(f"/dashboard/football/keywords/{created['id']}/delete")

    assert response.status_code == 200
    assert client.get("/football/keywords").json() == []


def test_manual_collect_button_never_crashes_when_authentication_fails() -> None:
    session = TestSessionLocal()
    session.add(MonitoredAccount(username="FabrizioRomano", display_name="Fabrizio Romano"))
    session.add(Keyword(keyword="Transfer", category=KeywordCategory.TRANSFER))
    session.commit()
    session.close()

    app.dependency_overrides[get_token_manager] = lambda: _FailingTokenManager()

    response = client.post("/dashboard/football/collect")

    assert response.status_code == 200
    assert "Total Monitored Accounts" in response.text


def test_nav_bar_links_to_football_monitoring_page() -> None:
    response = client.get("/dashboard/football")

    assert response.status_code == 200
    assert '/dashboard/football' in response.text
