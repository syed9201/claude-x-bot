"""Configuration inspection endpoint."""

from fastapi import APIRouter

from app.core.config import settings

router = APIRouter(tags=["config"])


@router.get("/config")
async def get_config() -> dict[str, str | bool]:
    """Expose non-sensitive application configuration."""
    return {"app_name": settings.APP_NAME, "debug": settings.DEBUG}
