"""Structural tests for Sprint 11C's VPS deployment automation.

Static/file-content checks plus, where a shell is available, real syntax
validation via `bash -n` (a real parser, not a heuristic) - no live VPS, no
internet access, and no Docker daemon are assumed to be required for this
test module to pass (see test_docker_packaging.py's live-Docker checks,
which stay separate and are exercised manually per the sprint's "do not
deploy to a live VPS" constraint).
"""

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
BASH_AVAILABLE = shutil.which("bash") is not None


def _read(relative_path: str) -> str:
    path = REPO_ROOT / relative_path
    assert path.exists(), f"expected file missing: {relative_path}"
    return path.read_text(encoding="utf-8")


# =============================================================================
# docs/VPS_SETUP.md
# =============================================================================


def test_vps_setup_docs_exist() -> None:
    assert (REPO_ROOT / "docs" / "VPS_SETUP.md").exists()


@pytest.mark.parametrize(
    "topic",
    [
        "Ubuntu",
        "Required packages",
        "Install Docker",
        "Install Docker Compose",
        "Firewall",
        "UFW",
        "Open ports",
        "deployment user",
        "SSH hardening",
        "Timezone",
        "Automatic security updates",
    ],
)
def test_vps_setup_docs_cover_required_topic(topic: str) -> None:
    content = _read("docs/VPS_SETUP.md")

    assert topic.lower() in content.lower(), f"docs/VPS_SETUP.md missing coverage of: {topic}"


def test_vps_setup_docs_target_ubuntu_24_04() -> None:
    content = _read("docs/VPS_SETUP.md")

    assert "24.04" in content


def test_vps_setup_docs_open_ports_exclude_the_app_port() -> None:
    """The app must only ever be reached through nginx - 8000 stays loopback-only."""
    content = _read("docs/VPS_SETUP.md")

    assert "ufw allow 22" in content
    assert "ufw allow 80" in content
    assert "ufw allow 443" in content
    assert "ufw allow 8000" not in content


def test_vps_setup_docs_disable_root_ssh_login() -> None:
    content = _read("docs/VPS_SETUP.md")

    assert "PermitRootLogin no" in content
    assert "PasswordAuthentication no" in content


# =============================================================================
# scripts/
# =============================================================================

SCRIPT_NAMES = ["lib.sh", "deploy.sh", "update.sh", "backup.sh", "restore.sh", "healthcheck.sh"]


@pytest.mark.parametrize("script_name", SCRIPT_NAMES)
def test_script_exists(script_name: str) -> None:
    assert (REPO_ROOT / "scripts" / script_name).exists()


@pytest.mark.parametrize("script_name", SCRIPT_NAMES)
def test_script_has_no_crlf_line_endings(script_name: str) -> None:
    raw = (REPO_ROOT / "scripts" / script_name).read_bytes()

    assert b"\r\n" not in raw, f"scripts/{script_name} has CRLF line endings - breaks under Linux bash"


@pytest.mark.parametrize("script_name", SCRIPT_NAMES)
def test_script_has_a_bash_shebang(script_name: str) -> None:
    content = _read(f"scripts/{script_name}")

    assert content.startswith("#!/usr/bin/env bash") or content.startswith("#!/bin/bash")


@pytest.mark.skipif(not BASH_AVAILABLE, reason="bash not available in this environment")
@pytest.mark.parametrize("script_name", SCRIPT_NAMES)
def test_script_passes_bash_syntax_check(script_name: str) -> None:
    """`bash -n` is a real parser (not a heuristic) - this is the actual
    syntax validation the sprint asks for, run wherever bash is present."""
    script_path = REPO_ROOT / "scripts" / script_name
    result = subprocess.run(
        ["bash", "-n", str(script_path)],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, f"bash -n scripts/{script_name} failed:\n{result.stderr}"


@pytest.mark.parametrize("script_name", [n for n in SCRIPT_NAMES if n != "lib.sh"])
def test_script_sources_the_shared_library(script_name: str) -> None:
    content = _read(f"scripts/{script_name}")

    assert 'source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"' in content


def test_script_enables_strict_error_handling() -> None:
    """Every script except healthcheck.sh should fail fast on an unset
    variable or a failing command - healthcheck.sh deliberately opts out of
    -e so a single failed check doesn't stop it from checking the rest."""
    for script_name in ["lib.sh", "deploy.sh", "update.sh", "backup.sh", "restore.sh"]:
        content = _read(f"scripts/{script_name}")
        assert "set -euo pipefail" in content, f"scripts/{script_name} does not enable strict mode"

    healthcheck_content = _read("scripts/healthcheck.sh")
    assert "set -uo pipefail" in healthcheck_content


# --- deploy.sh -----------------------------------------------------------------------------


def test_deploy_sh_pulls_the_repository() -> None:
    content = _read("scripts/deploy.sh")

    assert "git pull" in content


def test_deploy_sh_validates_env_before_deploying() -> None:
    content = _read("scripts/deploy.sh")

    assert "validate_env_file" in content


def test_deploy_sh_pulls_and_starts_via_compose() -> None:
    content = _read("scripts/deploy.sh")

    assert "compose pull" in content
    assert "compose up -d" in content


def test_deploy_sh_verifies_the_health_endpoint() -> None:
    content = _read("scripts/deploy.sh")

    assert "wait_for_http_200" in content
    assert "APP_HEALTH_URL" in content


# --- update.sh -----------------------------------------------------------------------------


def test_update_sh_backs_up_before_updating() -> None:
    content = _read("scripts/update.sh")

    backup_call_index = content.find("backup.sh")
    build_index = content.find("compose build")
    assert backup_call_index != -1, "update.sh does not call backup.sh"
    assert build_index != -1, "update.sh does not build a new image"
    assert backup_call_index < build_index, "update.sh must back up BEFORE building/swapping the new version"


def test_update_sh_has_a_minimal_downtime_swap_sequence() -> None:
    content = _read("scripts/update.sh")

    assert "compose build" in content
    assert "--no-deps" in content
    assert "wait_for_http_200" in content


def test_update_sh_rolls_back_on_failed_health_check() -> None:
    content = _read("scripts/update.sh")

    assert "PREVIOUS_IMAGE_ID" in content
    assert "docker tag" in content
    assert "rollback" in content.lower()


# --- backup.sh -----------------------------------------------------------------------------


def test_backup_sh_backs_up_sqlite_database() -> None:
    content = _read("scripts/backup.sh")

    assert "claude-x-bot-sqlite-data" in content


def test_backup_sh_backs_up_logs() -> None:
    content = _read("scripts/backup.sh")

    assert "claude-x-bot-logs" in content


def test_backup_sh_backs_up_config() -> None:
    """Interpreted as .env + nginx/ (this app has no file-upload feature to
    back up - see the script's own comments)."""
    content = _read("scripts/backup.sh")

    assert '".env"' in content
    assert '"nginx"' in content


def test_backup_sh_prunes_old_backups() -> None:
    content = _read("scripts/backup.sh")

    assert "BACKUP_RETENTION_DAYS" in content
    assert "-mtime" in content


# --- restore.sh -----------------------------------------------------------------------------


def test_restore_sh_restores_the_latest_backup_by_default() -> None:
    content = _read("scripts/restore.sh")

    assert "sort | tail -n 1" in content


def test_restore_sh_asks_for_confirmation_unless_forced() -> None:
    content = _read("scripts/restore.sh")

    assert "ASSUME_YES" in content
    assert "read -r -p" in content
    assert "--yes" in content


def test_restore_sh_stops_containers_before_restoring() -> None:
    content = _read("scripts/restore.sh")

    stop_index = content.find("compose stop")
    restore_call_index = content.find("restore_volume")
    assert stop_index != -1
    assert restore_call_index != -1
    assert stop_index < restore_call_index


# --- healthcheck.sh ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "check",
    ["Docker", "Nginx", "FastAPI", "OAuth", "Monitoring", "Scheduler"],
)
def test_healthcheck_sh_covers_required_layer(check: str) -> None:
    content = _read("scripts/healthcheck.sh")

    assert f"-- {check}" in content, f"healthcheck.sh has no section for: {check}"


def test_healthcheck_sh_checks_the_documented_endpoints() -> None:
    content = _read("scripts/healthcheck.sh")

    assert "APP_HEALTH_URL" in content
    assert "/auth/status" in content
    assert "/monitoring/status" in content


def test_healthcheck_sh_exits_non_zero_on_any_failure() -> None:
    content = _read("scripts/healthcheck.sh")

    assert "FAIL_COUNT" in content
    assert "exit 1" in content


# =============================================================================
# systemd/claude-x-bot.service
# =============================================================================


def test_systemd_unit_exists() -> None:
    assert (REPO_ROOT / "systemd" / "claude-x-bot.service").exists()


def test_systemd_unit_has_no_crlf_line_endings() -> None:
    raw = (REPO_ROOT / "systemd" / "claude-x-bot.service").read_bytes()

    assert b"\r\n" not in raw


def test_systemd_unit_has_required_sections_in_order() -> None:
    content = _read("systemd/claude-x-bot.service")

    unit_index = content.find("[Unit]")
    service_index = content.find("[Service]")
    install_index = content.find("[Install]")

    assert unit_index != -1
    assert service_index != -1
    assert install_index != -1
    assert unit_index < service_index < install_index


def test_systemd_unit_starts_and_stops_the_compose_stack() -> None:
    content = _read("systemd/claude-x-bot.service")

    assert "ExecStart=" in content
    assert "docker compose" in content
    assert "up -d" in content
    assert "ExecStop=" in content
    assert "down" in content


def test_systemd_unit_uses_oneshot_remain_after_exit() -> None:
    """The standard, correct pattern for wrapping a self-daemonizing `compose
    up -d` in systemd - Type=simple would misreport the unit as failed the
    instant ExecStart's short-lived process exits."""
    content = _read("systemd/claude-x-bot.service")

    assert "Type=oneshot" in content
    assert "RemainAfterExit=yes" in content


def test_systemd_unit_enables_boot_startup() -> None:
    content = _read("systemd/claude-x-bot.service")

    assert "WantedBy=multi-user.target" in content
    assert "Requires=docker.service" in content or "After=docker.service" in content


def test_systemd_unit_does_not_run_as_root() -> None:
    content = _read("systemd/claude-x-bot.service")

    assert "User=" in content
    for line in content.splitlines():
        if line.strip().startswith("User="):
            assert line.strip() != "User=root"


def test_systemd_unit_every_directive_line_has_an_equals_sign() -> None:
    """Crude structural check: every non-comment, non-section-header,
    non-blank line in a systemd unit is a `Key=Value` directive."""
    content = _read("systemd/claude-x-bot.service")

    for lineno, raw_line in enumerate(content.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            continue
        assert "=" in line, f"systemd unit line {lineno} is not a valid Key=Value directive: {line!r}"


# =============================================================================
# logrotate/claude-x-bot-nginx
# =============================================================================


def test_logrotate_config_exists() -> None:
    assert (REPO_ROOT / "logrotate" / "claude-x-bot-nginx").exists()


def test_logrotate_config_structural_syntax() -> None:
    content = _read("logrotate/claude-x-bot-nginx")

    active_lines = [line for line in content.splitlines() if line.strip() and not line.strip().startswith("#")]
    active = "\n".join(active_lines)
    assert active.count("{") == active.count("}")
    assert active.count("{") >= 1


def test_logrotate_config_targets_the_nginx_log_volume() -> None:
    content = _read("logrotate/claude-x-bot-nginx")

    assert "claude-x-bot-nginx-logs" in content
    assert "*.log" in content


def test_logrotate_config_reopens_nginx_logs_after_rotation() -> None:
    content = _read("logrotate/claude-x-bot-nginx")

    assert "postrotate" in content
    assert "endscript" in content
    assert "nginx -s reopen" in content


# =============================================================================
# docs/PRODUCTION_CHECKLIST.md
# =============================================================================


def test_production_checklist_exists() -> None:
    assert (REPO_ROOT / "docs" / "PRODUCTION_CHECKLIST.md").exists()


@pytest.mark.parametrize(
    "item",
    [
        "DNS configured",
        "SSL active",
        "OAuth authenticated",
        "Monitoring healthy",
        "Queue healthy",
        "Worker healthy",
        "Scheduler running",
        "Backups verified",
        "Restore tested",
        "Logs rotating",
        "Security headers",
        "Docker healthchecks",
        "Automatic restart",
    ],
)
def test_production_checklist_has_required_item(item: str) -> None:
    content = _read("docs/PRODUCTION_CHECKLIST.md")

    assert item in content, f"docs/PRODUCTION_CHECKLIST.md missing checklist item: {item}"


def test_production_checklist_items_are_actual_checkboxes() -> None:
    content = _read("docs/PRODUCTION_CHECKLIST.md")

    assert content.count("- [ ]") >= 13


# =============================================================================
# docs/RELEASE.md
# =============================================================================


def test_release_docs_exist() -> None:
    assert (REPO_ROOT / "docs" / "RELEASE.md").exists()


@pytest.mark.parametrize(
    "section",
    ["Upgrade procedure", "Rollback procedure", "Version tagging", "Release checklist"],
)
def test_release_docs_have_required_section(section: str) -> None:
    content = _read("docs/RELEASE.md")

    assert f"## {section}" in content, f"docs/RELEASE.md missing section: {section}"


def test_release_docs_reference_semantic_versioning() -> None:
    content = _read("docs/RELEASE.md")

    assert "MAJOR" in content
    assert "MINOR" in content
    assert "PATCH" in content


def test_release_docs_rollback_references_restore_script() -> None:
    content = _read("docs/RELEASE.md")

    assert "scripts/restore.sh" in content
