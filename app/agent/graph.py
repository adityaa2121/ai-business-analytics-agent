"""The LangGraph decision-support agent.

    route ──► retrieve ──► (knowledge|smalltalk) ─────────────────────────────► respond
                  │
                  └──► generate_sql ──► validate ──► execute ──► analyze ──► respond
                            ▲              │            │
                            └──── retry ───┴────────────┘   (up to MAX_SQL_ATTEMPTS)

Every node works with an LLM when one is configured and falls back to deterministic logic otherwise (or when
an LLM call fails), so the graph always returns an answer.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import operator
import time
from functools import lru_cache
from typing import Annotated, Any, Literal, TypedDict

import pandas as pd
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.agent import offline, prompts
from app.agent.sql_guard import UnsafeSQLError, validate_sql
from app.analytics.monitors import anomaly_scan
from app.analytics.stats import analyze_dataframe, category_columns, detect_time_column, numeric_columns
from app.cache import get_cache
from app.config import get_settings
from app.db import df_to_records, get_engine, run_readonly_query, schema_as_text
from app.llm import get_chat_model
from app.rag import store

log = logging.getLogger(__name__)


# --------------------------------------------------------------------------- structured outputs
class RouteOut(BaseModel):
    intent: Literal["data", "knowledge", "hybrid", "smalltalk"]
    standalone_question: str = Field(description="The question rewritten to be self-contained")


class SQLOut(BaseModel):
    sql: str = Field(description="A single PostgreSQL SELECT statement")
    rationale: str = Field(description="One sentence on how the query answers the question")


class Recommendation(BaseModel):
    action: str
    rationale: str
    owner: str = Field(description="Role responsible, e.g. 'West regional manager'")
    metric: str
    target: str
    priority: Literal["high", "medium", "low"]


class AnswerOut(BaseModel):
    answer: str
    key_insights: list[str]
    recommendations: list[Recommendation]
    follow_up_questions: list[str]
    sources: list[str]


# --------------------------------------------------------------------------- state
class AgentState(TypedDict, total=False):
    question: str
    history: list[dict]
    standalone_question: str
    intent: str
    docs: list[dict]
    sql: str
    sql_rationale: str
    sql_error: str | None
    attempts: int
    columns: list[str]
    rows: list[dict]
    analysis: dict
    alerts: list[dict]
    chart: dict | None
    answer: str
    key_insights: list[str]
    recommendations: list[dict]
    follow_up_questions: list[str]
    sources: list[str]
    mode: str
    steps: Annotated[list[dict], operator.add]


# --------------------------------------------------------------------------- helpers
@lru_cache
def data_range() -> tuple[dt.date, dt.date]:
    with get_engine().connect() as c:
        lo, hi = c.execute(text("SELECT min(order_date), max(order_date) FROM orders")).one()
    return lo, hi


def _range_kwargs() -> dict:
    lo, hi = data_range()
    return {"data_start": lo.isoformat(), "data_end": hi.isoformat(), "data_end_month": hi.strftime("%B %Y")}


def _step(node: str, t0: float, **detail) -> list[dict]:
    return [{"node": node, "ms": round((time.perf_counter() - t0) * 1000), **detail}]


def _history_messages(history: list[dict]) -> list:
    msgs = []
    for turn in history[-4:]:
        msgs.append(HumanMessage(turn.get("question", "")))
        msgs.append(AIMessage((turn.get("answer") or "")[:600] + (f"\nSQL: {turn['sql']}" if turn.get("sql") else "")))
    return msgs


def _docs_context(docs: list[dict]) -> str:
    if not docs:
        return "(none)"
    return "\n\n".join(f"[{d['source']}] {d['content']}" for d in docs)


def _relevant_docs(docs: list[dict], min_score: float = 0.12) -> list[dict]:
    return [d for d in docs if d.get("score", 0) >= min_score]


def cached_alerts() -> list[dict]:
    cache = get_cache()
    alerts = cache.get_json("bi:alerts")
    if alerts is None:
        alerts = anomaly_scan()
        cache.set_json("bi:alerts", alerts, ttl=3600)
    return alerts


def build_chart(df: pd.DataFrame) -> dict | None:
    if df.empty or len(df.columns) < 1:
        return None
    tcol = detect_time_column(df)
    nums = numeric_columns(df, exclude=(tcol,) if tcol else ())
    cats = category_columns(df, exclude=(tcol,) if tcol else ())
    if not nums:
        return None
    if len(df) == 1 and not tcol and not cats:
        return {"type": "kpi", "values": {m: df[m].iloc[0] for m in nums}}
    if tcol:
        d = df.copy()
        d[tcol] = d[tcol].astype(str).str[:10]
        metric = nums[0]
        if cats and d[cats[0]].nunique() <= 10:
            pv = d.pivot_table(index=tcol, columns=cats[0], values=metric, aggfunc="sum").sort_index()
            series = [{"name": str(c), "data": [None if pd.isna(v) else float(v) for v in pv[c]]} for c in pv.columns]
            return {"type": "line", "x": tcol, "y": metric, "labels": list(pv.index), "series": series}
        d = d.sort_values(tcol)
        return {"type": "line", "x": tcol, "y": metric, "labels": d[tcol].tolist(),
                "series": [{"name": m, "data": pd.to_numeric(d[m]).astype(float).tolist()} for m in nums[:2]]}
    if cats:
        c, metric = cats[0], nums[0]
        d = df.head(25)
        if len(cats) > 1 and d[cats[1]].nunique() <= 8:
            pv = d.pivot_table(index=c, columns=cats[1], values=metric, aggfunc="sum")
            series = [{"name": str(k), "data": [None if pd.isna(v) else float(v) for v in pv[k]]} for k in pv.columns]
            return {"type": "bar", "x": c, "y": metric, "labels": [str(i) for i in pv.index], "series": series}
        return {"type": "bar", "x": c, "y": metric, "labels": d[c].astype(str).tolist(),
                "series": [{"name": metric, "data": pd.to_numeric(d[metric]).astype(float).tolist()}]}
    return None


def _llm():
    return get_chat_model()


def _err(e: Exception) -> str:
    return f"{type(e).__name__}: {str(e).splitlines()[0][:300]}" if str(e) else type(e).__name__


# --------------------------------------------------------------------------- nodes
def route(state: AgentState) -> dict:
    t0 = time.perf_counter()
    q = state["question"]
    llm = _llm()
    if llm is not None:
        try:
            out: RouteOut = llm.with_structured_output(RouteOut).invoke(
                [SystemMessage(prompts.ROUTER_SYSTEM.format(**_range_kwargs())),
                 *_history_messages(state.get("history", [])), HumanMessage(q)])
            return {"intent": out.intent, "standalone_question": out.standalone_question or q, "mode": "llm",
                    "steps": _step("route", t0, intent=out.intent, rewritten=out.standalone_question)}
        except Exception as e:  # noqa: BLE001
            log.warning("router LLM failed: %s", e)
            llm_error = _err(e)
    else:
        llm_error = None
    standalone = offline.merge_follow_up(q, state.get("history", []))
    intent = offline.classify_intent(standalone)
    extra = {"llm_error": llm_error} if llm_error else {}
    return {"intent": intent, "standalone_question": standalone,
            "mode": "offline" if llm is None else "llm-fallback",
            "steps": _step("route", t0, intent=intent, engine="rules", rewritten=standalone, **extra)}


def retrieve(state: AgentState) -> dict:
    t0 = time.perf_counter()
    if state["intent"] == "smalltalk":
        return {"docs": [], "steps": _step("retrieve", t0, skipped=True)}
    try:
        docs = store.search(state["standalone_question"], k=get_settings().rag_top_k)
    except Exception as e:  # noqa: BLE001
        log.warning("retrieval failed: %s", e)
        docs = []
    return {"docs": docs, "steps": _step("retrieve", t0, hits=[f"{d['source']} ({d['score']})" for d in docs])}


def generate_sql(state: AgentState) -> dict:
    t0 = time.perf_counter()
    attempts = state.get("attempts", 0) + 1
    q = state["standalone_question"]
    llm = _llm() if state.get("mode") == "llm" else None
    sql_llm_error = None
    if llm is not None:
        try:
            msgs = [SystemMessage(prompts.SQL_SYSTEM.format(schema=schema_as_text(),
                                                            context=_docs_context(_relevant_docs(state["docs"])),
                                                            **_range_kwargs())),
                    *_history_messages(state.get("history", [])), HumanMessage(q)]
            if state.get("sql_error"):
                msgs.append(HumanMessage(prompts.SQL_RETRY.format(sql=state.get("sql"), error=state["sql_error"])))
            out: SQLOut = llm.with_structured_output(SQLOut).invoke(msgs)
            return {"sql": out.sql, "sql_rationale": out.rationale, "attempts": attempts, "sql_error": None,
                    "steps": _step("generate_sql", t0, attempt=attempts, engine="llm")}
        except Exception as e:  # noqa: BLE001
            log.warning("SQL LLM failed: %s", e)
            sql_llm_error = _err(e)
    sql, pq = offline.question_to_sql(q, data_range()[1])
    rationale = f"Computed {offline.METRICS[pq.metric][2]}" + (f" by {', '.join(pq.dims)}" if pq.dims else "") + (
        f" for {'; '.join(pq.filter_desc)}" if pq.filter_desc else "")
    # offline SQL is deterministic: don't retry it more than once
    return {"sql": sql, "sql_rationale": rationale, "attempts": max(attempts, get_settings().max_sql_attempts),
            "sql_error": None, "steps": _step("generate_sql", t0, attempt=attempts, engine="rules",
                                              **({"llm_error": sql_llm_error} if sql_llm_error else {}))}


def validate(state: AgentState) -> dict:
    t0 = time.perf_counter()
    try:
        safe = validate_sql(state["sql"], get_settings().sql_row_limit)
        return {"sql": safe, "sql_error": None, "steps": _step("validate", t0, ok=True)}
    except UnsafeSQLError as e:
        return {"sql_error": f"Rejected by SQL guard: {e}", "steps": _step("validate", t0, ok=False, error=str(e))}


def execute(state: AgentState) -> dict:
    t0 = time.perf_counter()
    try:
        df = run_readonly_query(state["sql"])
    except Exception as e:  # noqa: BLE001
        msg = str(getattr(e, "orig", e)).splitlines()[0][:300]
        return {"sql_error": f"Database error: {msg}", "steps": _step("execute", t0, ok=False, error=msg)}
    return {"columns": list(df.columns), "rows": df_to_records(df), "sql_error": None,
            "steps": _step("execute", t0, ok=True, rows=len(df))}


def analyze(state: AgentState) -> dict:
    t0 = time.perf_counter()
    df = pd.DataFrame(state.get("rows", []), columns=state.get("columns", []))
    analysis = analyze_dataframe(df)
    chart = build_chart(df)
    # Attach monitoring alerts that mention the same segments/metrics as the question or result
    words = state["standalone_question"].lower()
    values = {str(v).lower() for r in state.get("rows", [])[:100] for v in r.values() if isinstance(v, str)}
    metric_words = {"revenue": ["revenue", "sales", "perform"], "return_rate_pct": ["return"],
                    "cost_per_lead": ["lead", "marketing", "spend", "campaign", "cpl"],
                    "avg_resolution_hours": ["resolution", "support", "ticket"], "tickets": ["ticket", "support"]}
    alerts = []
    try:
        for a in cached_alerts():
            if not a["adverse"]:
                continue
            seg_hit = a["segment"].lower() in words or a["segment"].lower() in values
            met_hit = any(w in words for w in metric_words.get(a["metric"], []))
            if (seg_hit and met_hit) or (met_hit and a["severity"] == "high" and a["period"] in words):
                alerts.append(a)
    except Exception as e:  # noqa: BLE001
        log.warning("alert lookup failed: %s", e)
    return {"analysis": analysis, "chart": chart, "alerts": alerts[:4],
            "steps": _step("analyze", t0, trends=len(analysis["trends"]), anomalies=len(analysis["anomalies"]),
                           alerts=len(alerts))}


def respond(state: AgentState) -> dict:
    t0 = time.perf_counter()
    llm = _llm()
    intent = state.get("intent", "data")
    docs = _relevant_docs(state.get("docs", []))
    if llm is not None and state.get("mode") == "llm":
        try:
            if intent in ("knowledge", "smalltalk") or not state.get("rows") and state.get("sql_error"):
                user = prompts.KNOWLEDGE_USER.format(question=state["standalone_question"],
                                                     context=_docs_context(docs))
                if state.get("sql_error"):
                    user += f"\n\nNote: the data query failed ({state['sql_error']}). Say so briefly."
            else:
                rows = state.get("rows", [])
                user = prompts.ANSWER_USER.format(
                    question=state["standalone_question"], sql=state.get("sql", ""), row_count=len(rows),
                    shown=min(len(rows), 60), table=pd.DataFrame(rows[:60]).to_csv(index=False),
                    analysis=json.dumps(state.get("analysis", {}), default=str)[:6000],
                    alerts=json.dumps([{k: a[k] for k in ("headline", "severity", "recommendations")}
                                       for a in state.get("alerts", [])]) or "[]",
                    context=_docs_context(docs))
            out: AnswerOut = llm.with_structured_output(AnswerOut).invoke(
                [SystemMessage(prompts.ANSWER_SYSTEM), HumanMessage(user)])
            return {"answer": out.answer, "key_insights": out.key_insights,
                    "recommendations": [r.model_dump() for r in out.recommendations],
                    "follow_up_questions": out.follow_up_questions, "sources": out.sources,
                    "steps": _step("respond", t0, engine="llm")}
        except Exception as e:  # noqa: BLE001
            log.warning("answer LLM failed: %s", e)
            return {**offline_answer(state, docs), "steps": _step("respond", t0, engine="templates",
                                                                   llm_error=_err(e))}
    return {**offline_answer(state, docs), "steps": _step("respond", t0, engine="templates")}


# --------------------------------------------------------------------------- offline narration
OWNERS = {"revenue": "Regional sales manager", "return_rate_pct": "Category manager",
          "cost_per_lead": "Marketing lead", "avg_resolution_hours": "Head of customer support",
          "tickets": "Head of customer support"}


def _fmt(v: Any) -> str:
    if isinstance(v, (int, float)):
        if abs(v) >= 1000:
            return f"{v:,.0f}"
        return f"{v:,.2f}".rstrip("0").rstrip(".")
    return str(v)


def offline_answer(state: AgentState, docs: list[dict]) -> dict:
    intent = state.get("intent")
    sources = sorted({d["source"] for d in docs})
    if intent == "smalltalk":
        return {"answer": "Hi! Ask me about revenue, orders, margins, returns, marketing efficiency or support "
                          "performance, e.g. *\"Show monthly revenue by region for 2026\"*.",
                "key_insights": [], "recommendations": [], "sources": [],
                "follow_up_questions": ["Which region grew fastest in the last 6 months?",
                                        "Are there any anomalies I should know about?"]}
    if intent == "knowledge" or (not state.get("rows") and not state.get("sql")):
        if not docs:
            return {"answer": "I couldn't find this in the company documents.", "key_insights": [],
                    "recommendations": [], "follow_up_questions": [], "sources": []}
        best = docs[0]
        return {"answer": f"From **{best['source']}**:\n\n{best['content']}",
                "key_insights": [d["content"].split("\n")[0] for d in docs[1:3]], "recommendations": [],
                "follow_up_questions": ["How are we performing against these targets this month?"],
                "sources": sources}

    rows, analysis = state.get("rows", []), state.get("analysis", {})
    if state.get("sql_error") and not rows:
        return {"answer": f"I couldn't run a query for that question ({state['sql_error']}). Try rephrasing "
                          "with a metric and a breakdown, e.g. *revenue by region in 2026*.",
                "key_insights": [], "recommendations": [], "follow_up_questions": [], "sources": sources}
    insights: list[str] = []
    cols = state.get("columns", [])
    metric = (analysis.get("metric_columns") or cols[-1:] or ["value"])[0]
    label = metric.replace("_", " ")
    if not rows:
        answer = "The query returned no rows for that question."
    elif len(rows) == 1 and len(cols) <= 2:
        answer = f"**{label.capitalize()}**: {_fmt(rows[0][metric])}" + (
            f" ({state.get('sql_rationale', '').split(' for ')[-1]})" if " for " in state.get("sql_rationale", "")
            else "") + "."
    elif analysis.get("trends"):
        parts = []
        for tr in analysis["trends"][:4]:
            s = (f"**{tr['series'].replace('_', ' ')}** moved from {_fmt(tr['start']['value'])} ({tr['start']['label']})"
                 f" to {_fmt(tr['end']['value'])} ({tr['end']['label']})")
            if tr.get("total_change_pct") is not None:
                s += f", {tr['total_change_pct']:+.1f}%"
            s += f"; overall trend is {tr['direction']}"
            parts.append(s)
            insights.append(f"{tr['series']}: peak {_fmt(tr['peak']['value'])} in {tr['peak']['label']}, "
                            f"low {_fmt(tr['trough']['value'])} in {tr['trough']['label']}.")
        answer = ". ".join(parts) + "."
    elif analysis.get("top_contributors"):
        top = analysis["top_contributors"]
        additive = not any(k in metric for k in ("pct", "rate", "avg", "cost_per", "ctr", "csat", "aov", "average"))
        answer = (f"**{top[0]['label']}** leads on {label} with {_fmt(top[0]['value'])}"
                  + (f" ({top[0]['share_pct']}% of the total shown)" if additive and top[0].get("share_pct") else "")
                  + (f", followed by {top[1]['label']} ({_fmt(top[1]['value'])})" if len(top) > 1 else "") + ".")
        last = rows[-1]
        cat_col = analysis.get("category_columns", [cols[0]])[0]
        insights.append(f"Lowest in the result: {last.get(cat_col)} with {_fmt(last.get(metric))}.")
    else:
        answer = f"Here are the results ({len(rows)} rows)."
    for a in analysis.get("anomalies", [])[:3]:
        insights.append(f"Anomaly: {a['series']} {a['direction']} in {a['label']} — {_fmt(a['value'])} vs "
                        f"expected ~{_fmt(a['expected'])}" + (f" ({a['deviation_pct']:+.0f}%)"
                                                              if a.get('deviation_pct') is not None else "") + ".")
    recs = []
    for a in state.get("alerts", []):
        insights.append(a["headline"] + ".")
        for r in a["recommendations"][:2]:
            recs.append({"action": r, "rationale": a["headline"], "owner": OWNERS.get(a["metric"], "Operations"),
                         "metric": a["metric"], "target": f"back to ~{_fmt(a['expected'])}",
                         "priority": a["severity"]})
    for d in docs[:2]:
        if "incident" in d["source"] and state.get("alerts"):
            insights.append(f"Context from {d['source']}: " + d["content"].split("\n", 1)[-1][:280].replace("**", "").strip() + "…")
            break
    if intent == "hybrid" and docs and not state.get("alerts"):
        insights.append(f"Company context ({docs[0]['source']}): " + docs[0]["content"].split("\n", 1)[-1][:280].replace("**", "")
                        .strip() + "…")
    follow = ["Break this down by region", "Show the monthly trend for the last 12 months",
              "What should we do about the biggest anomaly?"]
    return {"answer": answer, "key_insights": insights[:6], "recommendations": recs[:4],
            "follow_up_questions": follow, "sources": sources}


# --------------------------------------------------------------------------- edges
def after_retrieve(state: AgentState) -> str:
    return "respond" if state["intent"] in ("knowledge", "smalltalk") else "generate_sql"


def after_check(state: AgentState) -> str:
    if state.get("sql_error"):
        return "generate_sql" if state.get("attempts", 0) < get_settings().max_sql_attempts else "respond"
    return "next"


@lru_cache
def build_graph():
    g = StateGraph(AgentState)
    for name, fn in [("route", route), ("retrieve", retrieve), ("generate_sql", generate_sql),
                     ("validate", validate), ("execute", execute), ("analyze", analyze), ("respond", respond)]:
        g.add_node(name, fn)
    g.add_edge(START, "route")
    g.add_edge("route", "retrieve")
    g.add_conditional_edges("retrieve", after_retrieve, {"respond": "respond", "generate_sql": "generate_sql"})
    g.add_edge("generate_sql", "validate")
    g.add_conditional_edges("validate", after_check,
                            {"generate_sql": "generate_sql", "respond": "respond", "next": "execute"})
    g.add_conditional_edges("execute", after_check,
                            {"generate_sql": "generate_sql", "respond": "respond", "next": "analyze"})
    g.add_edge("analyze", "respond")
    g.add_edge("respond", END)
    return g.compile()


def run_agent(question: str, history: list[dict] | None = None) -> dict:
    t0 = time.perf_counter()
    state = build_graph().invoke({"question": question, "history": history or [], "attempts": 0, "steps": []})
    return {
        "question": question,
        "standalone_question": state.get("standalone_question", question),
        "intent": state.get("intent"),
        "mode": state.get("mode"),
        "answer": state.get("answer", ""),
        "key_insights": state.get("key_insights", []),
        "recommendations": state.get("recommendations", []),
        "follow_up_questions": state.get("follow_up_questions", []),
        "sql": state.get("sql") if state.get("intent") not in ("knowledge", "smalltalk") else None,
        "sql_rationale": state.get("sql_rationale"),
        "sql_error": state.get("sql_error"),
        "columns": state.get("columns", []),
        "rows": state.get("rows", []),
        "chart": state.get("chart"),
        "analysis": state.get("analysis"),
        "alerts": state.get("alerts", []),
        "sources": state.get("sources", []),
        "retrieved": [{"source": d["source"], "score": d["score"], "excerpt": d["content"][:300]}
                      for d in state.get("docs", [])],
        "trace": state.get("steps", []),
        "latency_ms": round((time.perf_counter() - t0) * 1000),
    }
