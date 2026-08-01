"""Health and liveness endpoints."""

from fastapi import APIRouter

router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> dict[str, str]:
    """Return service health status for load balancers and uptime checks."""
    return {"status": "healthy"}
