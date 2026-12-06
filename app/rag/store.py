"""pgvector-backed document store for retrieval-augmented generation."""
from __future__ import annotations

import logging
import re
from pathlib import Path

from sqlalchemy import text

from app.db import get_engine
from app.llm import get_embeddings

log = logging.getLogger(__name__)

DOCS_DIR = Path(__file__).resolve().parents[2] / "data" / "docs"

DDL = """
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS doc_chunks (
    id              BIGSERIAL PRIMARY KEY,
    source          TEXT NOT NULL,
    title           TEXT NOT NULL,
    chunk_index     INTEGER NOT NULL,
    content         TEXT NOT NULL,
    embedding_model TEXT NOT NULL,
    embedding       vector NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_doc_chunks_model ON doc_chunks(embedding_model);
"""


def init_store() -> None:
    with get_engine().begin() as conn:
        for stmt in DDL.split(";"):
            if stmt.strip():
                conn.execute(text(stmt))


def chunk_markdown(doc: str, max_chars: int = 900, overlap: int = 150) -> list[tuple[str, str]]:
    """Split by headings, then pack paragraphs into ~max_chars chunks. Returns (section_title, text)."""
    sections: list[tuple[str, str]] = []
    title = ""
    buf: list[str] = []
    for line in doc.splitlines():
        if re.match(r"^#{1,3} ", line):
            if buf:
                sections.append((title, "\n".join(buf).strip()))
            title, buf = line.lstrip("# ").strip(), []
        else:
            buf.append(line)
    if buf:
        sections.append((title, "\n".join(buf).strip()))

    chunks: list[tuple[str, str]] = []
    for sec_title, body in sections:
        if not body:
            continue
        paras = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
        cur = ""
        for p in paras:
            if cur and len(cur) + len(p) > max_chars:
                chunks.append((sec_title, cur))
                cur = cur[-overlap:] + "\n" + p
            else:
                cur = f"{cur}\n\n{p}" if cur else p
        if cur:
            chunks.append((sec_title, cur))
    return chunks


def add_document(source: str, content: str) -> int:
    emb = get_embeddings()
    doc_title = next((ln.lstrip("# ").strip() for ln in content.splitlines() if ln.startswith("# ")), source)
    chunks = chunk_markdown(content)
    if not chunks:
        return 0
    texts = [f"{doc_title} – {t}\n{c}" if t and t != doc_title else f"{doc_title}\n{c}" for t, c in chunks]
    vectors = emb.embed_documents(texts)
    with get_engine().begin() as conn:
        conn.execute(text("DELETE FROM doc_chunks WHERE source = :s AND embedding_model = :m"),
                     {"s": source, "m": emb.name})
        for i, (t, v) in enumerate(zip(texts, vectors)):
            conn.execute(
                text("INSERT INTO doc_chunks (source, title, chunk_index, content, embedding_model, embedding) "
                     "VALUES (:s, :t, :i, :c, :m, CAST(:e AS vector))"),
                {"s": source, "t": doc_title, "i": i, "c": t, "m": emb.name, "e": str(list(v))},
            )
    return len(texts)


def ingest_directory(path: Path = DOCS_DIR, only_if_empty: bool = True) -> dict:
    init_store()
    emb = get_embeddings()
    if only_if_empty:
        with get_engine().connect() as conn:
            n = conn.execute(text("SELECT count(*) FROM doc_chunks WHERE embedding_model = :m"),
                             {"m": emb.name}).scalar()
        if n:
            return {"ingested": 0, "existing_chunks": n, "embedding_model": emb.name}
    total = 0
    for f in sorted(path.glob("*.md")):
        total += add_document(f.name, f.read_text(encoding="utf-8"))
    log.info("Ingested %d chunks with %s", total, emb.name)
    return {"ingested": total, "embedding_model": emb.name}


def search(query: str, k: int = 4) -> list[dict]:
    emb = get_embeddings()
    qv = emb.embed_query(query)
    with get_engine().connect() as conn:
        rows = conn.execute(
            text("SELECT source, title, content, 1 - (embedding <=> CAST(:q AS vector)) AS score "
                 "FROM doc_chunks WHERE embedding_model = :m ORDER BY embedding <=> CAST(:q AS vector) LIMIT :k"),
            {"q": str(list(qv)), "m": emb.name, "k": k},
        ).mappings().all()
    return [dict(r) | {"score": round(float(r["score"]), 4)} for r in rows]


def list_documents() -> list[dict]:
    emb = get_embeddings()
    with get_engine().connect() as conn:
        rows = conn.execute(
            text("SELECT source, min(title) AS title, count(*) AS chunks, max(created_at) AS updated_at "
                 "FROM doc_chunks WHERE embedding_model = :m GROUP BY source ORDER BY source"),
            {"m": emb.name},
        ).mappings().all()
    return [dict(r) | {"updated_at": r["updated_at"].isoformat()} for r in rows]


def delete_document(source: str) -> int:
    with get_engine().begin() as conn:
        return conn.execute(text("DELETE FROM doc_chunks WHERE source = :s"), {"s": source}).rowcount
