"""Create the schema and load a deterministic synthetic dataset for a fictional retailer, "BrightCart".

Run:  python -m app.seed [--force]

The data covers Jan 2025 – Nov 2026 and contains deliberate, realistic patterns so the agent has something to find:
  * steady growth with Q4 seasonality
  * "Smart Home" growing fast, "Office" declining
  * West region revenue drop in Aug 2026 (warehouse outage)
  * Electronics return-rate spike in Mar 2026 (defective earbuds batch)
  * Social ads spend spike in Sep 2026 with poor lead conversion
  * Shipping-delay support tickets surge in Oct 2026 with slow resolution
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
import logging

import numpy as np
from sqlalchemy import text

from app.db import get_engine

log = logging.getLogger(__name__)

START = dt.date(2025, 1, 1)
END = dt.date(2026, 11, 30)

DDL = """
CREATE TABLE IF NOT EXISTS regions (
    region_id   INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    country     TEXT NOT NULL,
    manager     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS customers (
    customer_id INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    segment     TEXT NOT NULL,
    region_id   INTEGER NOT NULL REFERENCES regions(region_id),
    city        TEXT NOT NULL,
    signup_date DATE NOT NULL
);
CREATE TABLE IF NOT EXISTS products (
    product_id  INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    category    TEXT NOT NULL,
    unit_price  NUMERIC(10,2) NOT NULL,
    unit_cost   NUMERIC(10,2) NOT NULL,
    launch_date DATE NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    order_id    INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
    region_id   INTEGER NOT NULL REFERENCES regions(region_id),
    order_date  DATE NOT NULL,
    channel     TEXT NOT NULL,
    status      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS order_items (
    order_item_id INTEGER PRIMARY KEY,
    order_id      INTEGER NOT NULL REFERENCES orders(order_id),
    product_id    INTEGER NOT NULL REFERENCES products(product_id),
    quantity      INTEGER NOT NULL,
    unit_price    NUMERIC(10,2) NOT NULL,
    discount      NUMERIC(4,3) NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS marketing_spend (
    id          INTEGER PRIMARY KEY,
    month       DATE NOT NULL,
    channel     TEXT NOT NULL,
    region_id   INTEGER NOT NULL REFERENCES regions(region_id),
    spend       NUMERIC(12,2) NOT NULL,
    impressions INTEGER NOT NULL,
    clicks      INTEGER NOT NULL,
    leads       INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS support_tickets (
    ticket_id        INTEGER PRIMARY KEY,
    customer_id      INTEGER NOT NULL REFERENCES customers(customer_id),
    created_date     DATE NOT NULL,
    category         TEXT NOT NULL,
    priority         TEXT NOT NULL,
    resolution_hours NUMERIC(8,1) NOT NULL,
    csat             INTEGER
);
CREATE INDEX IF NOT EXISTS ix_orders_date ON orders(order_date);
CREATE INDEX IF NOT EXISTS ix_orders_region ON orders(region_id);
CREATE INDEX IF NOT EXISTS ix_items_order ON order_items(order_id);
CREATE INDEX IF NOT EXISTS ix_items_product ON order_items(product_id);
CREATE INDEX IF NOT EXISTS ix_tickets_date ON support_tickets(created_date);
"""

TABLES_IN_DROP_ORDER = [
    "order_items", "orders", "support_tickets", "marketing_spend", "customers", "products", "regions",
]

REGIONS = [
    (1, "North", "USA", "Priya Natarajan"),
    (2, "South", "USA", "Marcus Bell"),
    (3, "East", "USA", "Elena Rossi"),
    (4, "West", "USA", "Daniel Okafor"),
    (5, "Central", "USA", "Sofia Lindqvist"),
]
REGION_WEIGHTS = np.array([0.22, 0.18, 0.24, 0.21, 0.15])
CITIES = {
    1: ["Chicago", "Minneapolis", "Detroit"],
    2: ["Atlanta", "Houston", "Miami"],
    3: ["New York", "Boston", "Philadelphia"],
    4: ["Los Angeles", "Seattle", "San Francisco"],
    5: ["Denver", "Kansas City", "Dallas"],
}

# name, category, price, cost, launch
PRODUCTS = [
    ("Aurora Wireless Earbuds", "Electronics", 89, 41, "2024-06-01"),
    ("Volt 65W Charger", "Electronics", 39, 14, "2024-01-01"),
    ("Pixel Pro Webcam", "Electronics", 129, 62, "2024-03-01"),
    ("Nimbus Bluetooth Speaker", "Electronics", 149, 70, "2024-09-01"),
    ("Lumen Smart Bulb 4-pack", "Smart Home", 59, 22, "2024-05-01"),
    ("Hearth Smart Thermostat", "Smart Home", 199, 96, "2024-10-01"),
    ("Sentry Video Doorbell", "Smart Home", 169, 78, "2025-02-01"),
    ("Echo Hub Mini", "Smart Home", 79, 33, "2025-06-01"),
    ("Ergo Mesh Office Chair", "Furniture", 289, 150, "2024-01-01"),
    ("Oak Standing Desk", "Furniture", 459, 260, "2024-01-01"),
    ("Nordic Bookshelf", "Furniture", 149, 72, "2024-04-01"),
    ("Premium Notebook Set", "Office", 24, 8, "2024-01-01"),
    ("Gel Pen 12-pack", "Office", 12, 4, "2024-01-01"),
    ("Laser Printer Toner", "Office", 69, 31, "2024-01-01"),
    ("Desk Organizer", "Office", 29, 11, "2024-01-01"),
    ("Trail Running Shoes", "Lifestyle", 119, 52, "2024-02-01"),
    ("Insulated Water Bottle", "Lifestyle", 32, 9, "2024-01-01"),
    ("Yoga Mat Pro", "Lifestyle", 59, 21, "2024-07-01"),
]

CATEGORY_TREND = {  # monthly multiplicative growth on top of company growth
    "Electronics": 1.000,
    "Smart Home": 1.035,
    "Furniture": 1.000,
    "Office": 0.975,
    "Lifestyle": 1.005,
}
SEASONALITY = {1: 0.85, 2: 0.82, 3: 0.92, 4: 0.95, 5: 0.98, 6: 0.97, 7: 0.96, 8: 1.0, 9: 1.0, 10: 1.05, 11: 1.32, 12: 1.45}

FIRST = ["Alex", "Sam", "Jordan", "Taylor", "Morgan", "Casey", "Riley", "Jamie", "Avery", "Quinn", "Drew", "Reese"]
LAST = ["Smith", "Patel", "Garcia", "Kim", "Nguyen", "Brown", "Lopez", "Chen", "Singh", "Miller", "Davis", "Khan"]
COMPANY = ["Labs", "Works", "Studio", "Partners", "Group", "Systems", "Co"]


def _months(start: dt.date, end: dt.date) -> list[dt.date]:
    out, d = [], start.replace(day=1)
    while d <= end:
        out.append(d)
        d = (d.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    return out


def _copy(conn, table: str, columns: list[str], rows) -> None:
    buf = io.StringIO()
    for r in rows:
        buf.write("\t".join("\\N" if v is None else str(v) for v in r) + "\n")
    buf.seek(0)
    raw = conn.connection.driver_connection  # psycopg3 connection
    with raw.cursor() as cur:
        with cur.copy(f"COPY {table} ({', '.join(columns)}) FROM STDIN") as cp:
            cp.write(buf.read())


def generate(rng: np.random.Generator):
    """Return dict of table -> (columns, rows)."""
    data: dict[str, tuple[list[str], list[tuple]]] = {}
    data["regions"] = (["region_id", "name", "country", "manager"], REGIONS)

    products = [
        (i + 1, n, c, f"{p:.2f}", f"{cst:.2f}", launch) for i, (n, c, p, cst, launch) in enumerate(PRODUCTS)
    ]
    data["products"] = (["product_id", "name", "category", "unit_price", "unit_cost", "launch_date"], products)

    # ---- customers ----
    n_customers = 4000
    segments = rng.choice(["Consumer", "SMB", "Enterprise"], size=n_customers, p=[0.72, 0.22, 0.06])
    regions = rng.choice([1, 2, 3, 4, 5], size=n_customers, p=REGION_WEIGHTS)
    span = (END - dt.date(2023, 6, 1)).days
    # signups skew later (company is growing)
    signup_offsets = (rng.beta(1.6, 1.0, size=n_customers) * span).astype(int)
    customers = []
    for i in range(n_customers):
        seg = segments[i]
        if seg == "Consumer":
            name = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
        else:
            name = f"{rng.choice(LAST)} {rng.choice(COMPANY)}"
        reg = int(regions[i])
        signup = dt.date(2023, 6, 1) + dt.timedelta(days=int(signup_offsets[i]))
        customers.append((i + 1, name, seg, reg, rng.choice(CITIES[reg]), signup.isoformat()))
    data["customers"] = (["customer_id", "name", "segment", "region_id", "city", "signup_date"], customers)
    cust_region = regions
    cust_signup = np.array([dt.date.fromisoformat(c[5]).toordinal() for c in customers])
    seg_weight = np.where(segments == "Enterprise", 4.0, np.where(segments == "SMB", 2.0, 1.0))

    # ---- orders & items ----
    orders, items = [], []
    oid, iid = 0, 0
    prod_cats = [p[2] for p in products]
    prod_price = np.array([float(p[3]) for p in products])
    prod_launch = np.array([dt.date.fromisoformat(p[5]).toordinal() for p in products])
    day = START
    m_index = 0
    cur_month = START.month
    while day <= END:
        if day.month != cur_month:
            cur_month = day.month
            m_index += 1
        base = 46 * (1.018 ** m_index) * SEASONALITY[day.month] * (1.12 if day.weekday() >= 5 else 1.0)
        n_orders = rng.poisson(base)
        eligible = np.where(cust_signup <= day.toordinal())[0]
        if len(eligible) == 0 or n_orders == 0:
            day += dt.timedelta(days=1)
            continue
        w = seg_weight[eligible]
        chosen = rng.choice(eligible, size=n_orders, p=w / w.sum())
        # product weights for the day
        pw = np.array([CATEGORY_TREND[c] ** m_index for c in prod_cats])
        pw = np.where(prod_launch <= day.toordinal(), pw, 0.0)
        pw = pw / pw.sum()
        for ci in chosen:
            reg = int(cust_region[ci])
            # Anomaly: West warehouse outage, Aug 2026 -> ~40% of West orders lost
            if reg == 4 and day.year == 2026 and day.month == 8 and rng.random() < 0.40:
                continue
            oid += 1
            channel = rng.choice(["online", "retail", "partner"], p=[0.58, 0.30, 0.12])
            n_lines = 1 + rng.poisson(0.9 if segments[ci] == "Consumer" else 1.8)
            prods = rng.choice(len(products), size=min(n_lines, len(products)), replace=False, p=pw)
            has_earbuds = 0 in prods
            r_ret = 0.035
            if has_earbuds and day.year == 2026 and day.month in (3, 4):
                r_ret = 0.45 if day.month == 3 else 0.20  # defective batch
            elif any(prod_cats[p] == "Electronics" for p in prods):
                r_ret = 0.06
            u = rng.random()
            status = "returned" if u < r_ret else ("cancelled" if u < r_ret + 0.02 else "completed")
            orders.append((oid, int(ci) + 1, reg, day.isoformat(), channel, status))
            for p in prods:
                iid += 1
                qty = int(1 + rng.poisson(0.4 if segments[ci] == "Consumer" else 3.0))
                disc = float(rng.choice([0, 0, 0, 0.05, 0.10, 0.15]))
                if day.month == 11 and day.day >= 20:
                    disc = max(disc, 0.20)  # Black Friday promo
                items.append((iid, oid, int(p) + 1, qty, f"{prod_price[p]:.2f}", f"{disc:.3f}"))
        day += dt.timedelta(days=1)
    data["orders"] = (["order_id", "customer_id", "region_id", "order_date", "channel", "status"], orders)
    data["order_items"] = (["order_item_id", "order_id", "product_id", "quantity", "unit_price", "discount"], items)

    # ---- marketing spend ----
    mk, mid = [], 0
    channels = {"Search": (9000, 0.031, 0.060), "Social": (7000, 0.012, 0.035), "Email": (2000, 0.045, 0.080),
                "Display": (5000, 0.006, 0.030), "Events": (4000, 0.020, 0.150)}
    for mi, month in enumerate(_months(START, END)):
        for ch, (base_spend, ctr, lead_rate) in channels.items():
            for reg, w in zip(range(1, 6), REGION_WEIGHTS):
                spend = base_spend * w * 5 * (1.012 ** mi) * SEASONALITY[month.month] * rng.normal(1, 0.08)
                lr = lead_rate
                if ch == "Social" and month == dt.date(2026, 9, 1):
                    spend *= 2.6  # influencer campaign blow-out
                    lr *= 0.45     # ...with poor lead quality
                cpm = {"Search": 18, "Social": 7, "Email": 2, "Display": 4, "Events": 60}[ch]
                impressions = int(spend / cpm * 1000 * rng.normal(1, 0.05))
                clicks = int(impressions * ctr * rng.normal(1, 0.06))
                leads = int(clicks * lr * rng.normal(1, 0.08))
                mid += 1
                mk.append((mid, month.isoformat(), ch, reg, f"{spend:.2f}", impressions, clicks, leads))
    data["marketing_spend"] = (
        ["id", "month", "channel", "region_id", "spend", "impressions", "clicks", "leads"], mk)

    # ---- support tickets ----
    tk, tid = [], 0
    cats = ["Shipping delay", "Product defect", "Billing", "Account access", "How-to question"]
    day = START
    while day <= END:
        n = rng.poisson(14 + 0.01 * (day - START).days)
        surge = day.year == 2026 and day.month == 10
        if surge:
            n += rng.poisson(16)
        eligible = np.where(cust_signup <= day.toordinal())[0]
        for _ in range(n):
            tid += 1
            p_cat = [0.22, 0.18, 0.2, 0.15, 0.25]
            if surge:
                p_cat = [0.55, 0.1, 0.12, 0.08, 0.15]
            if day.year == 2026 and day.month == 3:
                p_cat = [0.18, 0.40, 0.14, 0.1, 0.18]
            cat = rng.choice(cats, p=p_cat)
            prio = rng.choice(["low", "medium", "high"], p=[0.45, 0.4, 0.15])
            hrs = rng.gamma(2.0, 9.0) * (2.4 if (surge and cat == "Shipping delay") else 1.0)
            csat = int(np.clip(round(rng.normal(4.4 - hrs / 40, 0.7)), 1, 5)) if rng.random() < 0.7 else None
            tk.append((tid, int(rng.choice(eligible)) + 1, day.isoformat(), cat, prio, f"{hrs:.1f}", csat))
        day += dt.timedelta(days=1)
    data["support_tickets"] = (
        ["ticket_id", "customer_id", "created_date", "category", "priority", "resolution_hours", "csat"], tk)
    return data


def is_seeded() -> bool:
    with get_engine().connect() as conn:
        exists = conn.execute(text("SELECT to_regclass('public.orders') IS NOT NULL")).scalar()
        if not exists:
            return False
        return bool(conn.execute(text("SELECT EXISTS (SELECT 1 FROM orders)")).scalar())


def seed(force: bool = False) -> dict:
    if is_seeded() and not force:
        log.info("Database already seeded; skipping")
        return {"seeded": False}
    data = generate(np.random.default_rng(42))
    engine = get_engine()
    with engine.begin() as conn:
        if force:
            for t in TABLES_IN_DROP_ORDER:
                conn.execute(text(f"DROP TABLE IF EXISTS {t} CASCADE"))
        for stmt in DDL.split(";"):
            if stmt.strip():
                conn.execute(text(stmt))
        for table in ["regions", "products", "customers", "orders", "order_items", "marketing_spend",
                      "support_tickets"]:
            cols, rows = data[table]
            _copy(conn, table, cols, rows)
        conn.execute(text("ANALYZE"))
    counts = {t: len(rows) for t, (_, rows) in data.items()}
    log.info("Seeded: %s", counts)
    return {"seeded": True, "rows": counts}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="drop and recreate tables")
    print(seed(force=ap.parse_args().force))
