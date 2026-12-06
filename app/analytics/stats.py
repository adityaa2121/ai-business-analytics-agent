"""Generic trend and anomaly detection over query results (pandas DataFrames)."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

TIME_HINTS = ("date", "month", "week", "day", "period", "year", "quarter", "time")


def detect_time_column(df: pd.DataFrame) -> str | None:
    for c in df.columns:
        if any(h in c.lower() for h in TIME_HINTS):
            try:
                parsed = pd.to_datetime(df[c], errors="coerce")
            except Exception:
                continue
            if parsed.notna().mean() > 0.9:
                return c
    return None


def numeric_columns(df: pd.DataFrame, exclude: tuple[str, ...] = ()) -> list[str]:
    out = []
    for c in df.columns:
        if c in exclude or c.lower().endswith("_id") or c.lower() == "id":
            continue
        s = pd.to_numeric(df[c], errors="coerce")
        if s.notna().mean() > 0.9:
            out.append(c)
    return out


def category_columns(df: pd.DataFrame, exclude: tuple[str, ...] = ()) -> list[str]:
    nums = set(numeric_columns(df))
    return [c for c in df.columns if c not in exclude and c not in nums and df[c].nunique() <= 50]


def _robust_z(values: np.ndarray) -> tuple[np.ndarray, float, float]:
    med = float(np.median(values))
    mad = float(np.median(np.abs(values - med))) * 1.4826
    if mad == 0:
        mad = float(np.std(values)) or 1.0
    return (values - med) / mad, med, mad


def series_trend(values: list[float], labels: list[str]) -> dict | None:
    """Linear-regression trend plus period-over-period change for one ordered series."""
    y = np.asarray(values, dtype=float)
    n = len(y)
    if n < 3 or np.allclose(y, 0):
        return None
    x = np.arange(n)
    slope, intercept = np.polyfit(x, y, 1)
    mean = float(np.mean(y)) or 1.0
    pred = slope * x + intercept
    ss_res = float(np.sum((y - pred) ** 2))
    ss_tot = float(np.sum((y - y.mean()) ** 2)) or 1.0
    r2 = 1 - ss_res / ss_tot
    slope_pct = slope / abs(mean) * 100
    direction = "flat"
    if abs(slope_pct) >= 1 and r2 >= 0.2:
        direction = "increasing" if slope > 0 else "decreasing"
    last, prev = float(y[-1]), float(y[-2])
    first = float(y[0])
    out = {
        "points": n,
        "start": {"label": labels[0], "value": round(first, 2)},
        "end": {"label": labels[-1], "value": round(last, 2)},
        "slope_per_period": round(float(slope), 2),
        "slope_pct_of_mean": round(float(slope_pct), 2),
        "r2": round(float(r2), 3),
        "direction": direction,
        "last_change_pct": round((last - prev) / abs(prev) * 100, 1) if prev else None,
        "total_change_pct": round((last - first) / abs(first) * 100, 1) if first else None,
        "peak": {"label": labels[int(np.argmax(y))], "value": round(float(np.max(y)), 2)},
        "trough": {"label": labels[int(np.argmin(y))], "value": round(float(np.min(y)), 2)},
    }
    if n >= 13:  # year-over-year on the last point for monthly data
        yoy_prev = float(y[-13])
        out["yoy_change_pct"] = round((last - yoy_prev) / abs(yoy_prev) * 100, 1) if yoy_prev else None
    return out


def series_anomalies(values: list[float], labels: list[str], threshold: float = 3.0, window: int = 6,
                     min_dev_pct: float = 10.0, skip_first: int = 2) -> list[dict]:
    """Flag points that deviate strongly from a local (rolling-median) baseline using a robust z-score
    on the residuals. Works for seasonal-ish monthly business data without fitting a full model."""
    y = pd.Series(values, dtype=float)
    if len(y) < 6:
        return []
    baseline = y.rolling(window, center=True, min_periods=3).median()
    resid = (y - baseline).to_numpy()
    mask = ~np.isnan(resid)
    z = np.full(len(y), np.nan)
    z[mask] = _robust_z(resid[mask])[0]
    out = []
    for i, zi in enumerate(z):
        if i < skip_first or math.isnan(zi) or abs(zi) < threshold:
            continue
        exp = float(baseline.iloc[i])
        val = float(y.iloc[i])
        dev = (val - exp) / abs(exp) * 100 if exp else None
        if dev is not None and abs(dev) < min_dev_pct:  # ignore statistically odd but immaterial blips
            continue
        out.append({
            "label": labels[i], "value": round(val, 2), "expected": round(exp, 2),
            "deviation_pct": round(dev, 1) if dev is not None else None,
            "z_score": round(float(zi), 2), "direction": "spike" if val > exp else "drop",
        })
    return out


def group_outliers(df: pd.DataFrame, cat: str, metric: str, threshold: float = 2.5) -> list[dict]:
    """Outliers among categories (no time axis), e.g. one region with unusually low CSAT."""
    vals = pd.to_numeric(df[metric], errors="coerce").to_numpy(dtype=float)
    if len(vals) < 4:
        return []
    z, med, _ = _robust_z(vals)
    res = []
    for i, zi in enumerate(z):
        if abs(zi) >= threshold:
            res.append({"label": str(df[cat].iloc[i]), "value": round(float(vals[i]), 2), "expected": round(med, 2),
                        "deviation_pct": round((vals[i] - med) / abs(med) * 100, 1) if med else None,
                        "z_score": round(float(zi), 2), "direction": "high" if zi > 0 else "low"})
    return res


def analyze_dataframe(df: pd.DataFrame) -> dict:
    """Auto-analysis of an arbitrary query result: summary stats, trends, anomalies, top contributors."""
    result: dict = {"row_count": int(len(df)), "trends": [], "anomalies": [], "top_contributors": [], "summary": {}}
    if df.empty:
        return result
    tcol = detect_time_column(df)
    cats = category_columns(df, exclude=(tcol,) if tcol else ())
    nums = numeric_columns(df, exclude=(tcol,) if tcol else ())
    result["time_column"] = tcol
    result["category_columns"] = cats
    result["metric_columns"] = nums

    for m in nums[:4]:
        s = pd.to_numeric(df[m], errors="coerce")
        result["summary"][m] = {"total": round(float(s.sum()), 2), "mean": round(float(s.mean()), 2),
                                "min": round(float(s.min()), 2), "max": round(float(s.max()), 2)}

    if tcol and nums:
        d = df.copy()
        d["_t"] = pd.to_datetime(d[tcol], errors="coerce")
        d = d.sort_values("_t")
        groups = [(None, d)]
        if cats:
            g = cats[0]
            if d[g].nunique() <= 12:
                groups = [(str(k), sub) for k, sub in d.groupby(g, sort=False)]
        for gname, sub in groups:
            for m in nums[:3]:
                agg = sub.groupby("_t")[m].sum(numeric_only=False)
                agg = pd.to_numeric(agg, errors="coerce").dropna()
                labels = [t.strftime("%Y-%m-%d") if t.day != 1 else t.strftime("%Y-%m") for t in agg.index]
                vals = agg.tolist()
                tr = series_trend(vals, labels)
                name = f"{m}" + (f" [{gname}]" if gname else "")
                if tr:
                    result["trends"].append({"series": name, **tr})
                for a in series_anomalies(vals, labels):
                    result["anomalies"].append({"series": name, **a})
    elif cats and nums:
        c, m = cats[0], nums[0]
        s = pd.to_numeric(df[m], errors="coerce")
        total = float(s.sum())
        top = df.assign(_v=s).sort_values("_v", ascending=False).head(5)
        result["top_contributors"] = [
            {"label": str(r[c]), "value": round(float(r["_v"]), 2),
             "share_pct": round(float(r["_v"]) / total * 100, 1) if total else None}
            for _, r in top.iterrows()
        ]
        for a in group_outliers(df, c, m):
            result["anomalies"].append({"series": m, **a})
    result["anomalies"].sort(key=lambda a: -abs(a["z_score"]))
    return result
