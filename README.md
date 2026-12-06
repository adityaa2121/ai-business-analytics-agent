# InsightPilot – AI Business Analytics & Decision Support Agent

Ask business questions in plain English and get data-backed answers, charts, trends, anomalies and
**actionable recommendations**. InsightPilot connects a company's PostgreSQL data and its business documents to an
agent built with **LangGraph**: it turns questions into safe SQL, runs the analysis, retrieves relevant company
knowledge (RAG over **pgvector**), and explains what the numbers mean and what to do next.

> **Live demo:** https://insightpilot-ne2c.onrender.com · **API docs:** https://insightpilot-ne2c.onrender.com/docs · Postman: [`postman/`](postman/) (set `baseUrl` to the live URL)
>
> Hosted on Render's free plan: the first request after idle time can take ~1 minute while the service wakes up.

![Dashboard](docs/dashboard.png)

## What it does

| Capability | How |
|---|---|
| Natural-language → SQL | LangGraph agent with Gemini structured output; schema + business rules in the prompt; self-corrects on SQL errors (up to 3 attempts) |
| Safe by construction | sqlglot guard (single `SELECT`, allow-listed tables, blocked functions, enforced `LIMIT`) + `READ ONLY` transaction + statement timeout |
| Analysis | Automatic trend detection (regression slope, R², MoM/YoY), robust anomaly detection (rolling-median z-scores, share-of-total for seasonal metrics), top contributors |
| Monitoring | Six business monitors (revenue by region/category, return rate, cost per lead, support load & resolution time) produce severity-ranked alerts |
| Recommendations | LLM recommendations with owner, metric, target and priority, grounded in the results, alerts and the company playbook |
| RAG | Business docs (KPI definitions, strategy, incident log, playbook) chunked, embedded with Gemini embeddings, stored in pgvector; upload more via API/dashboard |
| Conversation state | Redis stores per-session history so follow-ups like "what about the West?" work; answers are cached by normalised question |
| Offline mode | With no API key every node falls back to deterministic logic (rule-based NL-to-SQL, templated narration, hashing embeddings), so the demo never breaks |
| Dashboard | KPI tiles, ask panel with charts/SQL/trace, alert feed, recommended actions, trend charts, knowledge-base upload |

## Architecture

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

```
question ─► route ─► retrieve (pgvector) ─► generate_sql ─► validate ─► execute ─► analyze ─► respond
                                               ▲               │           │
                                               └──── retry ────┴───────────┘
```

**Stack:** Python 3.12 · FastAPI · PostgreSQL 16 + pgvector · Redis · LangChain / LangGraph · Google Gemini
(OpenAI / Anthropic selectable) · Chart.js · Docker · Render.

## Sample data

A fictional retailer, **BrightCart**: 5 regions, 18 products in 5 categories, 4,000 customers, ~41k orders and
~96k order lines (Jan 2025 – Nov 2026), marketing spend by channel, and ~12.7k support tickets. The generator
(`app/seed.py`, deterministic) plants realistic events for the agent to discover:

- West region revenue drop in Aug 2026 (warehouse outage, documented in the incident log)
- Electronics return-rate spike in Mar 2026 (defective earbuds batch)
- Social ads cost-per-lead blow-out in Sep 2026
- Shipping-delay ticket surge with slow resolution in Oct 2026
- Smart Home growing fast, Office declining; Q4 seasonality

## Run locally

**Docker (easiest)**

```bash
cp .env.example .env          # put your GOOGLE_API_KEY in .env, or set LLM_PROVIDER=offline
docker compose up --build     # http://localhost:8000  (API docs at /docs)
```

**Without Docker** (needs PostgreSQL 16 with the pgvector extension, and Redis)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env          # edit DATABASE_URL / REDIS_URL / GOOGLE_API_KEY
python -m app.seed            # creates tables + sample data (also runs automatically on startup)
uvicorn app.main:app --reload
pytest -q                     # 41 tests, offline engine
```

Get a free Gemini key at [Google AI Studio](https://aistudio.google.com/apikey).

## API

All endpoints are under `/api/v1` (interactive docs at `/docs`).

| Method | Path | Purpose |
|---|---|---|
| POST | `/ask` | Ask a question (`question`, optional `session_id`) → answer, insights, recommendations, SQL, rows, chart, sources, agent trace |
| GET/DELETE | `/sessions/{id}` | Conversation history |
| GET | `/kpis`, `/kpis/monthly` | Latest-month KPI snapshot (MoM/YoY), monthly series |
| GET | `/trends?months=6` | Growth by region/category, KPI trend directions |
| GET | `/anomalies?severity=high` | Detected anomalies with recommendations |
| GET | `/insights/briefing` | Executive briefing: KPIs, risks, growth areas, actions |
| GET | `/schema` | Queryable tables |
| POST | `/sql` | Run a guarded read-only SQL query with auto-analysis |
| GET/POST/DELETE | `/documents`, `/documents/upload`, `/documents/search` | Knowledge base |
| POST | `/admin/refresh` | Clear analytics caches |
| GET | `/health` | DB / cache / LLM status |

Write endpoints require an `X-API-Key` header when `API_KEY` is set. `/ask` is rate-limited per client
(`ASK_RATE_LIMIT_PER_MINUTE`, default 20) to protect the free LLM quota.

Import [`postman/InsightPilot.postman_collection.json`](postman/InsightPilot.postman_collection.json), set
`baseUrl`, and run the collection (21 requests with assertions).

## Deploy (Render)

1. Push this repo to GitHub.
2. Render dashboard → **New → Blueprint** → select the repo. `render.yaml` creates the web service, a PostgreSQL
   database and a Key Value (Redis) instance.
3. Enter `GOOGLE_API_KEY` (and optionally `API_KEY`) when prompted. The first boot seeds the database and indexes
   the documents.

## Example questions

- Why did revenue drop in the West region in August 2026? What should we do?
- Show monthly revenue by category for 2026
- Which marketing channel has the highest cost per lead?
- Top 5 products by revenue in the last 6 months
- Are we meeting our gross margin target this year?
- What happened with support tickets in October 2026?

## Project structure

```
app/            FastAPI app: api/, agent/ (LangGraph), analytics/, rag/, seed.py, config, db, cache, llm
dashboard/      web dashboard (HTML/CSS/JS, Chart.js vendored)
data/docs/      business documents for RAG
postman/        Postman collection
tests/          pytest suite
docs/           architecture
```
