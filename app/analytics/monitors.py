"""Pre-built business monitors: KPI snapshot, trend scan and anomaly scan with rule-based recommendations.

These power the dashboard and the /kpis, /trends and /anomalies endpoints, and also give the agent
grounded facts to cite in its recommendations.
"""
from __future__ import annotations

import pandas as pd

from app.analytics.stats import series_anomalies, series_trend
from app.db import run_readonly_query

MONTHLY_KPIS_SQL = """
WITH lines AS (
    SELECT date_trunc('month', o.order_date)::date AS month, o.status,
           oi.quantity * oi.unit_price * (1 - oi.discount) AS revenue,
           oi.quantity * p.unit_cost AS cogs
    FROM orders o JOIN order_items oi ON oi.order_id = o.order_id JOIN products p ON p.product_id = oi.product_id
), rev AS (
    SELECT month, SUM(revenue) FILTER (WHERE status = 'completed') AS revenue,
           SUM(cogs) FILTER (WHERE status = 'completed') AS cogs
    FROM lines GROUP BY month
), oc AS (
    SELECT date_trunc('month', order_date)::date AS month,
           COUNT(*) FILTER (WHERE status = 'completed') AS orders,
           COUNT(*) FILTER (WHERE status = 'returned') AS returned
    FROM orders GROUP BY 1
), mk AS (
    SELECT month, SUM(spend) AS marketing_spend, SUM(leads) AS leads FROM marketing_spend GROUP BY month
), st AS (
    SELECT date_trunc('month', created_date)::date AS month, COUNT(*) AS tickets,
           AVG(resolution_hours) AS avg_resolution_hours, AVG(csat) AS csat
    FROM support_tickets GROUP BY 1
), nc AS (
    SELECT date_trunc('month', signup_date)::date AS month, COUNT(*) AS new_customers FROM customers GROUP BY 1
)
SELECT rev.month, rev.revenue, oc.orders, rev.revenue / NULLIF(oc.orders, 0) AS aov,
       (rev.revenue - rev.cogs) / NULLIF(rev.revenue, 0) * 100 AS gross_margin_pct,
       oc.returned::numeric / NULLIF(oc.orders + oc.returned, 0) * 100 AS return_rate_pct,
       nc.new_customers, mk.marketing_spend, mk.marketing_spend / NULLIF(mk.leads, 0) AS cost_per_lead,
       st.tickets, st.avg_resolution_hours, st.csat
FROM rev JOIN oc USING (month) LEFT JOIN mk USING (month) LEFT JOIN st USING (month) LEFT JOIN nc USING (month)
ORDER BY rev.month
"""

KPI_META = {
    "revenue": ("Net revenue", "currency", True),
    "orders": ("Completed orders", "number", True),
    "aov": ("Average order value", "currency", True),
    "gross_margin_pct": ("Gross margin", "percent", True),
    "return_rate_pct": ("Return rate", "percent", False),
    "new_customers": ("New customers", "number", True),
    "marketing_spend": ("Marketing spend", "currency", None),
    "cost_per_lead": ("Cost per lead", "currency", False),
    "tickets": ("Support tickets", "number", False),
    "avg_resolution_hours": ("Avg resolution time (h)", "number", False),
    "csat": ("CSAT", "score", True),
}


def monthly_kpis() -> pd.DataFrame:
    df = run_readonly_query(MONTHLY_KPIS_SQL, limit=1000)
    for c in df.columns:
        if c != "month":
            df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def kpi_snapshot() -> dict:
    df = monthly_kpis()
    if df.empty:
        return {"period": None, "kpis": []}
    cur, prev = df.iloc[-1], df.iloc[-2]
    yoy = df.iloc[-13] if len(df) >= 13 else None
    kpis = []
    for key, (label, fmt, higher_is_better) in KPI_META.items():
        v = cur[key]
        item = {"key": key, "label": label, "format": fmt, "value": None if pd.isna(v) else round(float(v), 2),
                "higher_is_better": higher_is_better,
                "spark": [None if pd.isna(x) else round(float(x), 2) for x in df[key].tail(12)]}
        for tag, ref in (("mom_change_pct", prev), ("yoy_change_pct", yoy)):
            if ref is not None and not pd.isna(ref[key]) and ref[key] and not pd.isna(v):
                item[tag] = round((float(v) - float(ref[key])) / abs(float(ref[key])) * 100, 1)
        kpis.append(item)
    return {"period": str(cur["month"])[:7], "kpis": kpis}


def monthly_series(df_long: pd.DataFrame, group: str, metric: str) -> dict[str, tuple[list[str], list[float]]]:
    out = {}
    for g, sub in df_long.groupby(group):
        sub = sub.sort_values("month")
        out[str(g)] = ([str(m)[:7] for m in sub["month"]], pd.to_numeric(sub[metric]).astype(float).tolist())
    return out


MONITORS = [
    {
        "id": "revenue_by_region", "metric": "revenue", "group": "region", "label": "Revenue",
        "higher_is_better": True, "additive": True,
        "sql": """SELECT date_trunc('month', o.order_date)::date AS month, r.name AS region,
                         SUM(oi.quantity * oi.unit_price * (1 - oi.discount)) AS revenue
                  FROM orders o JOIN order_items oi ON oi.order_id = o.order_id
                  JOIN regions r ON r.region_id = o.region_id
                  WHERE o.status = 'completed' GROUP BY 1, 2""",
    },
    {
        "id": "revenue_by_category", "metric": "revenue", "group": "category", "label": "Revenue",
        "higher_is_better": True, "additive": True,
        "sql": """SELECT date_trunc('month', o.order_date)::date AS month, p.category,
                         SUM(oi.quantity * oi.unit_price * (1 - oi.discount)) AS revenue
                  FROM orders o JOIN order_items oi ON oi.order_id = o.order_id
                  JOIN products p ON p.product_id = oi.product_id
                  WHERE o.status = 'completed' GROUP BY 1, 2""",
    },
    {
        "id": "return_rate_by_category", "metric": "return_rate_pct", "group": "category", "label": "Return rate",
        "higher_is_better": False, "min_abs": 3.0,
        "sql": """SELECT date_trunc('month', o.order_date)::date AS month, p.category,
                         COUNT(DISTINCT o.order_id) FILTER (WHERE o.status = 'returned')::numeric * 100 /
                         NULLIF(COUNT(DISTINCT o.order_id) FILTER (WHERE o.status IN ('completed','returned')), 0)
                         AS return_rate_pct
                  FROM orders o JOIN order_items oi ON oi.order_id = o.order_id
                  JOIN products p ON p.product_id = oi.product_id GROUP BY 1, 2""",
    },
    {
        "id": "cpl_by_channel", "metric": "cost_per_lead", "group": "channel", "label": "Cost per lead",
        "higher_is_better": False,
        "sql": """SELECT month, channel, SUM(spend) / NULLIF(SUM(leads), 0) AS cost_per_lead
                  FROM marketing_spend GROUP BY 1, 2""",
    },
    {
        "id": "resolution_by_ticket_category", "metric": "avg_resolution_hours", "group": "ticket_category",
        "label": "Avg resolution hours", "higher_is_better": False,
        "sql": """SELECT date_trunc('month', created_date)::date AS month, category AS ticket_category,
                         AVG(resolution_hours) AS avg_resolution_hours
                  FROM support_tickets GROUP BY 1, 2""",
    },
    {
        "id": "tickets_by_category", "metric": "tickets", "group": "ticket_category", "label": "Support tickets",
        "higher_is_better": False, "additive": True,
        "sql": """SELECT date_trunc('month', created_date)::date AS month, category AS ticket_category,
                         COUNT(*) AS tickets
                  FROM support_tickets GROUP BY 1, 2""",
    },
]

# Rule-based recommendations, mirroring data/docs/playbook_recommendations.md
PLAYBOOK = {
    ("revenue", "drop"): [
        "Check the incident log for fulfilment or stock problems in this {group} during {period}.",
        "Split the drop into order count vs. average order value to locate the cause.",
        "Contact the top lapsed accounts and consider a time-limited free-shipping offer to recover demand.",
    ],
    ("revenue", "spike"): [
        "Confirm the spike is repeatable demand rather than a one-off promotion or bulk order.",
        "Increase inventory cover for the {segment} {group} to about 6 weeks if demand persists.",
    ],
    ("return_rate_pct", "spike"): [
        "Open a supplier quality review for {segment}: returns reached {value:.1f}% vs ~{expected:.1f}% normally "
        "(policy: review above 8%).",
        "Quarantine affected stock and contact customers who bought the impacted products.",
    ],
    ("cost_per_lead", "spike"): [
        "Pause or cap {segment} spend: cost per lead hit ${value:.2f} vs ~${expected:.2f} normally.",
        "Reallocate budget to the most efficient channels (Search, Email) until targeting is fixed.",
    ],
    ("avg_resolution_hours", "spike"): [
        "Add temporary support capacity for '{segment}' tickets and send proactive status notifications.",
        "Engage a secondary carrier or partner if delays are logistics-driven.",
    ],
    ("tickets", "spike"): [
        "Root-cause the '{segment}' ticket surge and publish a help-centre article or proactive notice.",
    ],
}


def _severity(dev_pct: float | None, z: float) -> str:
    d = abs(dev_pct or 0)
    if d >= 30 or abs(z) >= 6:
        return "high"
    if d >= 15 or abs(z) >= 4:
        return "medium"
    return "low"


def recommendations_for(metric: str, direction: str, segment: str, group: str, period: str,
                        value: float = 0.0, expected: float = 0.0) -> list[str]:
    tmpl = PLAYBOOK.get((metric, direction), [])
    return [t.format(segment=segment, group=group.replace("_", " "), period=period, value=value, expected=expected)
            for t in tmpl]


def anomaly_scan(threshold: float = 3.0, recent_months: int | None = None) -> list[dict]:
    """Run all monitors and return anomalies with severity, a headline and recommended actions."""
    insights = []
    for mon in MONITORS:
        df = run_readonly_query(mon["sql"], limit=5000)
        if df.empty:
            continue
        series = monthly_series(df, mon["group"], mon["metric"])
        totals: dict[str, float] = {}
        if mon.get("additive"):
            # Detect on each segment's share of the monthly total. This cancels company-wide growth and
            # seasonality (e.g. the Q4 peak), so only segment-specific deviations are flagged.
            for labels, values in series.values():
                for lab, v in zip(labels, values):
                    totals[lab] = totals.get(lab, 0.0) + v
        for seg, (labels, values) in series.items():
            if mon.get("additive"):
                shares = [v / totals[lab] if totals.get(lab) else 0.0 for lab, v in zip(labels, values)]
                found = []
                for a in series_anomalies(shares, labels, threshold=threshold, min_dev_pct=25):
                    tot = totals[a["label"]]
                    a = a | {"value": round(a["value"] * tot, 2), "expected": round(a["expected"] * tot, 2)}
                    found.append(a)
            else:
                found = series_anomalies(values, labels, threshold=threshold, min_dev_pct=15)
            for a in found:
                bad = (a["direction"] == "drop") if mon["higher_is_better"] else (a["direction"] == "spike")
                if mon.get("min_abs") and a["value"] < mon["min_abs"]:
                    continue
                sev = _severity(a["deviation_pct"], a["z_score"])
                verb = "fell" if a["direction"] == "drop" else "jumped"
                headline = (f"{mon['label']} for {seg} {verb} {abs(a['deviation_pct'] or 0):.0f}% vs expected "
                            f"in {a['label']} ({a['value']:,.1f} vs ~{a['expected']:,.1f})")
                insights.append({
                    "monitor": mon["id"], "metric": mon["metric"], "dimension": mon["group"], "segment": seg,
                    "period": a["label"], "value": a["value"], "expected": a["expected"],
                    "deviation_pct": a["deviation_pct"], "z_score": a["z_score"], "direction": a["direction"],
                    "adverse": bad, "severity": sev, "headline": headline,
                    "recommendations": recommendations_for(mon["metric"], a["direction"], seg, mon["group"],
                                                           a["label"], a["value"], a["expected"]) if bad else [],
                })
    if recent_months:
        periods = sorted({i["period"] for i in insights})
        keep = set(periods[-recent_months:])
        insights = [i for i in insights if i["period"] in keep]
    order = {"high": 0, "medium": 1, "low": 2}
    insights.sort(key=lambda i: (not i["adverse"], order[i["severity"]], i["period"]), reverse=False)
    return insights


def trend_scan(months: int = 6) -> dict:
    """Compare the last `months` with the previous `months` for categories and regions, plus overall KPIs."""
    out: dict = {"window_months": months, "segments": [], "kpis": []}
    for mon in MONITORS[:2]:
        df = run_readonly_query(mon["sql"], limit=5000)
        for seg, (labels, values) in monthly_series(df, mon["group"], mon["metric"]).items():
            if len(values) < 2 * months:
                continue
            recent, prior = sum(values[-months:]), sum(values[-2 * months:-months])
            tr = series_trend(values[-12:], labels[-12:])
            out["segments"].append({
                "dimension": mon["group"], "segment": seg, "metric": mon["metric"],
                "recent_total": round(recent, 2), "prior_total": round(prior, 2),
                "growth_pct": round((recent - prior) / prior * 100, 1) if prior else None,
                "trend_12m": tr["direction"] if tr else None,
                "slope_pct_per_month": tr["slope_pct_of_mean"] if tr else None,
                "series": {"labels": labels, "values": [round(v, 2) for v in values]},
            })
    out["segments"].sort(key=lambda s: -(s["growth_pct"] or 0))
    k = monthly_kpis()
    labels = [str(m)[:7] for m in k["month"]]
    for key in ("revenue", "orders", "aov", "gross_margin_pct", "return_rate_pct", "cost_per_lead", "csat"):
        tr = series_trend(k[key].fillna(0).tolist(), labels)
        if tr:
            out["kpis"].append({"metric": key, "label": KPI_META[key][0], **tr})
    return out
