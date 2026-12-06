import pandas as pd

from app.analytics.stats import analyze_dataframe, series_anomalies, series_trend


def test_trend_increasing():
    tr = series_trend([10, 12, 14, 16, 18, 20], [str(i) for i in range(6)])
    assert tr["direction"] == "increasing"
    assert tr["total_change_pct"] == 100.0


def test_anomaly_drop_detected():
    vals = [100, 102, 99, 101, 103, 100, 55, 101, 102, 100, 99, 101]
    found = series_anomalies(vals, [f"m{i}" for i in range(12)])
    assert [a["label"] for a in found] == ["m6"]
    assert found[0]["direction"] == "drop"


def test_analyze_category_result():
    df = pd.DataFrame({"region": list("ABCDE"), "revenue": [100, 90, 80, 85, 10]})
    res = analyze_dataframe(df)
    assert res["top_contributors"][0]["label"] == "A"
    assert any(a["label"] == "E" for a in res["anomalies"])
