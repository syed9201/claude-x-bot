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


# =============================================================================
# Sprint 11B: Nginx + HTTPS production deployment
# =============================================================================


def _strip_nginx_comments(content: str) -> str:
    """Drop `#`-comment lines/trailing comments, so checks for "is this
    directive actually active" aren't fooled by explanatory prose that
    happens to mention the same words (e.g. a comment explaining *why*
    Strict-Transport-Security is intentionally absent)."""
    return "\n".join(line.split("#", 1)[0] for line in content.splitlines())


def _nginx_structural_syntax_errors(content: str) -> list[str]:
    """A crude, Docker-free approximation of `nginx -t`: brace balance, and the
    file doesn't end mid-directive. Not a real parser (a directive's value can
    legitimately span multiple lines - e.g. `log_format`'s concatenated quoted
    strings, or `gzip_types`' multi-line list - so this deliberately does NOT
    require every individual line to end in a terminator, only the file as a
    whole). Just enough to catch an unbalanced brace or a truncated file
    before a real `nginx -t` run."""
    errors: list[str] = []

    depth = 0
    for lineno, raw_line in enumerate(content.splitlines(), start=1):
        line = raw_line.split("#", 1)[0]
        depth += line.count("{") - line.count("}")
        if depth < 0:
            errors.append(f"line {lineno}: unbalanced closing brace")
            depth = 0

    if depth != 0:
        errors.append(f"unbalanced braces: net depth {depth} at end of file")

    stripped = content.strip()
    if stripped and not stripped.endswith(("}", ";")):
        errors.append("file does not end with a complete statement ('}' or ';')")

    return errors


# --- Dockerfile.prod -------------------------------------------------------------------------


def test_dockerfile_prod_exists_at_repo_root() -> None:
    assert (REPO_ROOT / "Dockerfile.prod").exists()


def test_dockerfile_prod_matches_docker_dockerfile_behavior() -> None:
    """Sprint 11B must not change how the app container behaves - Dockerfile.prod
    should be the same build (base image, stages, user, entrypoint, healthcheck)
    as Sprint 11A's docker/Dockerfile, just available under this filename."""
    base = _read("docker/Dockerfile")
    prod = _read("Dockerfile.prod")

    for marker in (
        "FROM python:3.13-slim AS builder",
        "FROM python:3.13-slim AS runtime",
        "USER app",
        "EXPOSE 8000",
        "HEALTHCHECK",
        "/health",
        'ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]',
        'CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]',
    ):
        assert marker in base, f"sanity check failed: {marker!r} missing from docker/Dockerfile itself"
        assert marker in prod, f"Dockerfile.prod diverges from docker/Dockerfile: missing {marker!r}"

    # Only the CMD/RUN instructions matter here - the header comments legitimately
    # *mention* "--reload" (to say it's deliberately absent), which would otherwise
    # false-positive a naive substring check.
    instruction_lines = [line for line in prod.splitlines() if line.strip() and not line.strip().startswith("#")]
    assert not any("--reload" in line for line in instruction_lines)


# --- docker-compose.prod.yml ------------------------------------------------------------------


def test_docker_compose_prod_file_exists() -> None:
    assert (REPO_ROOT / "docker-compose.prod.yml").exists()


def test_docker_compose_prod_is_valid_yaml_with_expected_services() -> None:
    import yaml

    with (REPO_ROOT / "docker-compose.prod.yml").open(encoding="utf-8") as f:
        data = yaml.safe_load(f)

    assert set(data["services"].keys()) == {"claude-x-bot", "nginx", "certbot"}


def test_docker_compose_prod_app_builds_from_dockerfile_prod() -> None:
    import yaml

    with (REPO_ROOT / "docker-compose.prod.yml").open(encoding="utf-8") as f:
        data = yaml.safe_load(f)

    build = data["services"]["claude-x-bot"]["build"]
    assert build["dockerfile"] == "Dockerfile.prod"


def test_docker_compose_prod_every_service_restarts_unless_stopped() -> None:
    import yaml

    with (REPO_ROOT / "docker-compose.prod.yml").open(encoding="utf-8") as f:
        data = yaml.safe_load(f)

    for name, service in data["services"].items():
        assert service.get("restart") == "unless-stopped", f"{name} does not restart: unless-stopped"


def test_docker_compose_prod_app_and_nginx_have_healthchecks() -> None:
    import yaml

    with (REPO_ROOT / "docker-compose.prod.yml").open(encoding="utf-8") as f:
        data = yaml.safe_load(f)

    assert "healthcheck" in data["services"]["claude-x-bot"]
    assert "healthcheck" in data["services"]["nginx"]


def test_docker_compose_prod_nginx_publishes_http_and_https_ports() -> None:
    """Host-side port numbers are an operator's own choice (this repo's prod
    compose currently maps 8080/8443, not the bare 80/443) - what matters is
    that nginx's *container-side* 80 and 443 are both published somewhere."""
    import yaml

    with (REPO_ROOT / "docker-compose.prod.yml").open(encoding="utf-8") as f:
        data = yaml.safe_load(f)

    container_ports = {str(mapping).split(":")[-1] for mapping in data["services"]["nginx"]["ports"]}
    assert "80" in container_ports
    assert "443" in container_ports


def test_docker_compose_prod_app_is_not_publicly_exposed_directly() -> None:
    """The app's own port must not be published on all interfaces - Nginx is
    meant to be the sole public entrypoint in this stack."""
    import yaml

    with (REPO_ROOT / "docker-compose.prod.yml").open(encoding="utf-8") as f:
        data = yaml.safe_load(f)

    app_ports = data["services"]["claude-x-bot"].get("ports", [])
    for mapping in app_ports:
        assert str(mapping).startswith("127.0.0.1:"), f"app port published beyond loopback: {mapping!r}"


def test_docker_compose_prod_reuses_sprint_11a_volume_names() -> None:
    """Data must carry over between docker-compose.yml and docker-compose.prod.yml."""
    import yaml

    with (REPO_ROOT / "docker-compose.prod.yml").open(encoding="utf-8") as f:
        prod = yaml.safe_load(f)
    with (REPO_ROOT / "docker-compose.yml").open(encoding="utf-8") as f:
        base = yaml.safe_load(f)

    assert prod["volumes"]["sqlite_data"]["name"] == base["volumes"]["sqlite_data"]["name"]
    assert prod["volumes"]["app_logs"]["name"] == base["volumes"]["app_logs"]["name"]


def test_docker_compose_prod_has_certificate_and_webroot_volumes() -> None:
    import yaml

    with (REPO_ROOT / "docker-compose.prod.yml").open(encoding="utf-8") as f:
        data = yaml.safe_load(f)

    assert "letsencrypt_certs" in data["volumes"]
    assert "certbot_webroot" in data["volumes"]


def test_docker_compose_prod_nginx_depends_on_app_being_healthy() -> None:
    import yaml

    with (REPO_ROOT / "docker-compose.prod.yml").open(encoding="utf-8") as f:
        data = yaml.safe_load(f)

    depends_on = data["services"]["nginx"]["depends_on"]
    assert depends_on["claude-x-bot"]["condition"] == "service_healthy"


def test_docker_compose_prod_does_not_mount_the_docker_socket() -> None:
    """Deliberate: no container in this stack should get host Docker control."""
    content = _read("docker-compose.prod.yml")

    assert "docker.sock" not in content


# --- nginx/nginx.conf --------------------------------------------------------------------------


def test_nginx_main_conf_exists() -> None:
    assert (REPO_ROOT / "nginx" / "nginx.conf").exists()


def test_nginx_main_conf_structural_syntax() -> None:
    content = _read("nginx/nginx.conf")

    errors = _nginx_structural_syntax_errors(content)
    assert errors == [], f"nginx/nginx.conf structural issues: {errors}"


def test_nginx_main_conf_enables_gzip() -> None:
    content = _read("nginx/nginx.conf")

    assert "gzip on;" in content
    assert "gzip_types" in content


def test_nginx_main_conf_includes_conf_d() -> None:
    content = _read("nginx/nginx.conf")

    assert "include /etc/nginx/conf.d/*.conf;" in content


# --- nginx/conf.d/claude-x-bot.conf -----------------------------------------------------------


def test_nginx_site_conf_exists() -> None:
    assert (REPO_ROOT / "nginx" / "conf.d" / "claude-x-bot.conf").exists()


def test_nginx_site_conf_structural_syntax() -> None:
    content = _read("nginx/conf.d/claude-x-bot.conf")

    errors = _nginx_structural_syntax_errors(content)
    assert errors == [], f"nginx/conf.d/claude-x-bot.conf structural issues: {errors}"


def test_nginx_site_conf_proxies_to_the_app_upstream() -> None:
    content = _read("nginx/conf.d/claude-x-bot.conf")

    assert "server claude-x-bot:8000;" in content
    assert "proxy_pass http://claude_x_bot_app;" in content


def test_nginx_site_conf_serves_acme_challenge_and_redirects_to_https() -> None:
    content = _read("nginx/conf.d/claude-x-bot.conf")

    assert ".well-known/acme-challenge/" in content
    assert "return 301 https://$host$request_uri;" in content


def test_nginx_site_conf_references_letsencrypt_certificate_paths() -> None:
    content = _read("nginx/conf.d/claude-x-bot.conf")

    assert "ssl_certificate " in content
    assert "ssl_certificate_key " in content
    assert "/etc/letsencrypt/live/" in content


def test_nginx_site_conf_caches_static_files() -> None:
    content = _read("nginx/conf.d/claude-x-bot.conf")

    assert "location /static/" in content
    assert "expires" in content
    assert "Cache-Control" in content


def _location_block(content: str, location_directive: str) -> str:
    """Extract a single `location ... { ... }` block's body by brace matching."""
    start = content.index(location_directive)
    open_brace = content.index("{", start)
    depth = 1
    i = open_brace + 1
    while depth > 0:
        if content[i] == "{":
            depth += 1
        elif content[i] == "}":
            depth -= 1
        i += 1
    return content[open_brace + 1 : i - 1]


def test_nginx_static_location_repeats_security_headers() -> None:
    """Regression guard for a well-known nginx quirk: a location block that
    sets its own add_header does NOT inherit the server-level ones - only the
    directives set at that exact block are inherited. /static/ sets its own
    Cache-Control, so without repeating them explicitly, static responses
    would silently ship with none of the security headers."""
    content = _read("nginx/conf.d/claude-x-bot.conf")

    static_block = _location_block(content, "location /static/")
    for header in ("Strict-Transport-Security", "X-Frame-Options", "X-Content-Type-Options", "Content-Security-Policy"):
        assert header in static_block, f"/static/ location is missing inherited header: {header}"


def test_nginx_site_conf_sets_required_security_headers() -> None:
    content = _read("nginx/conf.d/claude-x-bot.conf")

    for header in (
        "Strict-Transport-Security",
        "X-Frame-Options",
        "X-Content-Type-Options",
        "Referrer-Policy",
        "Content-Security-Policy",
    ):
        assert header in content, f"missing security header: {header}"


def test_nginx_site_conf_forwards_client_identity_headers_to_the_app() -> None:
    content = _read("nginx/conf.d/claude-x-bot.conf")

    assert "X-Real-IP" in content
    assert "X-Forwarded-For" in content
    assert "X-Forwarded-Proto" in content


# --- .env.production.example (Sprint 11B additions) -------------------------------------------


@pytest.mark.parametrize("field_name", ["DOMAIN_NAME", "CERTBOT_EMAIL"])
def test_env_production_example_documents_https_variables(field_name: str) -> None:
    content = _read(".env.production.example")

    assert f"{field_name}=" in content


def test_env_production_example_still_documents_every_settings_field() -> None:
    """Regression guard: Sprint 11B only adds to this file, Sprint 11A's
    variables (and the app's actual required settings) must still be present."""
    content = _read(".env.production.example")

    for field_name in Settings.model_fields:
        assert f"{field_name}=" in content, f"Sprint 11B dropped a required var: {field_name}"


# --- Documentation -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "doc_path",
    ["docs/DEPLOYMENT.md", "docs/NGINX.md", "docs/HTTPS.md", "docs/BACKUP.md"],
)
def test_sprint_11b_doc_exists(doc_path: str) -> None:
    assert (REPO_ROOT / doc_path).exists()


def test_https_docs_cover_lets_encrypt_and_renewal() -> None:
    content = _read("docs/HTTPS.md")

    assert "Let's Encrypt" in content or "Let’s Encrypt" in content
    assert "certbot renew" in content
    assert "reload" in content.lower()


def test_backup_docs_cover_restore() -> None:
    content = _read("docs/BACKUP.md")

    assert "## Backup" in content
    assert "## Restore" in content


def test_deployment_docs_warn_against_running_both_compose_files_at_once() -> None:
    content = _read("docs/DEPLOYMENT.md")

    assert "docker-compose.yml" in content
    assert "docker-compose.prod.yml" in content
    assert "duplicate" in content.lower() or "twice" in content.lower()


# =============================================================================
# Local development Nginx (HTTP only, no Let's Encrypt certificate required)
# =============================================================================


def test_local_nginx_conf_exists() -> None:
    assert (REPO_ROOT / "nginx" / "local" / "claude-x-bot.local.conf").exists()


def test_local_nginx_conf_structural_syntax() -> None:
    content = _read("nginx/local/claude-x-bot.local.conf")

    errors = _nginx_structural_syntax_errors(content)
    assert errors == [], f"nginx/local/claude-x-bot.local.conf structural issues: {errors}"


def test_local_nginx_conf_has_no_https_server_block() -> None:
    content = _read("nginx/local/claude-x-bot.local.conf")

    assert "listen 443" not in content
    assert "ssl" not in content.lower()


def test_local_nginx_conf_does_not_reference_certificate_files() -> None:
    """The whole point: this file must let nginx start without a Let's Encrypt
    certificate on disk. (The header comment explaining this deliberately
    mentions the filenames in prose, so comments are stripped first - this
    checks for actual directives, not the explanation of their absence.)"""
    active = _strip_nginx_comments(_read("nginx/local/claude-x-bot.local.conf"))

    assert "ssl_certificate" not in active
    assert "fullchain.pem" not in active
    assert "privkey.pem" not in active
    assert "/etc/letsencrypt" not in active


def test_local_nginx_conf_proxies_to_the_app_upstream() -> None:
    content = _read("nginx/local/claude-x-bot.local.conf")

    assert "server claude-x-bot:8000;" in content
    assert "proxy_pass http://claude_x_bot_app;" in content


def test_local_nginx_conf_serves_http_on_port_80() -> None:
    content = _read("nginx/local/claude-x-bot.local.conf")

    assert "listen 80;" in content


def test_local_nginx_conf_caches_static_files() -> None:
    content = _read("nginx/local/claude-x-bot.local.conf")

    assert "location /static/" in content
    assert "expires" in content


def test_local_nginx_conf_static_location_repeats_security_headers() -> None:
    """Same inheritance gotcha as production: a location with its own
    add_header does not inherit the server-level ones."""
    content = _read("nginx/local/claude-x-bot.local.conf")

    static_block = _location_block(content, "location /static/")
    for header in ("X-Frame-Options", "X-Content-Type-Options", "Content-Security-Policy"):
        assert header in static_block, f"local /static/ location is missing inherited header: {header}"


def test_local_nginx_conf_omits_hsts_since_it_never_serves_https() -> None:
    active = _strip_nginx_comments(_read("nginx/local/claude-x-bot.local.conf"))

    assert "Strict-Transport-Security" not in active


# --- docker-compose.local-nginx.yml -------------------------------------------------------------


def test_docker_compose_local_nginx_file_exists() -> None:
    assert (REPO_ROOT / "docker-compose.local-nginx.yml").exists()


def test_docker_compose_local_nginx_is_valid_yaml_with_expected_services() -> None:
    import yaml

    with (REPO_ROOT / "docker-compose.local-nginx.yml").open(encoding="utf-8") as f:
        data = yaml.safe_load(f)

    assert set(data["services"].keys()) == {"claude-x-bot", "nginx"}, "no certbot service expected locally"


def test_docker_compose_local_nginx_mounts_the_local_conf_directory_not_prod() -> None:
    import yaml

    with (REPO_ROOT / "docker-compose.local-nginx.yml").open(encoding="utf-8") as f:
        data = yaml.safe_load(f)

    volumes = data["services"]["nginx"]["volumes"]
    assert any(v.startswith("./nginx/local:") for v in volumes)
    assert not any(v.startswith("./nginx/conf.d:") for v in volumes)


def test_docker_compose_local_nginx_has_no_certificate_volumes() -> None:
    content = _read("docker-compose.local-nginx.yml")

    assert "letsencrypt" not in content.lower()
    assert "certbot" not in content.lower()


def test_docker_compose_local_nginx_every_service_restarts_unless_stopped() -> None:
    import yaml

    with (REPO_ROOT / "docker-compose.local-nginx.yml").open(encoding="utf-8") as f:
        data = yaml.safe_load(f)

    for name, service in data["services"].items():
        assert service.get("restart") == "unless-stopped", f"{name} does not restart: unless-stopped"


def test_docker_compose_local_nginx_app_and_nginx_have_healthchecks() -> None:
    import yaml

    with (REPO_ROOT / "docker-compose.local-nginx.yml").open(encoding="utf-8") as f:
        data = yaml.safe_load(f)

    assert "healthcheck" in data["services"]["claude-x-bot"]
    assert "healthcheck" in data["services"]["nginx"]


def test_docker_compose_local_nginx_only_publishes_http() -> None:
    import yaml

    with (REPO_ROOT / "docker-compose.local-nginx.yml").open(encoding="utf-8") as f:
        data = yaml.safe_load(f)

    nginx_ports = data["services"]["nginx"].get("ports", [])
    assert not any("443" in str(p) for p in nginx_ports)


def test_docker_compose_local_nginx_reuses_shared_data_volume_names() -> None:
    import yaml

    with (REPO_ROOT / "docker-compose.local-nginx.yml").open(encoding="utf-8") as f:
        local = yaml.safe_load(f)
    with (REPO_ROOT / "docker-compose.yml").open(encoding="utf-8") as f:
        base = yaml.safe_load(f)

    assert local["volumes"]["sqlite_data"]["name"] == base["volumes"]["sqlite_data"]["name"]
    assert local["volumes"]["app_logs"]["name"] == base["volumes"]["app_logs"]["name"]


# --- Regression guards: production config must be completely unaffected ------------------------


def test_production_nginx_conf_still_has_https_server_block_unchanged() -> None:
    content = _read("nginx/conf.d/claude-x-bot.conf")

    assert "listen 443 ssl;" in content
    assert "ssl_certificate " in content
    assert "ssl_certificate_key " in content
    assert "fullchain.pem" in content
    assert "privkey.pem" in content


def test_docker_compose_prod_still_mounts_production_conf_d_and_certbot() -> None:
    import yaml

    with (REPO_ROOT / "docker-compose.prod.yml").open(encoding="utf-8") as f:
        data = yaml.safe_load(f)

    assert "certbot" in data["services"]
    volumes = data["services"]["nginx"]["volumes"]
    assert any(v.startswith("./nginx/conf.d:") for v in volumes)
    assert not any(v.startswith("./nginx/local:") for v in volumes)
