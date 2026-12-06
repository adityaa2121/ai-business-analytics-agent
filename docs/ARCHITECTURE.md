# Architecture

InsightPilot is a natural-language business intelligence service. A manager asks a question in plain English; an
agent built with LangGraph turns it into a safe SQL query, runs it on PostgreSQL, analyses the result for trends and
anomalies, pulls relevant company knowledge from a vector store (RAG), and answers with an explanation plus
decision-oriented recommendations.

```
                ┌──────────────────────────── Web dashboard (static, served by FastAPI) ───┐
                │ KPI tiles · trend chart · anomaly feed · "Ask a question" chat · docs     │
                └───────────────────────────────┬──────────────────────────────────────────┘
                                                │ REST (JSON)
┌───────────────────────────────────────────────▼──────────────────────────────────────────┐
│ FastAPI  /api/v1/ask  /kpis  /trends  /anomalies  /schema  /documents  /sessions  /health │
└───────┬───────────────────────────┬──────────────────────────────┬───────────────────────┘
        │                           │                              │
        ▼                           ▼                              ▼
  Redis (answer cache,      LangGraph agent                  Analytics engine
  session history)          ┌────────────┐                   (pandas/numpy):
                            │ route      │ intent: data / knowledge / hybrid
                            │ retrieve   │──► pgvector (RAG over business docs)
                            │ gen_sql    │──► LLM (Gemini) or offline templates
                            │ validate   │──► sqlglot guard: SELECT-only, allow-listed tables, LIMIT
                            │ execute    │──► PostgreSQL, READ ONLY txn + statement timeout
                            │ analyze    │──► trends, anomalies, contributors
                            │ respond    │──► LLM: explanation + recommendations + chart spec
                            └────────────┘    (retry loop back to gen_sql on SQL errors)
```

## Components

| Layer | Choice | Why |
|---|---|---|
| API | FastAPI, REST, OpenAPI docs at `/docs` | Typed request/response models, auto docs for evaluators |
| Database | PostgreSQL 16 | Sample company dataset (orders, products, customers, marketing, support) |
| Vector DB | pgvector inside the same Postgres | One managed database on the PaaS; no extra service |
| Cache / state | Redis | Caches answers by normalised question; stores per-session chat history for follow-ups |
| Agent | LangGraph `StateGraph` + LangChain chat models | Explicit, inspectable steps with a self-correction loop |
| LLM | Google Gemini (configurable: OpenAI, Anthropic, offline) | Free tier for a public demo; offline mode keeps the demo working with no key |
| Dashboard | Static HTML/JS + Chart.js, served by FastAPI | No separate frontend deploy |
| Deploy | Docker image, `render.yaml` blueprint | One-click PaaS deploy with Postgres + Redis |

## Safety

The agent never writes to the database: generated SQL is parsed with sqlglot, must be a single `SELECT`
over allow-listed tables, gets a `LIMIT`, and runs in a `READ ONLY` transaction with a statement timeout.

## Repository layout

```
app/
  main.py            FastAPI app, startup seeding, dashboard mount
  config.py          settings from env
  db.py              engine, schema introspection, read-only execution
  cache.py           Redis cache + session history (in-memory fallback)
  llm.py             chat model / embeddings factory
  api/               REST routers
  agent/             LangGraph graph, nodes, SQL guard, offline NL-to-SQL
  analytics/         KPIs, trend and anomaly detection, recommendations rules
  rag/               chunking, embeddings, pgvector store
data/
  seed.py            deterministic synthetic business dataset
  docs/              business documents ingested into the vector store
dashboard/           web UI
postman/             Postman collection
tests/               pytest suite
Dockerfile, docker-compose.yml, render.yaml
```
