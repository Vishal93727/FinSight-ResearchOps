"""Deterministic calculations used by agent tools. Pure functions, no I/O. Every method is labelled so a
report never presents a heuristic as something stronger than it is."""
from __future__ import annotations

import difflib
import math
import re
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from finsight.agentic.pit import Bar, Observation, as_of


# ------------------------------------------------------------------ technicals
def sma(values: Sequence[float], n: int) -> float | None:
    return sum(values[-n:]) / n if len(values) >= n else None


def ema(values: Sequence[float], n: int) -> float | None:
    if len(values) < n:
        return None
    k, e = 2 / (n + 1), sum(values[:n]) / n
    for v in values[n:]:
        e = v * k + e * (1 - k)
    return e


def rsi(values: Sequence[float], n: int = 14) -> float | None:
    if len(values) <= n:
        return None
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = values[i] - values[i - 1]
        gains, losses = gains + max(d, 0), losses + max(-d, 0)
    ag, al = gains / n, losses / n
    for i in range(n + 1, len(values)):
        d = values[i] - values[i - 1]
        ag, al = (ag * (n - 1) + max(d, 0)) / n, (al * (n - 1) + max(-d, 0)) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def max_drawdown(values: Sequence[float]) -> float:
    peak, worst = -math.inf, 0.0
    for v in values:
        peak = max(peak, v)
        worst = min(worst, v / peak - 1)
    return worst


def technical_indicators(bars: Sequence[Bar]) -> dict:
    closes = [b.close for b in bars]
    rets = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
    vol = None
    if len(rets) >= 20:
        tail = rets[-20:]
        mu = sum(tail) / 20
        vol = math.sqrt(sum((r - mu) ** 2 for r in tail) / 19) * math.sqrt(252)
    return {"method": "descriptive_technical_v1 (descriptive only; not a forecast)", "observations": len(closes),
            "last_close": closes[-1] if closes else None, "sma_20": sma(closes, 20), "sma_50": sma(closes, 50), "sma_200": sma(closes, 200),
            "ema_12": ema(closes, 12), "ema_26": ema(closes, 26), "rsi_14": rsi(closes), "annualised_vol_20d": vol,
            "return_5d": closes[-1] / closes[-6] - 1 if len(closes) > 5 else None,
            "return_20d": closes[-1] / closes[-21] - 1 if len(closes) > 20 else None,
            "max_drawdown": max_drawdown(closes) if closes else None}


# ------------------------------------------------------------------ calendar (NYSE regular sessions)
def _easter(year: int) -> date:
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    el = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * el) // 451
    month, day = divmod(h + el - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7 + 7 * (n - 1))
    return d


def _last_weekday(year: int, month: int, weekday: int) -> date:
    d = date(year, month + 1, 1) - timedelta(days=1) if month < 12 else date(year, 12, 31)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _observed(d: date) -> date:
    return d - timedelta(days=1) if d.weekday() == 5 else d + timedelta(days=1) if d.weekday() == 6 else d


def nyse_holidays(year: int) -> set[date]:
    hol = {_nth_weekday(year, 1, 0, 3), _nth_weekday(year, 2, 0, 3), _easter(year) - timedelta(days=2), _last_weekday(year, 5, 0),
           _observed(date(year, 7, 4)), _nth_weekday(year, 9, 0, 1), _nth_weekday(year, 11, 3, 4), _observed(date(year, 12, 25))}
    if year >= 2022:
        hol.add(_observed(date(year, 6, 19)))
    ny = _observed(date(year, 1, 1))
    if ny.year == year:                 # Jan 1 on a Saturday is not observed on the prior Friday
        hol.add(ny)
    return hol


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in nyse_holidays(d.year)


def market_status(now: datetime) -> dict:
    et = now.astimezone(ZoneInfo("America/New_York"))
    trading = is_trading_day(et.date())
    open_now = trading and (9, 30) <= (et.hour, et.minute) < (16, 0)
    nxt = et.date() + timedelta(days=1)
    while not is_trading_day(nxt):
        nxt += timedelta(days=1)
    return {"exchange": "NYSE/Nasdaq regular session", "is_open": open_now, "is_trading_day": trading, "local_time_et": et.isoformat(),
            "next_trading_day": nxt.isoformat(), "note": "early-close days (e.g. day after Thanksgiving) are not modelled"}


# ------------------------------------------------------------------ fundamentals
def latest_by_period(obs: Sequence[Observation], cutoff: datetime, label: str) -> list[Observation]:
    return as_of([o for o in obs if o.field == label], cutoff)


def annual_series(obs: Sequence[Observation], cutoff: datetime, label: str) -> dict[str, float]:
    """Latest known value per period end, keeping only roughly-annual (Dec-quarter-agnostic) distinct period ends."""
    return {o.event_time.date().isoformat(): float(o.value) for o in latest_by_period(obs, cutoff, label) if isinstance(o.value, (int, float))}


def growth(series: dict[str, float]) -> dict:
    keys = sorted(series)
    out: dict = {"periods": keys[-8:]}
    if len(keys) >= 2 and series[keys[-2]]:
        out["latest_vs_previous_period"] = series[keys[-1]] / series[keys[-2]] - 1
    for k in reversed(keys[:-1]):
        d0, d1 = date.fromisoformat(k), date.fromisoformat(keys[-1])
        if 350 <= (d1 - d0).days <= 380 and series[k]:
            out["year_over_year"] = series[keys[-1]] / series[k] - 1
            break
    return out


def safe_div(a: float | None, b: float | None) -> float | None:
    return None if a is None or b in (None, 0) else a / b


def ratios(latest: dict[str, float | None], price: float | None = None) -> dict:
    g = latest.get
    shares = g("shares_outstanding")
    mcap = price * shares if price and shares else None
    return {"gross_margin": safe_div(g("gross_profit"), g("revenue")), "operating_margin": safe_div(g("operating_income"), g("revenue")),
            "net_margin": safe_div(g("net_income"), g("revenue")), "return_on_equity": safe_div(g("net_income"), g("equity")),
            "return_on_assets": safe_div(g("net_income"), g("total_assets")), "debt_to_equity": safe_div(g("long_term_debt"), g("equity")),
            "liabilities_to_assets": safe_div(g("total_liabilities"), g("total_assets")),
            "free_cash_flow": (g("operating_cash_flow") - abs(g("capex") or 0)) if g("operating_cash_flow") is not None else None,
            "market_cap": mcap, "price_to_earnings": safe_div(price, g("eps_diluted")), "price_to_sales": safe_div(mcap, g("revenue")),
            "note": "ratios mix the latest known values of each item; annual vs quarterly periods are not harmonised"}


# ------------------------------------------------------------------ macro
def changes(values: Sequence[Observation]) -> dict:
    vals = [(o.event_time, float(o.value)) for o in sorted(values, key=lambda o: o.event_time) if isinstance(o.value, (int, float))]
    if len(vals) < 2:
        return {"observations": len(vals)}
    last_t, last = vals[-1]
    prev = vals[-2][1]
    out = {"observations": len(vals), "latest": last, "latest_date": last_t.date().isoformat(), "change": last - prev,
           "pct_change": last / prev - 1 if prev else None}
    for t, v in reversed(vals[:-1]):
        if 350 <= (last_t - t).days <= 380:
            out["year_over_year_pct"] = last / v - 1 if v else None
            break
    return out


def regression(x: Sequence[float], y: Sequence[float]) -> dict:
    n = min(len(x), len(y))
    if n < 8:
        return {"observations": n, "error": "too few aligned observations (need at least 8)"}
    x, y = list(x[:n]), list(y[:n])
    mx, my = sum(x) / n, sum(y) / n
    sxx = sum((a - mx) ** 2 for a in x)
    sxy = sum((a - mx) * (b - my) for a, b in zip(x, y))
    syy = sum((b - my) ** 2 for b in y)
    if sxx == 0 or syy == 0:
        return {"observations": n, "error": "no variation"}
    return {"observations": n, "beta": sxy / sxx, "correlation": sxy / math.sqrt(sxx * syy), "method": "ols_descriptive (association, not causation)"}


def aligned_returns(a: Sequence[Bar], b: Sequence[Bar]) -> tuple[list[float], list[float]]:
    bm = {x.timestamp.date(): x.close for x in b}
    pa = [(x.timestamp.date(), x.close) for x in a if x.timestamp.date() in bm]
    ra = [pa[i][1] / pa[i - 1][1] - 1 for i in range(1, len(pa))]
    rb = [bm[pa[i][0]] / bm[pa[i - 1][0]] - 1 for i in range(1, len(pa))]
    return ra, rb


# ------------------------------------------------------------------ text analysis (deterministic, labelled)
EVENT_RULES = {
    "EARNINGS": ("earnings", "quarterly results", "eps", "revenue beat", "missed estimates", "beats estimates"),
    "GUIDANCE": ("guidance", "outlook", "raises forecast", "cuts forecast", "lowers forecast"),
    "M_AND_A": ("acquire", "acquisition", "merger", "takeover", "buyout"),
    "LEGAL_REGULATORY": ("lawsuit", "investigation", "sec probe", "fine", "settlement", "antitrust", "subpoena"),
    "MANAGEMENT": ("ceo", "cfo", "resigns", "steps down", "appoints"),
    "CAPITAL_RETURN": ("dividend", "buyback", "repurchase"),
    "ANALYST_ACTION": ("upgrade", "downgrade", "price target"),
    "PRODUCT": ("launch", "recall", "approval", "fda"),
}
POSITIVE = ("beat", "beats", "raises", "record", "growth", "upgrade", "surge", "strong", "expands", "outperform", "approval")
NEGATIVE = ("miss", "misses", "cuts", "lowers", "decline", "downgrade", "plunge", "weak", "lawsuit", "investigation", "recall", "resigns", "fine", "risk")


def classify_event(text: str) -> dict:
    low = text.lower()
    labels = [k for k, words in EVENT_RULES.items() if any(w in low for w in words)]
    return {"method": "keyword_rule_v1 (keyword match; not a language model)", "labels": labels or ["UNCLASSIFIED"]}


def polarity(text: str) -> str:
    low = text.lower()
    pos, neg = sum(w in low for w in POSITIVE), sum(w in low for w in NEGATIVE)
    return "BULLISH" if pos > neg else "BEARISH" if neg > pos else "NEUTRAL"


_TICKER = re.compile(r"(?:\$|\b)([A-Z]{2,5})\b")
_STOP = {"THE", "AND", "FOR", "CEO", "CFO", "USD", "SEC", "ETF", "GDP", "CPI", "EPS", "IPO", "FDA", "NYSE", "INC", "LLC", "ALL", "NEW", "ARE", "BUT"}
_ORG = re.compile(r"\b([A-Z][a-zA-Z&]+(?:\s+(?:[A-Z][a-zA-Z&]+|Inc\.?|Corp\.?|Ltd\.?|Co\.?)){1,3})")


def extract_entities(text: str) -> dict:
    return {"method": "regex_v1 (pattern match; may miss or mislabel)",
            "tickers": sorted({m for m in _TICKER.findall(text) if m not in _STOP}), "organisations": sorted(set(_ORG.findall(text)))[:30]}


_NUM = re.compile(r"-?\$?\d[\d,]*\.?\d*\s?(?:%|billion|million|bn|m)?", re.I)


def numbers_in(text: str) -> set[str]:
    return {re.sub(r"[\s,$]", "", n.lower()) for n in _NUM.findall(text)}


def lexical_support(claim: str, evidence: str) -> dict:
    """Is the claim's content actually present in the evidence? Lexical overlap plus number agreement, NOT semantic NLI."""
    toks = lambda s: {t for t in re.findall(r"[a-z0-9]+", s.lower()) if len(t) > 3}  # noqa: E731
    ct, et = toks(claim), toks(evidence)
    overlap = len(ct & et) / len(ct) if ct else 0.0
    cn, en = numbers_in(claim), numbers_in(evidence)
    missing_numbers = sorted(n for n in cn if n and n not in en)
    verdict = "SUPPORTED" if overlap >= 0.6 and not missing_numbers else "WEAK" if overlap >= 0.35 else "UNSUPPORTED"
    return {"method": "lexical_overlap_v1 (not semantic entailment)", "overlap": round(overlap, 3), "numbers_not_in_evidence": missing_numbers, "verdict": verdict}


def find_conflicts(items: Sequence[dict]) -> list[dict]:
    """Flag evidence pairs about the same topic whose numbers or polarity disagree (heuristic)."""
    out = []
    for i, a in enumerate(items):
        for b in items[i + 1:]:
            ta, tb = set(re.findall(r"[a-z]{5,}", a["text"].lower())), set(re.findall(r"[a-z]{5,}", b["text"].lower()))
            shared = ta & tb
            if len(shared) < 4:
                continue
            na, nb = numbers_in(a["text"]), numbers_in(b["text"])
            pa, pb = polarity(a["text"]), polarity(b["text"])
            if {pa, pb} == {"BULLISH", "BEARISH"} or (na and nb and not (na & nb) and len(shared) >= 6):
                out.append({"evidence_ids": [a["evidence_id"], b["evidence_id"]], "reason": "opposite polarity" if {pa, pb} == {"BULLISH", "BEARISH"} else "differing figures on a shared topic",
                            "shared_terms": sorted(shared)[:8]})
    return out


def paragraph_diff(old: str, new: str) -> dict:
    split = lambda t: [p.strip() for p in re.split(r"(?<=[.;])\s+", t) if len(p.strip()) > 30]  # noqa: E731
    o, n = split(old), split(new)
    so, sn = set(o), set(n)
    added, removed = [p for p in n if p not in so], [p for p in o if p not in sn]
    ratio = difflib.SequenceMatcher(None, old, new).quick_ratio() if old and new else 0.0
    return {"added": added[:25], "removed": removed[:25], "added_count": len(added), "removed_count": len(removed), "similarity": round(ratio, 3)}


def guidance_changes(prior: dict, current: dict) -> list[dict]:
    out = []
    for metric in sorted(set(prior) | set(current)):
        p, c = prior.get(metric), current.get(metric)
        if p is None or c is None:
            out.append({"metric": metric, "change": "ADDED" if p is None else "WITHDRAWN", "prior": p, "current": c})
            continue
        mid = lambda r: (r["low"] + r["high"]) / 2  # noqa: E731
        d = mid(c) - mid(p)
        out.append({"metric": metric, "change": "RAISED" if d > 0 else "LOWERED" if d < 0 else "UNCHANGED", "midpoint_delta": d, "prior": p, "current": c})
    return out


FORBIDDEN_FEATURE_WORDS = ("future", "next_", "forward", "lead_", "tomorrow", "target")


def leakage_check(features: Sequence[str], target: str, feature_dates: dict[str, str] | None = None, cutoff: str | None = None) -> dict:
    issues = []
    for f in features:
        if f == target:
            issues.append(f"feature {f!r} is the target itself")
        elif any(w in f.lower() for w in FORBIDDEN_FEATURE_WORDS):
            issues.append(f"feature {f!r} looks forward-looking by name")
        if feature_dates and cutoff and feature_dates.get(f, "") > cutoff:
            issues.append(f"feature {f!r} is only available after the cutoff {cutoff}")
    return {"passed": not issues, "issues": issues, "method": "name_and_date_rules_v1 (cannot detect leakage hidden inside a computation)"}


def feature_statistics(values: dict[str, Sequence[float]]) -> dict:
    out = {}
    for name, v in values.items():
        v = [x for x in v if x is not None and math.isfinite(x)]
        if not v:
            out[name] = {"count": 0}
            continue
        mu = sum(v) / len(v)
        sd = math.sqrt(sum((x - mu) ** 2 for x in v) / (len(v) - 1)) if len(v) > 1 else 0.0
        out[name] = {"count": len(v), "mean": mu, "std": sd, "min": min(v), "max": max(v)}
    return out


def utcnow() -> datetime:
    return datetime.now(UTC)


def drawdown_series(values: Sequence[float]) -> dict:
    """Peak-to-trough drawdown over a price or equity series (values must be positive)."""
    vals = [float(v) for v in values]
    if len(vals) < 2 or any(v <= 0 for v in vals):
        return {"max_drawdown": None, "current_drawdown": None, "note": "needs at least two positive values"}
    peak, worst, curve = vals[0], 0.0, []
    for v in vals:
        peak = max(peak, v)
        dd = v / peak - 1
        curve.append(dd)
        worst = min(worst, dd)
    return {"max_drawdown": worst, "current_drawdown": curve[-1], "observations": len(vals)}


def transaction_costs(notional: float, fee_bps: float = 5.0, slippage_bps: float = 5.0, side: str = "BUY") -> dict:
    """Linear cost estimate. An assumption-driven preview, not a fill simulation."""
    if notional < 0 or fee_bps < 0 or slippage_bps < 0:
        raise ValueError("notional and cost rates must be non-negative")
    fee, slip = notional * fee_bps / 1e4, notional * slippage_bps / 1e4
    return {"notional": notional, "fee": fee, "slippage": slip, "total_cost": fee + slip, "total_bps": fee_bps + slippage_bps, "side": side.upper(),
            "assumption": "linear basis-point model; real fills differ"}


def benchmark_comparison(returns: Sequence[float], benchmark: Sequence[float]) -> dict:
    """Excess return, tracking error and beta from aligned periodic returns."""
    import math
    n = min(len(returns), len(benchmark))
    if n < 3:
        return {"observations": n, "note": "needs at least three aligned observations"}
    r, b = [float(x) for x in returns[:n]], [float(x) for x in benchmark[:n]]
    diff = [x - y for x, y in zip(r, b, strict=True)]
    mean_d = sum(diff) / n
    te = math.sqrt(sum((d - mean_d) ** 2 for d in diff) / (n - 1))
    mb = sum(b) / n
    var_b = sum((y - mb) ** 2 for y in b) / (n - 1)
    mr = sum(r) / n
    beta = (sum((x - mr) * (y - mb) for x, y in zip(r, b, strict=True)) / (n - 1)) / var_b if var_b > 0 else None
    return {"observations": n, "mean_excess_return": mean_d, "tracking_error": te, "beta": beta, "information_ratio": (mean_d / te) if te > 0 else None,
            "note": "periodic, unannualised; descriptive statistics only"}


def liquidity_profile(bars: Sequence[Bar], window: int = 20) -> dict:
    recent = [b for b in bars[-window:] if b.volume is not None]
    if len(recent) < 5:
        return {"note": "needs at least five bars with volume", "observations": len(recent)}
    dollar = [b.close * float(b.volume or 0) for b in recent]
    avg_dv = sum(dollar) / len(dollar)
    avg_vol = sum(float(b.volume or 0) for b in recent) / len(recent)
    zero_days = sum(1 for b in recent if not b.volume)
    return {"window": len(recent), "average_volume": avg_vol, "average_dollar_volume": avg_dv, "zero_volume_days": zero_days,
            "flag": "THIN" if avg_dv < 1_000_000 or zero_days else "ADEQUATE", "note": "volume-based screen; not a market-impact model"}
