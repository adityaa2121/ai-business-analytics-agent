"""FastAPI entry point."""
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api import health, routes
from app.config import get_settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")
settings = get_settings()
DASHBOARD = Path(__file__).resolve().parents[1] / "dashboard"


@asynccontextmanager
async def lifespan(_: FastAPI):
    if settings.seed_on_startup:
        try:
            from app.rag.store import ingest_directory
            from app.seed import seed

            log.info("Startup seed: %s", seed())
            log.info("Startup doc ingest: %s", ingest_directory(only_if_empty=True))
        except Exception:  # keep serving even if the DB isn't ready; /health will report it
            log.exception("Startup initialisation failed")
    yield


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description=(
        "Ask business questions in natural language. A LangGraph agent converts them to safe SQL, analyses "
        "the results for trends and anomalies, retrieves company knowledge (RAG) and returns explanations and "
        "decision-oriented recommendations."
    ),
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.cors_origins.split(",")],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(health.router, prefix="/api/v1")
app.include_router(routes.router, prefix="/api/v1")

if DASHBOARD.exists():
    app.mount("/static", StaticFiles(directory=DASHBOARD), name="static")

    @app.get("/", include_in_schema=False)
    def dashboard():
        return FileResponse(DASHBOARD / "index.html")
