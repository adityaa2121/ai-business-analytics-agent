"""Redis-backed cache and conversation state, with an in-memory fallback.

The fallback keeps the app usable on a PaaS free tier without Redis, and in tests.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any

import redis

from app.config import get_settings

log = logging.getLogger(__name__)


class _MemoryStore:
    def __init__(self) -> None:
        self._data: dict[str, tuple[float, Any]] = {}

    def get(self, key: str):
        item = self._data.get(key)
        if not item:
            return None
        exp, val = item
        if exp and exp < time.time():
            self._data.pop(key, None)
            return None
        return val

    def set(self, key: str, value: str, ex: int | None = None):
        self._data[key] = (time.time() + ex if ex else 0, value)

    def delete(self, key: str):
        self._data.pop(key, None)

    def ping(self):
        return True


class Cache:
    def __init__(self) -> None:
        s = get_settings()
        self.backend = "memory"
        self.client: Any = _MemoryStore()
        try:
            client = redis.Redis.from_url(s.redis_url, decode_responses=True, socket_connect_timeout=2)
            client.ping()
            self.client = client
            self.backend = "redis"
        except Exception as exc:  # pragma: no cover - depends on environment
            log.warning("Redis unavailable (%s); using in-memory cache", exc)

    # ---- generic JSON helpers -------------------------------------------------
    def get_json(self, key: str):
        raw = self.client.get(key)
        return json.loads(raw) if raw else None

    def set_json(self, key: str, value: Any, ttl: int | None = None):
        self.client.set(key, json.dumps(value, default=str), ex=ttl)

    def healthy(self) -> bool:
        try:
            return bool(self.client.ping())
        except Exception:
            return False

    def hit_rate_limit(self, key: str, limit: int, window_s: int = 60) -> bool:
        """Fixed-window counter. Returns True when the caller is over the limit."""
        k = f"bi:rl:{key}:{int(time.time() // window_s)}"
        try:
            if isinstance(self.client, _MemoryStore):
                n = int(self.client.get(k) or 0) + 1
                self.client.set(k, str(n), ex=window_s)
            else:
                n = self.client.incr(k)
                if n == 1:
                    self.client.expire(k, window_s)
        except Exception:
            return False
        return n > limit

    # ---- answer cache ---------------------------------------------------------
    @staticmethod
    def question_key(question: str, context: str = "") -> str:
        norm = " ".join(question.lower().split())
        h = hashlib.sha256(f"{norm}|{context}".encode()).hexdigest()[:24]
        return f"bi:answer:{h}"

    # ---- conversation sessions -----------------------------------------------
    def get_history(self, session_id: str) -> list[dict]:
        return self.get_json(f"bi:session:{session_id}") or []

    def append_history(self, session_id: str, turn: dict, max_turns: int = 10):
        hist = self.get_history(session_id)
        hist.append(turn)
        self.set_json(f"bi:session:{session_id}", hist[-max_turns:], ttl=get_settings().session_ttl_seconds)

    def clear_history(self, session_id: str):
        self.client.delete(f"bi:session:{session_id}")


_cache: Cache | None = None


def get_cache() -> Cache:
    global _cache
    if _cache is None:
        _cache = Cache()
    return _cache
