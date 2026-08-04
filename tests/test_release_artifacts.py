"""Structural tests for Sprint 12's release-hardening artifacts.

Static/file-content checks only, matching the pattern established in
test_docker_packaging.py / test_vps_deployment.py - verifies the release
documentation exists and covers what the sprint requires, not a substitute
for actually reading it.
"""

from pathlib import Path

import pytest

from app.core.config import Settings

REPO_ROOT = Path(__file__).resolve().parent.parent


def _read(relative_path: str) -> str:
    path = REPO_ROOT / relative_path
    assert path.exists(), f"expected file missing: {relative_path}"
    return path.read_text(encoding="utf-8")


# =============================================================================
# README.md
# =============================================================================


@pytest.mark.parametrize(
    "section",
    [
        "Project overview",
        "Architecture",
        "Features",
        "Screenshots",
        "Installation",
        "Docker Quick Start",
        "Development setup",
        "Production deployment",
        "Environment variables",
        "Monitoring",
        "Analytics",
        "OAuth login",
        "Backup & Restore",
        "Health checks",
        "Troubleshooting",
        "Roadmap",
        "License",
    ],
)
def test_readme_has_required_section(section: str) -> None:
    content = _read("README.md")

    assert f"## {section}" in content, f"README.md missing required section: {section}"


def test_readme_documents_every_settings_field() -> None:
    content = _read("README.md")

    for field_name in Settings.model_fields:
        assert field_name in content, f"README.md env var table is missing: {field_name}"


def test_readme_links_to_architecture_doc() -> None:
    content = _read("README.md")

    assert "docs/ARCHITECTURE.md" in content


def test_readme_warns_against_multiple_instances() -> None:
    content = _read("README.md")

    assert "one deployment" in content.lower() or "single-instance" in content.lower() or "duplicat" in content.lower()


# =============================================================================
# CHANGELOG.md
# =============================================================================


def test_changelog_exists() -> None:
    assert (REPO_ROOT / "CHANGELOG.md").exists()


@pytest.mark.parametrize("version", ["0.10.0", "0.10.1", "0.11.0", "0.11.1"])
def test_changelog_has_required_version(version: str) -> None:
    content = _read("CHANGELOG.md")

    assert version in content, f"CHANGELOG.md missing required version: {version}"


def test_changelog_covers_every_known_sprint() -> None:
    content = _read("CHANGELOG.md")

    for marker in [
        "Sprint 7B",
        "Sprint 8",
        "Sprint 9",
        "Sprint 9.5",
        "Sprint 10A",
        "Sprint 10B",
        "Sprint 11A",
        "Sprint 11B",
        "Sprint 11C",
        "Sprint 12",
    ]:
        assert marker in content, f"CHANGELOG.md missing a summary for: {marker}"


def test_changelog_includes_the_v1_0_0_candidate() -> None:
    content = _read("CHANGELOG.md")

    assert "v1.0.0" in content


# =============================================================================
# docs/ARCHITECTURE.md
# =============================================================================


def test_architecture_docs_exist() -> None:
    assert (REPO_ROOT / "docs" / "ARCHITECTURE.md").exists()


@pytest.mark.parametrize(
    "section",
    [
        "System diagram",
        "Request flow",
        "Queue flow",
        "Reply flow",
        "Worker lifecycle",
        "Scheduler lifecycle",
        "OAuth flow",
        "Monitoring flow",
        "Analytics flow",
    ],
)
def test_architecture_docs_have_required_section(section: str) -> None:
    content = _read("docs/ARCHITECTURE.md")

    assert f"## {section}" in content, f"docs/ARCHITECTURE.md missing section: {section}"


def test_architecture_docs_contain_an_ascii_diagram() -> None:
    content = _read("docs/ARCHITECTURE.md")

    assert "```" in content
    assert "FastAPI" in content
    assert "APScheduler" in content or "Scheduler" in content


# =============================================================================
# docs/RELEASE_NOTES_v1.0.0.md
# =============================================================================


def test_release_notes_exist() -> None:
    assert (REPO_ROOT / "docs" / "RELEASE_NOTES_v1.0.0.md").exists()


@pytest.mark.parametrize(
    "topic",
    ["Major features", "Breaking changes", "Known limitations", "Upgrade instructions"],
)
def test_release_notes_cover_required_topic(topic: str) -> None:
    content = _read("docs/RELEASE_NOTES_v1.0.0.md")

    assert topic in content, f"docs/RELEASE_NOTES_v1.0.0.md missing: {topic}"


# =============================================================================
# Repository cleanup - obsolete files actually gone
# =============================================================================


@pytest.mark.parametrize(
    "obsolete_path",
    ["docker/.gitkeep", "scripts/.gitkeep", "alembic/versions/.gitkeep"],
)
def test_obsolete_gitkeep_placeholders_were_removed(obsolete_path: str) -> None:
    """These directories have real tracked content now - the placeholder
    that only existed to keep an empty directory in git is no longer needed."""
    assert not (REPO_ROOT / obsolete_path).exists()


@pytest.mark.parametrize("directory", ["docker", "scripts", "alembic/versions"])
def test_formerly_gitkept_directories_still_have_real_content(directory: str) -> None:
    """Removing the .gitkeep must not have been the only thing in the
    directory - sanity check it wasn't accidentally emptied."""
    entries = [p for p in (REPO_ROOT / directory).iterdir() if p.name != "__pycache__"]
    assert len(entries) > 0, f"{directory} has no real content left"


# =============================================================================
# Security review basics (spot checks - the full review is manual/documented)
# =============================================================================


def test_env_is_gitignored() -> None:
    content = _read(".gitignore")

    assert ".env" in content.splitlines()


def test_backups_directory_is_gitignored() -> None:
    """scripts/backup.sh's config archive contains a live copy of .env."""
    content = _read(".gitignore")

    assert "backups" in content.lower()


def test_env_example_files_contain_no_populated_secrets() -> None:
    for template in (".env.example", ".env.production.example"):
        content = _read(template)
        for line in content.splitlines():
            if line.strip().startswith("ANTHROPIC_API_KEY=") and line.strip() != "ANTHROPIC_API_KEY=":
                assert "your" in line.lower() or "sk-ant-your" in line.lower(), (
                    f"{template} appears to have a real-looking ANTHROPIC_API_KEY value: {line!r}"
                )
