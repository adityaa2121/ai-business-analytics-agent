from fastapi import APIRouter
from sqlalchemy import text

from app.cache import get_cache
from app.config import get_settings
from app.db import get_engine

router = APIRouter(tags=["health"])


@router.get("/health")
def health():
    s = get_settings()
    db_ok = True
    try:
        with get_engine().connect() as c:
            c.execute(text("SELECT 1"))
    except Exception:
        db_ok = False
    cache = get_cache()
    return {
        "status": "ok" if db_ok else "degraded",
        "database": db_ok,
        "cache_backend": cache.backend,
        "cache": cache.healthy(),
        "llm_provider": s.llm_provider if s.llm_enabled else "offline",
        "llm_model": s.llm_model if s.llm_enabled else None,
    }
