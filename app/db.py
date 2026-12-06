"""Database access: engine, schema introspection and safe read-only query execution."""
from __future__ import annotations

import datetime as dt
import decimal
from functools import lru_cache
from typing import Any

import pandas as pd
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine

from app.config import get_settings

# Tables the agent may query. Internal tables (e.g. document chunks) are excluded.
ANALYTICS_TABLES = [
    "regions",
    "customers",
    "products",
    "orders",
    "order_items",
    "marketing_spend",
    "support_tickets",
]

TABLE_DESCRIPTIONS = {
    "regions": "Sales regions of the company.",
    "customers": "Customers; segment is Consumer, SMB or Enterprise; signup_date is when they joined.",
    "products": "Product catalogue with category, list price and unit cost.",
    "orders": "One row per order. status in (completed, returned, cancelled). Revenue should count completed orders only.",
    "order_items": "Order lines. Line revenue = quantity * unit_price * (1 - discount). Cost = quantity * products.unit_cost.",
    "marketing_spend": "Monthly marketing spend, impressions, clicks and attributed leads per channel and region.",
    "support_tickets": "Customer support tickets with category, priority, resolution hours and CSAT (1-5).",
}


@lru_cache
def get_engine() -> Engine:
    s = get_settings()
    return create_engine(s.database_url, pool_pre_ping=True, pool_size=5, max_overflow=5)


def _jsonable(v: Any) -> Any:
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    return v


def run_readonly_query(sql: str, limit: int | None = None) -> pd.DataFrame:
    """Execute SQL inside a READ ONLY transaction with a statement timeout."""
    s = get_settings()
    limit = limit or s.sql_row_limit
    with get_engine().connect() as conn:
        with conn.begin():
            conn.execute(text("SET TRANSACTION READ ONLY"))
            conn.execute(text(f"SET LOCAL statement_timeout = {int(s.sql_timeout_ms)}"))
            result = conn.execute(text(sql))
            cols = list(result.keys())
            rows = result.fetchmany(limit)
    df = pd.DataFrame([[_jsonable(v) for v in r] for r in rows], columns=cols)
    return df


def get_schema() -> list[dict]:
    """Columns of the analytics tables, for prompts and the /schema endpoint."""
    insp = inspect(get_engine())
    out = []
    existing = set(insp.get_table_names())
    for t in ANALYTICS_TABLES:
        if t not in existing:
            continue
        cols = [{"name": c["name"], "type": str(c["type"])} for c in insp.get_columns(t)]
        fks = [
            f"{','.join(fk['constrained_columns'])} -> {fk['referred_table']}.{','.join(fk['referred_columns'])}"
            for fk in insp.get_foreign_keys(t)
        ]
        out.append({"table": t, "description": TABLE_DESCRIPTIONS.get(t, ""), "columns": cols, "foreign_keys": fks})
    return out


def schema_as_text() -> str:
    lines = []
    for t in get_schema():
        cols = ", ".join(f"{c['name']} {c['type']}" for c in t["columns"])
        lines.append(f"TABLE {t['table']} -- {t['description']}\n  ({cols})")
        for fk in t["foreign_keys"]:
            lines.append(f"  FK {fk}")
    return "\n".join(lines)


def df_to_records(df: pd.DataFrame) -> list[dict]:
    return [{k: _jsonable(v) for k, v in row.items()} for row in df.to_dict(orient="records")]
