import os

import pytest

# Tests always run the deterministic offline engine, never a paid/free LLM.
os.environ["LLM_PROVIDER"] = "offline"
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://bi:bi@localhost:5432/bi")


def _db_available() -> bool:
    try:
        from sqlalchemy import text

        from app.db import get_engine

        with get_engine().connect() as c:
            c.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


requires_db = pytest.mark.skipif(not _db_available(), reason="PostgreSQL not available")


@pytest.fixture(scope="session")
def client():
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        yield c
