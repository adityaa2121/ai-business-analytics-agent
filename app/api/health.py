from fastapi import APIRouter
from sqlalchemy import text

from app.cache import get_cache
from app.config import get_settings
from app.db import get_engine

router = APIRouter(tags=["health"])


@router.get("/health")
def health(check_llm: bool = False):
    s = get_settings()
    db_ok = True
    try:
        with get_engine().connect() as c:
            c.execute(text("SELECT 1"))
    except Exception:
        db_ok = False
    cache = get_cache()
    llm_check = None
    if check_llm and s.llm_enabled:
        import time

        from app.llm import get_chat_model, get_embeddings

        llm_check = {}
        t0 = time.perf_counter()
        try:
            reply = get_chat_model().invoke("Reply with the single word OK.")
            llm_check["chat"] = {"ok": True, "reply": str(reply.content)[:50]}
        except Exception as e:  # noqa: BLE001
            llm_check["chat"] = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:400]}"}
        llm_check["chat"]["ms"] = round((time.perf_counter() - t0) * 1000)
        try:
            v = get_embeddings().embed_query("test")
            llm_check["embeddings"] = {"ok": True, "dim": len(v), "model": get_embeddings().name}
        except Exception as e:  # noqa: BLE001
            llm_check["embeddings"] = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:400]}"}
    return {
        "llm_check": llm_check,
        "status": "ok" if db_ok else "degraded",
        "database": db_ok,
        "cache_backend": cache.backend,
        "cache": cache.healthy(),
        "llm_provider": s.llm_provider if s.llm_enabled else "offline",
        "llm_model": s.llm_model if s.llm_enabled else None,
    }
