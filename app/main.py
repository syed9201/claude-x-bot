"""FastAPI application entrypoint for Claude X Bot."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api.router import api_router
from app.core.config import settings
from app.core.logger import configure_logging, logger
from app.db.database import SessionLocal, init_db
from app.db.seed_football import seed_keywords, seed_monitored_accounts
from app.models import Base  # noqa: F401  (registers ORM models on Base.metadata)
from app.scheduler.scheduler import shutdown_scheduler, start_scheduler
from app.services.token_manager import seed_initial_token_from_settings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Run startup and shutdown routines around the application's lifetime."""
    configure_logging()
    logger.info(f"Starting {settings.APP_NAME} v{settings.APP_VERSION} ({settings.ENVIRONMENT})")
    init_db()

    db = SessionLocal()
    try:
        seed_initial_token_from_settings(db)
        seed_monitored_accounts(db)
        seed_keywords(db)
    finally:
        db.close()

    start_scheduler()
    yield
    shutdown_scheduler()
    logger.info(f"Shutting down {settings.APP_NAME}")


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    debug=settings.DEBUG,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router)

STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def root() -> dict[str, str]:
    """Return basic service identification."""
    return {"status": "running", "project": "Claude X Bot"}
