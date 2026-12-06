"""Generate postman/InsightPilot.postman_collection.json (Postman v2.1)."""
import json
from pathlib import Path


def req(name, method, path, body=None, tests=None, query=None, headers=None, desc=""):
    url = {"raw": "{{baseUrl}}" + path + ("?" + "&".join(f"{k}={v}" for k, v in query.items()) if query else ""),
           "host": ["{{baseUrl}}"], "path": [p for p in path.strip("/").split("/")]}
    if query:
        url["query"] = [{"key": k, "value": str(v)} for k, v in query.items()]
    r = {"method": method, "header": [{"key": "Content-Type", "value": "application/json"}] + (headers or []),
         "url": url, "description": desc}
    if body is not None:
        r["body"] = {"mode": "raw", "raw": json.dumps(body, indent=2), "options": {"raw": {"language": "json"}}}
    item = {"name": name, "request": r}
    lines = ["pm.test('status is 2xx', () => pm.response.to.be.success);"] + (tests or [])
    item["event"] = [{"listen": "test", "script": {"type": "text/javascript", "exec": lines}}]
    return item


AUTH = [{"key": "X-API-Key", "value": "{{apiKey}}"}]
collection = {
    "info": {
        "name": "InsightPilot – AI Business Analytics API",
        "description": "REST API of the AI business analytics & decision-support agent. Set `baseUrl` to the deployed "
                       "URL (or http://localhost:8000). Write endpoints need `apiKey` when API_KEY is configured.",
        "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
    },
    "variable": [{"key": "baseUrl", "value": "http://localhost:8000"}, {"key": "apiKey", "value": ""},
                 {"key": "sessionId", "value": ""}],
    "item": [
        {"name": "Health", "item": [req("Health check", "GET", "/api/v1/health", tests=[
            "pm.test('database up', () => pm.expect(pm.response.json().database).to.eql(true));"])]},
        {"name": "Agent", "item": [
            req("Ask – data question", "POST", "/api/v1/ask",
                {"question": "Show monthly revenue by region for 2026"},
                tests=["const j = pm.response.json();",
                       "pm.collectionVariables.set('sessionId', j.session_id);",
                       "pm.test('has SQL and rows', () => { pm.expect(j.sql).to.be.a('string'); "
                       "pm.expect(j.rows.length).to.be.above(0); });"],
                desc="Natural language -> SQL -> analysis -> answer, chart spec and recommendations."),
            req("Ask – follow-up in same session", "POST", "/api/v1/ask",
                {"question": "What about just the West region?", "session_id": "{{sessionId}}"},
                tests=["pm.test('same session', () => pm.expect(pm.response.json().session_id)"
                       ".to.eql(pm.collectionVariables.get('sessionId')));"]),
            req("Ask – diagnostic (why) question", "POST", "/api/v1/ask",
                {"question": "Why did revenue drop in the West region in August 2026? What should we do?"},
                tests=["pm.test('has recommendations', () => pm.expect(pm.response.json().recommendations)"
                       ".to.not.be.empty);"]),
            req("Ask – marketing efficiency", "POST", "/api/v1/ask",
                {"question": "Which marketing channel has the highest cost per lead in 2026?"}),
            req("Ask – knowledge (RAG) question", "POST", "/api/v1/ask",
                {"question": "What is our return rate threshold for a supplier quality review?"},
                tests=["pm.test('cites a document', () => pm.expect(pm.response.json().sources).to.not.be.empty);"]),
            req("Get session history", "GET", "/api/v1/sessions/{{sessionId}}"),
            req("Clear session", "DELETE", "/api/v1/sessions/{{sessionId}}"),
        ]},
        {"name": "Analytics", "item": [
            req("KPI snapshot", "GET", "/api/v1/kpis", tests=[
                "pm.test('has KPIs', () => pm.expect(pm.response.json().kpis.length).to.be.above(5));"]),
            req("Monthly KPI series", "GET", "/api/v1/kpis/monthly"),
            req("Trends (6 months)", "GET", "/api/v1/trends", query={"months": 6}),
            req("Anomalies (high severity)", "GET", "/api/v1/anomalies", query={"severity": "high", "limit": 10}),
            req("Executive briefing", "GET", "/api/v1/insights/briefing"),
        ]},
        {"name": "Data", "item": [
            req("Schema", "GET", "/api/v1/schema"),
            req("Run read-only SQL", "POST", "/api/v1/sql",
                {"sql": "SELECT p.category, ROUND(SUM(oi.quantity*oi.unit_price*(1-oi.discount)),2) AS revenue "
                        "FROM orders o JOIN order_items oi ON oi.order_id=o.order_id JOIN products p ON "
                        "p.product_id=oi.product_id WHERE o.status='completed' GROUP BY 1 ORDER BY 2 DESC"}),
            req("SQL guard blocks writes (expect 400)", "POST", "/api/v1/sql", {"sql": "DROP TABLE orders"},
                tests=[]),
        ]},
        {"name": "Knowledge base", "item": [
            req("List documents", "GET", "/api/v1/documents"),
            req("Semantic search", "GET", "/api/v1/documents/search", query={"q": "warehouse outage West", "k": 3}),
            req("Add document (JSON)", "POST", "/api/v1/documents",
                {"name": "pricing_policy.md", "content": "# Pricing Policy\n\nDiscounts above 15% need VP approval."
                                                         " Price reviews happen quarterly."}, headers=AUTH),
            req("Delete document", "DELETE", "/api/v1/documents/pricing_policy.md", headers=AUTH),
            req("Refresh analytics caches", "POST", "/api/v1/admin/refresh", headers=AUTH),
        ]},
    ],
}
# The guard test expects a 400, so replace its generic 2xx test
guard = collection["item"][3]["item"][2]
guard["event"][0]["script"]["exec"] = ["pm.test('rejected with 400', () => pm.response.to.have.status(400));"]

out = Path(__file__).resolve().parents[1] / "postman" / "InsightPilot.postman_collection.json"
out.write_text(json.dumps(collection, indent=2))
print(f"wrote {out}")
