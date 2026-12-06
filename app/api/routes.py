"""REST endpoints: agent Q&A, analytics, schema/SQL, knowledge base and sessions."""
from __future__ import annotations

import logging
import re
import uuid

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, Request, UploadFile

from app.agent.graph import build_chart, run_agent
from app.agent.sql_guard import UnsafeSQLError, validate_sql
from app.analytics import monitors
from app.analytics.stats import analyze_dataframe
from app.api.schemas import AskRequest, AskResponse, DocumentIn, SQLRequest
from app.cache import get_cache
from app.config import get_settings
from app.db import df_to_records, get_schema, run_readonly_query
from app.rag import store

log = logging.getLogger(__name__)
router = APIRouter()


def require_api_key(x_api_key: str | None = Header(default=None)):
    expected = get_settings().api_key
    if expected and x_api_key != expected:
        raise HTTPException(status_code=401, detail="Missing or invalid X-API-Key header")


def _cached(key: str, ttl: int, fn):
    cache = get_cache()
    val = cache.get_json(key)
    if val is None:
        val = fn()
        cache.set_json(key, val, ttl=ttl)
    return val


# ----------------------------------------------------------------------------- agent
@router.post("/ask", response_model=AskResponse, tags=["agent"],
             summary="Ask a business question in natural language")
def ask(req: AskRequest, request: Request):
    s, cache = get_settings(), get_cache()
    client = request.client.host if request.client else "anon"
    if cache.hit_rate_limit(f"ask:{client}", s.ask_rate_limit_per_minute):
        raise HTTPException(status_code=429, detail="Too many questions; please wait a minute.")
    session_id = req.session_id or uuid.uuid4().hex[:12]
    history = cache.get_history(session_id)
    # Cache key includes the previous turn, so follow-ups ("what about the West?") aren't answered from cache
    prev = history[-1]["standalone_question"] if history else ""
    engine_id = f"{s.llm_provider}:{s.llm_model}" if s.llm_enabled else "offline"
    key = cache.question_key(req.question, f"{prev}|{engine_id}")
    result = cache.get_json(key) if req.use_cache else None
    cached = result is not None
    if result is None:
        result = run_agent(req.question, history)
        if not result.get("sql_error"):
            cache.set_json(key, result, ttl=s.cache_ttl_seconds)
    cache.append_history(session_id, {
        "question": req.question, "standalone_question": result["standalone_question"],
        "answer": result["answer"], "sql": result.get("sql"),
    })
    return {**result, "session_id": session_id, "cached": cached}


@router.get("/sessions/{session_id}", tags=["agent"], summary="Conversation history for a session")
def get_session(session_id: str):
    return {"session_id": session_id, "turns": get_cache().get_history(session_id)}


@router.delete("/sessions/{session_id}", tags=["agent"], summary="Clear a session")
def clear_session(session_id: str):
    get_cache().clear_history(session_id)
    return {"session_id": session_id, "cleared": True}


# ----------------------------------------------------------------------------- analytics
@router.get("/kpis", tags=["analytics"], summary="KPI snapshot for the latest month with MoM / YoY change")
def kpis():
    return _cached("bi:kpis", 600, monitors.kpi_snapshot)


@router.get("/kpis/monthly", tags=["analytics"], summary="Monthly KPI time series")
def kpis_monthly():
    def load():
        df = monitors.monthly_kpis()
        df["month"] = df["month"].astype(str).str[:7]
        return {"rows": df_to_records(df.round(2).astype(object).where(df.notna(), None))}
    return _cached("bi:kpis:monthly", 600, load)


@router.get("/trends", tags=["analytics"], summary="Growth by region/category and KPI trend directions")
def trends(months: int = Query(6, ge=1, le=12)):
    return _cached(f"bi:trends:{months}", 600, lambda: monitors.trend_scan(months))


@router.get("/anomalies", tags=["analytics"], summary="Detected anomalies with severity and recommended actions")
def anomalies(
    severity: str | None = Query(None, pattern="^(high|medium|low)$"),
    adverse_only: bool = True,
    limit: int = Query(20, ge=1, le=200),
):
    items = _cached("bi:alerts", 3600, monitors.anomaly_scan)
    if adverse_only:
        items = [i for i in items if i["adverse"]]
    if severity:
        items = [i for i in items if i["severity"] == severity]
    return {"count": len(items), "anomalies": items[:limit]}


@router.get("/insights/briefing", tags=["analytics"],
            summary="Executive briefing: headline KPIs, recent risks, growth areas and actions")
def briefing():
    snap = kpis()
    tr = trends(6)
    alerts = [a for a in _cached("bi:alerts", 3600, monitors.anomaly_scan) if a["adverse"]]
    recent = sorted(alerts, key=lambda a: a["period"], reverse=True)[:5]
    growth = [s for s in tr["segments"] if (s["growth_pct"] or 0) > 0][:3]
    decline = [s for s in reversed(tr["segments"]) if (s["growth_pct"] or 0) < 5][:2]
    actions = []
    for a in recent:
        for r in a["recommendations"][:1]:
            actions.append({"action": r, "because": a["headline"], "priority": a["severity"]})
    if growth:
        g = growth[0]
        actions.append({"action": f"Lean into {g['segment']}: increase inventory cover and marketing for the "
                                  f"{g['dimension']} growing fastest.",
                        "because": f"{g['segment']} grew {g['growth_pct']}% vs the prior {tr['window_months']} months",
                        "priority": "medium"})
    if decline:
        d = decline[0]
        actions.append({"action": f"Review {d['segment']}: lowest growth ({d['growth_pct']}%). Cut acquisition spend "
                                  "or reposition.", "because": "Lowest growth over the period", "priority": "low"})
    return {"period": snap["period"], "kpis": snap["kpis"], "recent_risks": recent, "growth_areas": growth,
            "lagging_areas": decline, "actions": actions}


# ----------------------------------------------------------------------------- data
@router.get("/schema", tags=["data"], summary="Tables and columns the agent can query")
def schema():
    return {"tables": get_schema()}


@router.post("/sql", tags=["data"], summary="Run a read-only SQL query (validated by the SQL guard)")
def run_sql(req: SQLRequest):
    try:
        safe = validate_sql(req.sql, get_settings().sql_row_limit)
    except UnsafeSQLError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    try:
        df = run_readonly_query(safe)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(getattr(e, "orig", e)).splitlines()[0]) from e
    out = {"sql": safe, "columns": list(df.columns), "rows": df_to_records(df), "row_count": len(df)}
    if req.analyze:
        out["analysis"] = analyze_dataframe(df)
        out["chart"] = build_chart(df)
    return out


# ----------------------------------------------------------------------------- knowledge base
@router.get("/documents", tags=["knowledge"], summary="List indexed business documents")
def list_documents():
    return {"documents": store.list_documents()}


@router.get("/documents/search", tags=["knowledge"], summary="Semantic search over business documents")
def search_documents(q: str = Query(..., min_length=2), k: int = Query(4, ge=1, le=10)):
    return {"query": q, "results": store.search(q, k)}


def _safe_name(name: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_.-]+", "_", name.strip())[:120]
    return name if name.endswith((".md", ".txt")) else name + ".md"


@router.post("/documents", tags=["knowledge"], dependencies=[Depends(require_api_key)],
             summary="Add or replace a document (JSON body)")
def add_document(doc: DocumentIn):
    name = _safe_name(doc.name)
    n = store.add_document(name, doc.content)
    return {"source": name, "chunks": n}


@router.post("/documents/upload", tags=["knowledge"], dependencies=[Depends(require_api_key)],
             summary="Upload a .md or .txt document")
async def upload_document(file: UploadFile = File(...)):
    if not (file.filename or "").lower().endswith((".md", ".txt")):
        raise HTTPException(status_code=400, detail="Only .md and .txt files are supported")
    raw = await file.read()
    if len(raw) > 500_000:
        raise HTTPException(status_code=413, detail="File too large (max 500 KB)")
    name = _safe_name(file.filename or "upload.md")
    n = store.add_document(name, raw.decode("utf-8", errors="replace"))
    return {"source": name, "chunks": n}


@router.delete("/documents/{source}", tags=["knowledge"], dependencies=[Depends(require_api_key)],
               summary="Delete a document from the index")
def delete_document(source: str):
    n = store.delete_document(source)
    if not n:
        raise HTTPException(status_code=404, detail="Document not found")
    return {"source": source, "deleted_chunks": n}


@router.post("/admin/refresh", tags=["admin"], dependencies=[Depends(require_api_key)],
             summary="Clear analytics caches and re-run anomaly detection")
def refresh():
    cache = get_cache()
    for k in ("bi:kpis", "bi:kpis:monthly", "bi:alerts", *[f"bi:trends:{m}" for m in range(1, 13)]):
        cache.client.delete(k)
    return {"anomalies": len(_cached("bi:alerts", 3600, monitors.anomaly_scan))}

