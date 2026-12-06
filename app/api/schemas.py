"""Request/response models for the REST API."""
from typing import Any

from pydantic import BaseModel, Field


class AskRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=1000,
                          examples=["Why did revenue drop in the West region in August 2026?"])
    session_id: str | None = Field(None, description="Pass the same id to ask follow-up questions")
    use_cache: bool = True


class AskResponse(BaseModel):
    session_id: str
    question: str
    standalone_question: str
    intent: str | None
    mode: str | None
    answer: str
    key_insights: list[str]
    recommendations: list[dict[str, Any]]
    follow_up_questions: list[str]
    sql: str | None
    sql_rationale: str | None = None
    sql_error: str | None = None
    columns: list[str]
    rows: list[dict[str, Any]]
    chart: dict[str, Any] | None
    analysis: dict[str, Any] | None
    alerts: list[dict[str, Any]]
    sources: list[str]
    retrieved: list[dict[str, Any]]
    trace: list[dict[str, Any]]
    latency_ms: int
    cached: bool = False


class SQLRequest(BaseModel):
    sql: str = Field(..., examples=["SELECT name, category, unit_price FROM products ORDER BY unit_price DESC"])
    analyze: bool = True


class DocumentIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120, examples=["pricing_policy.md"])
    content: str = Field(..., min_length=20, max_length=200_000)
