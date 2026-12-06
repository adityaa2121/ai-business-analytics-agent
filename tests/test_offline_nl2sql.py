import datetime as dt

import pytest

from app.agent.offline import classify_intent, parse, question_to_sql
from app.agent.sql_guard import validate_sql

END = dt.date(2026, 11, 30)


@pytest.mark.parametrize("q,metric,dims", [
    ("What was total revenue by region in 2026?", "revenue", ["region"]),
    ("Which marketing channel has the highest cost per lead?", "cpl", ["channel"]),
    ("Return rate by category by month in 2026", "return_rate", ["month", "category"]),
    ("Average resolution time by ticket category last 3 months", "resolution", ["category"]),
    ("Top 5 products by revenue", "revenue", ["product"]),
])
def test_parse(q, metric, dims):
    pq = parse(q, END)
    assert pq.metric == metric
    assert pq.dims == dims


def test_last_n_months_filter():
    pq = parse("revenue by month last 6 months", END)
    assert any("2026-06-01" in f for f in pq.filters)


def test_why_question_widens_window():
    pq = parse("Why did revenue drop in the West in August?", END)
    assert pq.dims[0] == "month"
    assert any("2026-05-01" in f for f in pq.filters)


@pytest.mark.parametrize("q", [
    "revenue by region", "orders per month in 2025", "csat by region", "leads by channel this year",
    "top 3 customers by revenue", "gross margin by category", "new customers by segment",
])
def test_generated_sql_passes_guard(q):
    sql, _ = question_to_sql(q, END)
    validate_sql(sql)


@pytest.mark.parametrize("q,intent", [
    ("hello", "smalltalk"),
    ("What is our return rate threshold?", "knowledge"),
    ("Why did revenue drop in the West in August?", "hybrid"),
    ("revenue by region", "data"),
])
def test_intent(q, intent):
    assert classify_intent(q) == intent


def test_follow_up_merge():
    from app.agent.offline import merge_follow_up

    hist = [{"standalone_question": "Show monthly revenue for 2026"}]
    merged = merge_follow_up("What about the West region?", hist)
    pq = parse(merged, END)
    assert "month" in pq.dims and any("West" in f for f in pq.filters)
