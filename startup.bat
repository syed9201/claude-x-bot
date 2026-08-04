@echo off
setlocal

cd /d "%~dp0"

if not exist ".env" (
    echo Missing .env file.
    echo Copy .env.production.example to .env and fill in your credentials first:
    echo   copy .env.production.example .env
    exit /b 1
)

echo Starting Claude X Bot via Docker Compose...
docker compose up -d --build
if errorlevel 1 (
    echo Docker Compose failed to start. See the output above.
    exit /b 1
)

echo.
echo Claude X Bot is starting.
echo   Status:    docker compose ps
echo   Logs:      docker compose logs -f claude-x-bot
echo   Dashboard: http://localhost:8000/dashboard
echo   Health:    http://localhost:8000/health

endlocal
