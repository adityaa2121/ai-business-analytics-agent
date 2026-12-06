"""Rule-based NL-to-SQL and narration used when no LLM key is configured (or the LLM call fails).

It understands the common shapes of business questions: a metric (revenue, orders, return rate, CPL, ...),
an optional breakdown (by month/region/category/product/channel/segment), filters (region, category, year,
month, "last N months") and "top N". It is intentionally simple but always produces valid, safe SQL.
"""
from __future__ import annotations

import calendar
import datetime as dt
import re
from dataclasses import dataclass, field

REGIONS = ["north", "south", "east", "west", "central"]
CATEGORIES = ["electronics", "smart home", "furniture", "office", "lifestyle"]
MKT_CHANNELS = ["search", "social", "email", "display", "events"]
SALES_CHANNELS = ["online", "retail", "partner"]
SEGMENTS = ["consumer", "smb", "enterprise"]
TICKET_CATS = ["shipping delay", "product defect", "billing", "account access", "how-to question"]

REV = "oi.quantity * oi.unit_price * (1 - oi.discount)"
SALES_FROM = ("FROM orders o JOIN order_items oi ON oi.order_id = o.order_id "
              "JOIN products p ON p.product_id = oi.product_id JOIN regions r ON r.region_id = o.region_id "
              "JOIN customers c ON c.customer_id = o.customer_id")

# metric key -> (domain, sql expression, label, keyword patterns)
METRICS = {
    "return_rate": ("sales", "ROUND(COUNT(DISTINCT o.order_id) FILTER (WHERE o.status = 'returned')::numeric * 100 / "
                    "NULLIF(COUNT(DISTINCT o.order_id) FILTER (WHERE o.status IN ('completed','returned')), 0), 2)",
                    "return_rate_pct", [r"return rate", r"returns?\b", r"refund"]),
    "aov": ("sales", f"ROUND(SUM({REV}) FILTER (WHERE o.status = 'completed') / "
            "NULLIF(COUNT(DISTINCT o.order_id) FILTER (WHERE o.status = 'completed'), 0), 2)",
            "avg_order_value", [r"average order value", r"\baov\b", r"basket size", r"order value"]),
    "margin": ("sales", f"ROUND((SUM({REV}) FILTER (WHERE o.status = 'completed') - SUM(oi.quantity * p.unit_cost) "
               f"FILTER (WHERE o.status = 'completed')) * 100 / NULLIF(SUM({REV}) FILTER (WHERE o.status = "
               "'completed'), 0), 2)",
               "gross_margin_pct", [r"margin"]),
    "profit": ("sales", f"ROUND(SUM({REV} - oi.quantity * p.unit_cost) FILTER (WHERE o.status = 'completed'), 2)",
               "gross_profit", [r"profit"]),
    "units": ("sales", "SUM(oi.quantity) FILTER (WHERE o.status = 'completed')", "units_sold",
              [r"units", r"quantity", r"volume"]),
    "orders": ("sales", "COUNT(DISTINCT o.order_id) FILTER (WHERE o.status = 'completed')", "orders",
               [r"orders?\b", r"order count", r"number of orders"]),
    "cpl": ("marketing", "ROUND(SUM(ms.spend) / NULLIF(SUM(ms.leads), 0), 2)", "cost_per_lead",
            [r"cost per lead", r"\bcpl\b", r"roi", r"efficien"]),
    "leads": ("marketing", "SUM(ms.leads)", "leads", [r"leads?\b"]),
    "ctr": ("marketing", "ROUND(SUM(ms.clicks)::numeric * 100 / NULLIF(SUM(ms.impressions), 0), 2)", "ctr_pct",
            [r"click.?through", r"\bctr\b", r"clicks"]),
    "spend": ("marketing", "ROUND(SUM(ms.spend), 2)", "marketing_spend",
              [r"marketing", r"spend", r"ad budget", r"advertis", r"campaign"]),
    "resolution": ("support", "ROUND(AVG(t.resolution_hours), 1)", "avg_resolution_hours",
                   [r"resolution", r"resolve", r"response time", r"how long"]),
    "csat": ("support", "ROUND(AVG(t.csat), 2)", "avg_csat", [r"csat", r"satisfaction", r"happy"]),
    "tickets": ("support", "COUNT(*)", "tickets", [r"tickets?", r"support", r"complaints?"]),
    "new_customers": ("customers", "COUNT(*)", "new_customers",
                      [r"new customers", r"signups?", r"sign-ups?", r"acquisition", r"customers"]),
    "revenue": ("sales", f"ROUND(SUM({REV}) FILTER (WHERE o.status = 'completed'), 2)", "revenue",
                [r"revenue", r"sales", r"income", r"turnover", r"perform", r"earn"]),
}

DOMAIN = {
    "sales": {"from": SALES_FROM, "date": "o.order_date"},
    "marketing": {"from": "FROM marketing_spend ms JOIN regions r ON r.region_id = ms.region_id", "date": "ms.month"},
    "support": {"from": "FROM support_tickets t JOIN customers c ON c.customer_id = t.customer_id "
                        "JOIN regions r ON r.region_id = c.region_id", "date": "t.created_date"},
    "customers": {"from": "FROM customers c JOIN regions r ON r.region_id = c.region_id", "date": "c.signup_date"},
}

# dimension key -> {domain: sql expr}, alias, patterns
DIMENSIONS = {
    "month": ({d: f"date_trunc('month', {v['date']})::date" for d, v in DOMAIN.items()}, "month",
              [r"by month", r"monthly", r"per month", r"each month", r"over time", r"trend", r"month over month",
               r"month-by-month", r"timeline", r"history"]),
    "quarter": ({d: f"to_char({v['date']}, 'YYYY-\"Q\"Q')" for d, v in DOMAIN.items()}, "quarter",
                [r"by quarter", r"quarterly", r"per quarter"]),
    "region": ({d: "r.name" for d in DOMAIN}, "region", [r"by region", r"per region", r"regions", r"each region",
                                                          r"which region", r"regional"]),
    "category": ({"sales": "p.category", "support": "t.category"}, "category",
                 [r"category", r"categories", r"product line"]),
    "product": ({"sales": "p.name"}, "product", [r"by product", r"products", r"which product", r"best.?selling",
                                                  r"items?\b", r"\bsku"]),
    "channel": ({"sales": "o.channel", "marketing": "ms.channel"}, "channel",
                [r"channels?\b"]),
    "segment": ({"sales": "c.segment", "customers": "c.segment"}, "segment",
                [r"by segment", r"segments", r"enterprise vs", r"customer type"]),
    "customer": ({"sales": "c.name"}, "customer", [r"top customers", r"biggest customers", r"by customer",
                                                    r"which customers", r"best customers"]),
    "priority": ({"support": "t.priority"}, "priority", [r"by priority", r"priority"]),
}


@dataclass
class ParsedQuestion:
    metric: str = "revenue"
    dims: list[str] = field(default_factory=list)
    filters: list[str] = field(default_factory=list)
    filter_desc: list[str] = field(default_factory=list)
    top_n: int | None = None
    ascending: bool = False


def _find_metric(q: str) -> str:
    for key, (_, _, _, pats) in METRICS.items():
        if any(re.search(p, q) for p in pats):
            return key
    return "revenue"


def _shift_month(d: dt.date, n: int) -> dt.date:
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return dt.date(y, m + 1, 1)


def parse(question: str, data_end: dt.date) -> ParsedQuestion:
    q = question.lower()
    pq = ParsedQuestion(metric=_find_metric(q))
    domain = METRICS[pq.metric][0]
    date_col = DOMAIN[domain]["date"]

    for key, (exprs, _, pats) in DIMENSIONS.items():
        if domain in exprs and any(re.search(p, q) for p in pats):
            pq.dims.append(key)
    # "compare X vs Y" over named values implies a breakdown on that dimension
    named_regions = [r for r in REGIONS if re.search(rf"\b{r}\b", q)]
    named_cats = [c for c in CATEGORIES if re.search(rf"\b{c}\b", q)]
    if len(named_regions) > 1 and "region" not in pq.dims:
        pq.dims.append("region")
    if len(named_cats) > 1 and domain == "sales" and "category" not in pq.dims:
        pq.dims.append("category")
    if "month" in pq.dims and "quarter" in pq.dims:
        pq.dims.remove("quarter")

    # filters
    if named_regions:
        pq.filters.append("r.name IN (" + ", ".join(f"'{r.title()}'" for r in named_regions) + ")")
        pq.filter_desc.append("region: " + ", ".join(r.title() for r in named_regions))
    if named_cats and domain == "sales":
        vals = ", ".join("'" + c.title() + "'" for c in named_cats)
        pq.filters.append(f"p.category IN ({vals})")
        pq.filter_desc.append("category: " + ", ".join(c.title() for c in named_cats))
    tcats = [c for c in TICKET_CATS if c in q]
    if tcats and domain == "support":
        pq.filters.append("t.category IN (" + ", ".join("'" + c.capitalize() + "'" for c in tcats) + ")")
    if domain == "marketing":
        chs = [c for c in MKT_CHANNELS if re.search(rf"\b{c}\b", q)]
        if chs:
            pq.filters.append("ms.channel IN (" + ", ".join(f"'{c.title()}'" for c in chs) + ")")
            pq.filter_desc.append("channel: " + ", ".join(c.title() for c in chs))
    if domain in ("sales", "customers"):
        segs = [s for s in SEGMENTS if re.search(rf"\b{s}\b", q)]
        if segs:
            pq.filters.append("c.segment IN (" + ", ".join("'" + ("SMB" if s == "smb" else s.title()) + "'"
                                                           for s in segs) + ")")

    # time filters
    m = re.search(r"last (\d+) months?", q) or re.search(r"past (\d+) months?", q)
    month_names = {n.lower(): i for i, n in enumerate(calendar.month_name) if n}
    month_abbr = {n.lower(): i for i, n in enumerate(calendar.month_abbr) if n}
    years = [int(y) for y in re.findall(r"\b(20\d\d)\b", q)]
    named_month = next((i for n, i in {**month_abbr, **month_names}.items() if re.search(rf"\b{n}\b", q)), None)
    if m:
        n = max(1, int(m.group(1)))
        # the latest month counts as one of the n months
        latest = data_end.replace(day=1)
        y, mo = latest.year, latest.month - (n - 1)
        while mo <= 0:
            mo += 12
            y -= 1
        start = dt.date(y, mo, 1)
        pq.filters.append(f"{date_col} >= DATE '{start}'")
        pq.filter_desc.append(f"last {n} months")
    elif "last month" in q or "previous month" in q:
        latest = data_end.replace(day=1)
        prev = (latest - dt.timedelta(days=1)).replace(day=1)
        pq.filters.append(f"{date_col} >= DATE '{prev}' AND {date_col} < DATE '{latest}'")
        pq.filter_desc.append(prev.strftime("%B %Y"))
    elif "this month" in q or "current month" in q:
        latest = data_end.replace(day=1)
        pq.filters.append(f"{date_col} >= DATE '{latest}'")
        pq.filter_desc.append(latest.strftime("%B %Y"))
    elif named_month and "month" not in pq.dims:
        yr = years[0] if years else (data_end.year if named_month <= data_end.month else data_end.year - 1)
        start = dt.date(yr, named_month, 1)
        end = (start.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
        if re.search(r"\b(why|what happened|drop|dropped|fell|decline|spike|jump|increase|decrease|change)", q):
            # diagnostic question: show the months around the period so the change is visible
            win_start = _shift_month(start, -3)
            win_end = _shift_month(start, 3)
            pq.dims.insert(0, "month")
            pq.filters.append(f"{date_col} >= DATE '{win_start}' AND {date_col} < DATE '{win_end}'")
            pq.filter_desc.append(f"{win_start.strftime('%b %Y')} – {_shift_month(win_end, -1).strftime('%b %Y')}")
        else:
            pq.filters.append(f"{date_col} >= DATE '{start}' AND {date_col} < DATE '{end}'")
            pq.filter_desc.append(start.strftime("%B %Y"))
    elif years:
        if len(years) == 1:
            pq.filters.append(f"EXTRACT(YEAR FROM {date_col}) = {years[0]}")
            pq.filter_desc.append(str(years[0]))
        else:
            pq.filters.append(f"EXTRACT(YEAR FROM {date_col}) IN ({', '.join(map(str, years))})")
            if not pq.dims:
                pq.dims.append("month")
    elif "this year" in q or "ytd" in q or "year to date" in q:
        pq.filters.append(f"EXTRACT(YEAR FROM {date_col}) = {data_end.year}")
        pq.filter_desc.append(f"{data_end.year} YTD")

    # top / bottom N
    mt = re.search(r"\b(top|best|highest|largest|biggest)\s*(\d+)?", q)
    mb = re.search(r"\b(bottom|worst|lowest|smallest|least)\s*(\d+)?", q)
    if mt or mb:
        mm = mt or mb
        pq.top_n = int(mm.group(2)) if mm.group(2) else 5
        pq.ascending = bool(mb and not mt)
        if not pq.dims:
            pq.dims.append("product" if domain == "sales" else "region")
    return pq


def build_sql(pq: ParsedQuestion) -> str:
    domain, expr, alias, _ = METRICS[pq.metric]
    dims = [d for d in pq.dims if domain in DIMENSIONS[d][0]][:2]
    select = [f"{DIMENSIONS[d][0][domain]} AS {DIMENSIONS[d][1]}" for d in dims]
    select.append(f"{expr} AS {alias}")
    sql = "SELECT " + ", ".join(select) + " " + DOMAIN[domain]["from"]
    if pq.filters:
        sql += " WHERE " + " AND ".join(pq.filters)
    if dims:
        sql += " GROUP BY " + ", ".join(str(i + 1) for i in range(len(dims)))
        time_dims = [i for i, d in enumerate(dims) if d in ("month", "quarter")]
        if pq.top_n:
            sql += f" ORDER BY {alias} {'ASC' if pq.ascending else 'DESC'} NULLS LAST LIMIT {pq.top_n}"
        elif time_dims:
            sql += " ORDER BY " + ", ".join(str(i + 1) for i in range(len(dims)))
        else:
            sql += f" ORDER BY {alias} DESC NULLS LAST"
    return sql


def question_to_sql(question: str, data_end: dt.date) -> tuple[str, ParsedQuestion]:
    pq = parse(question, data_end)
    return build_sql(pq), pq


def classify_intent(question: str) -> str:
    q = question.lower()
    if re.fullmatch(r"\s*(hi|hello|hey|thanks|thank you|ok|cool)[!. ]*", q):
        return "smalltalk"
    knowledge = re.search(r"\b(policy|policies|strategy|target|threshold|definition|define|defined|meaning|"
                          r"what is (a|an|the)? ?(kpi|cpl|aov|csat)|incident|playbook|guideline|who is|"
                          r"how (do|should) we calculate)\b", q)
    data = re.search(r"\b(how much|how many|show|list|total|trend|compare|top|by|which|revenue|sales|orders|"
                      r"rate|spend|tickets|growth|grew|drop|fell|increase|decrease|performance|month|year)\b", q)
    why = re.search(r"\b(why|cause|reason|explain|what happened|recommend|should we|what should|improve)\b", q)
    breakdown = re.search(r"\b(by|per|each|trend|monthly|compare|vs|top|show|list|how much|how many|20\d\d|"
                          r"last|this (month|year)|are we|did we|current)\b", q)
    if knowledge and not why and not breakdown:
        return "knowledge"
    if knowledge and not data:
        return "knowledge"
    if why or (knowledge and data):
        return "hybrid"
    return "data"


FOLLOW_UP = re.compile(r"^\s*(what about|how about|and|only|just|same (for|but)|now (for|show)|what if)\b", re.I)


def merge_follow_up(question: str, history: list[dict]) -> str:
    """Resolve short follow-ups ("what about the West?") against the previous question, without an LLM."""
    if not history or not FOLLOW_UP.search(question):
        return question
    prev = history[-1].get("standalone_question") or history[-1].get("question", "")
    return f"{prev} ({FOLLOW_UP.sub('', question).strip(' ?.')})"
