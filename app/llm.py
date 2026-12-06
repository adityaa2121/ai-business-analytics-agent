"""LLM and embedding factories.

Gemini is the default provider. OpenAI and Anthropic are supported by changing LLM_PROVIDER. When no API key is
configured the app runs in "offline" mode: rule-based NL-to-SQL and template explanations, plus local hashing
embeddings, so the demo still works end to end.
"""
from __future__ import annotations

import hashlib
import logging
import math
import re
from functools import lru_cache

from app.config import get_settings

log = logging.getLogger(__name__)


@lru_cache
def get_chat_model():
    """Return a LangChain chat model, or None in offline mode."""
    s = get_settings()
    if not s.llm_enabled:
        return None
    provider = s.llm_provider.lower()
    if provider == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(
            model=s.llm_model, temperature=s.llm_temperature, google_api_key=s.google_api_key,
            max_retries=s.llm_max_retries, timeout=s.llm_timeout_s,
        )
    if provider == "openai":
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(model=s.llm_model, temperature=s.llm_temperature, api_key=s.openai_api_key,
                          timeout=s.llm_timeout_s, max_retries=s.llm_max_retries)
    if provider == "anthropic":
        from langchain_anthropic import ChatAnthropic

        return ChatAnthropic(model=s.llm_model, temperature=s.llm_temperature, api_key=s.anthropic_api_key,
                             timeout=s.llm_timeout_s, max_retries=s.llm_max_retries)
    raise ValueError(f"Unknown LLM_PROVIDER {provider}")


# ---------------------------------------------------------------------------- embeddings
_TOKEN = re.compile(r"[a-z0-9]+")
_STOP = set("a an the of to in on for and or is are was were be by with what why how which who when did does do our we "
            "at as it its this that from than should".split())


class HashingEmbeddings:
    """Dependency-free fallback: signed feature hashing of unigrams and bigrams, L2-normalised."""

    name = "local-hashing-v1"

    def __init__(self, dim: int) -> None:
        self.dim = dim

    def _embed(self, text: str) -> list[float]:
        toks = [t for t in _TOKEN.findall(text.lower()) if t not in _STOP]
        feats = toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:])]
        vec = [0.0] * self.dim
        for f in feats:
            h = int(hashlib.md5(f.encode()).hexdigest(), 16)
            vec[h % self.dim] += 1.0 if (h >> 64) & 1 else -1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


class GeminiEmbeddings:
    def __init__(self, model: str, dim: int, api_key: str) -> None:
        from langchain_google_genai import GoogleGenerativeAIEmbeddings

        self.name = f"{model}:{dim}"
        self.dim = dim
        self._emb = GoogleGenerativeAIEmbeddings(model=model, google_api_key=api_key)

    @staticmethod
    def _norm(v: list[float]) -> list[float]:
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        out = self._emb.embed_documents(texts, task_type="RETRIEVAL_DOCUMENT", output_dimensionality=self.dim)
        return [self._norm(v) for v in out]

    def embed_query(self, text: str) -> list[float]:
        return self._norm(self._emb.embed_query(text, task_type="RETRIEVAL_QUERY", output_dimensionality=self.dim))


@lru_cache
def get_embeddings():
    s = get_settings()
    if s.llm_provider.lower() == "gemini" and s.google_api_key:
        return GeminiEmbeddings(s.embedding_model, s.embedding_dim, s.google_api_key)
    if s.llm_provider.lower() == "openai" and s.openai_api_key:
        from langchain_openai import OpenAIEmbeddings

        emb = OpenAIEmbeddings(model="text-embedding-3-small", dimensions=s.embedding_dim, api_key=s.openai_api_key)
        emb.name = f"text-embedding-3-small:{s.embedding_dim}"  # type: ignore[attr-defined]
        return emb
    return HashingEmbeddings(s.embedding_dim)
