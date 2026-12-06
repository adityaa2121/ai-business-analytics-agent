from tests.conftest import requires_db

pytestmark = requires_db


def test_health(client):
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    assert r.json()["database"] is True


def test_ask_data_question(client):
    r = client.post("/api/v1/ask", json={"question": "Show revenue by region in 2026", "use_cache": False})
    assert r.status_code == 200
    body = r.json()
    assert body["intent"] == "data"
    assert body["sql"].lower().startswith("select")
    assert len(body["rows"]) == 5
    assert body["chart"]["type"] == "bar"
    assert [s["node"] for s in body["trace"]][-1] == "respond"


def test_ask_diagnostic_question_gets_recommendations(client):
    r = client.post("/api/v1/ask", json={"question": "Why did revenue drop in the West in August 2026?",
                                         "use_cache": False})
    body = r.json()
    assert body["intent"] == "hybrid"
    assert body["recommendations"]
    assert "incident_log_2026.md" in body["sources"]


def test_follow_up_uses_session(client):
    r1 = client.post("/api/v1/ask", json={"question": "revenue by region"}).json()
    sid = r1["session_id"]
    client.post("/api/v1/ask", json={"question": "orders by region", "session_id": sid})
    hist = client.get(f"/api/v1/sessions/{sid}").json()["turns"]
    assert len(hist) == 2


def test_kpis_and_anomalies(client):
    k = client.get("/api/v1/kpis").json()
    assert k["period"] == "2026-11"
    assert {x["key"] for x in k["kpis"]} >= {"revenue", "orders", "return_rate_pct"}
    a = client.get("/api/v1/anomalies?severity=high").json()
    heads = " ".join(x["headline"] for x in a["anomalies"])
    assert "West" in heads and "Social" in heads


def test_sql_endpoint_blocks_writes(client):
    assert client.post("/api/v1/sql", json={"sql": "DROP TABLE orders"}).status_code == 400
    ok = client.post("/api/v1/sql", json={"sql": "SELECT name FROM regions ORDER BY name"}).json()
    assert ok["row_count"] == 5


def test_document_roundtrip(client):
    r = client.post("/api/v1/documents", json={"name": "test_note", "content": "# Test note\n\nPricing reviews "
                                                                               "happen every quarter on day one."})
    assert r.status_code == 200 and r.json()["chunks"] == 1
    hits = client.get("/api/v1/documents/search", params={"q": "pricing review quarter"}).json()["results"]
    assert hits[0]["source"] == "test_note.md"
    assert client.delete("/api/v1/documents/test_note.md").status_code == 200
