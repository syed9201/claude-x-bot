"""Structural tests for Sprint 11A's Docker packaging.

These are static/file-content checks only - no Docker daemon is assumed to be
available in the test environment. They verify the packaging artifacts exist
and contain the directives the sprint requires, not that `docker build`
actually succeeds (that needs a live Docker install and is out of scope for
the unit test suite).
"""

from pathlib import Path

import pytest

from app.core.config import Settings

REPO_ROOT = Path(__file__).resolve().parent.parent


def _read(relative_path: str) -> str:
    path = REPO_ROOT / relative_path
    assert path.exists(), f"expected file missing: {relative_path}"
    return path.read_text(encoding="utf-8")


# --- Dockerfile ----------------------------------------------------------------------------


def test_dockerfile_exists() -> None:
    assert (REPO_ROOT / "docker" / "Dockerfile").exists()


def test_dockerfile_uses_a_python_slim_base_image() -> None:
    content = _read("docker/Dockerfile")

    assert "python:3.13-slim" in content


def test_dockerfile_is_a_multi_stage_build() -> None:
    content = _read("docker/Dockerfile")

    from_lines = [line for line in content.splitlines() if line.strip().upper().startswith("FROM")]
    assert len(from_lines) >= 2, "expected at least two FROM stages (multi-stage build)"
    assert any(" AS builder" in line for line in from_lines)
    assert any(" AS runtime" in line for line in from_lines)


def test_dockerfile_installs_dependencies_from_requirements() -> None:
    content = _read("docker/Dockerfile")

    assert "COPY requirements.txt" in content
    assert "pip install" in content
    assert "-r requirements.txt" in content


def test_dockerfile_copies_the_application() -> None:
    content = _read("docker/Dockerfile")

    assert "COPY app " in content
    assert "COPY alembic " in content
    assert "COPY alembic.ini" in content
    # The Python-3.13 imghdr compatibility shim tweepy needs at import time.
    assert "COPY imghdr.py" in content


def test_dockerfile_exposes_port_8000() -> None:
    content = _read("docker/Dockerfile")

    assert "EXPOSE 8000" in content


def test_dockerfile_runs_uvicorn_without_reload() -> None:
    content = _read("docker/Dockerfile")

    assert "uvicorn" in content
    assert "--reload" not in content


def test_dockerfile_runs_as_a_non_root_user() -> None:
    content = _read("docker/Dockerfile")

    assert "USER app" in content
    assert "useradd" in content


def test_dockerfile_declares_a_healthcheck_against_health_endpoint() -> None:
    content = _read("docker/Dockerfile")

    assert "HEALTHCHECK" in content
    assert "/health" in content


# --- entrypoint.sh -------------------------------------------------------------------------


def test_entrypoint_script_exists_and_applies_migrations() -> None:
    content = _read("docker/entrypoint.sh")

    assert content.startswith("#!")
    assert "alembic upgrade head" in content
    assert 'exec "$@"' in content


def test_entrypoint_script_has_no_crlf_line_endings() -> None:
    raw = (REPO_ROOT / "docker" / "entrypoint.sh").read_bytes()

    assert b"\r\n" not in raw, "CRLF line endings break the shebang inside the Linux container"


# --- docker-compose.yml ---------------------------------------------------------------------


def test_docker_compose_file_exists() -> None:
    assert (REPO_ROOT / "docker-compose.yml").exists()


def test_docker_compose_defines_the_service() -> None:
    content = _read("docker-compose.yml")

    assert "claude-x-bot" in content
    assert "dockerfile: docker/Dockerfile" in content


def test_docker_compose_restarts_unless_stopped() -> None:
    content = _read("docker-compose.yml")

    assert "restart: unless-stopped" in content


def test_docker_compose_loads_env_file() -> None:
    content = _read("docker-compose.yml")

    assert "env_file:" in content
    assert ".env" in content


def test_docker_compose_publishes_port_8000() -> None:
    content = _read("docker-compose.yml")

    assert "8000:8000" in content


def test_docker_compose_has_a_persistent_sqlite_volume() -> None:
    content = _read("docker-compose.yml")

    assert "/app/data" in content
    assert "sqlite_data" in content


def test_docker_compose_has_a_persistent_logs_volume() -> None:
    content = _read("docker-compose.yml")

    assert "/app/logs" in content
    assert "app_logs" in content


def test_docker_compose_declares_a_healthcheck() -> None:
    content = _read("docker-compose.yml")

    assert "healthcheck:" in content
    assert "/health" in content


# --- .dockerignore ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "entry",
    [".git", ".pytest_cache", "__pycache__", "venv", ".env", ".vscode", "tests", "docs", "*.pyc"],
)
def test_dockerignore_contains_required_entry(entry: str) -> None:
    content = _read(".dockerignore")

    assert entry in content.splitlines(), f"missing required .dockerignore entry: {entry}"


def test_dockerignore_does_not_exclude_the_imghdr_shim() -> None:
    """imghdr.py is explicitly COPYed by the Dockerfile - it must reach the build context."""
    content = _read(".dockerignore")

    assert "imghdr.py" not in content


# --- .env.production.example ------------------------------------------------------------------


def test_env_production_example_exists() -> None:
    assert (REPO_ROOT / ".env.production.example").exists()


@pytest.mark.parametrize("field_name", sorted(Settings.model_fields.keys()))
def test_env_production_example_documents_every_settings_field(field_name: str) -> None:
    content = _read(".env.production.example")

    assert f"{field_name}=" in content, f"missing required env var in .env.production.example: {field_name}"


def test_env_production_example_defaults_to_production_environment() -> None:
    content = _read(".env.production.example")

    assert "ENVIRONMENT=production" in content
    assert "DEBUG=false" in content


def test_gitignore_does_not_exclude_the_production_example() -> None:
    """.env.* is git-ignored, so the example template needs an explicit negation."""
    content = _read(".gitignore")

    assert "!.env.production.example" in content


# --- startup scripts -------------------------------------------------------------------------


def test_startup_sh_exists_and_runs_compose() -> None:
    content = _read("startup.sh")

    assert content.startswith("#!")
    assert "docker compose up" in content


def test_startup_sh_has_no_crlf_line_endings() -> None:
    raw = (REPO_ROOT / "startup.sh").read_bytes()

    assert b"\r\n" not in raw


def test_startup_bat_exists_and_runs_compose() -> None:
    content = _read("startup.bat")

    assert "docker compose up" in content


# --- Documentation -----------------------------------------------------------------------------


def test_docker_docs_exist() -> None:
    assert (REPO_ROOT / "docs" / "DOCKER.md").exists()


@pytest.mark.parametrize(
    "section",
    ["Installation", "Build", "Run", "Update", "Backup", "Restore", "Logs", "Troubleshooting"],
)
def test_docker_docs_include_required_section(section: str) -> None:
    content = _read("docs/DOCKER.md")

    assert f"## {section}" in content, f"missing required docs/DOCKER.md section: {section}"


def test_docker_docs_warn_against_multiple_worker_replicas() -> None:
    """The in-process APScheduler singleton must never run more than once per
    X account - this must be documented, not just true by accident."""
    content = _read("docs/DOCKER.md")

    assert "replicas" in content.lower() or "workers" in content.lower()
    assert "twice" in content.lower() or "duplicate" in content.lower()
