from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass

YAHOO_CHART_URL = (
    "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
    "?interval=1m&range=1d&includePrePost=true"
)
YAHOO_HISTORY_URL = (
    "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
    "?interval=1d&range=1y"
)


@dataclass
class Quote:
    ticker: str
    price: float
    prev_close: float
    change_pct: float
    session: str  # "Pre-market", "Regular", "After-hours"
    volume: int | None = None
    currency: str = "USD"
    company_name: str = ""
    change_30m_pct: float | None = None  # sudden intraday velocity over last ~30 minutes


@dataclass
class HistoryMetrics:
    ticker: str
    company_name: str
    price: float
    chg_1w_pct: float
    chg_1m_pct: float
    chg_3m_pct: float
    high_52w: float
    drawdown_52w_pct: float  # negative % off 52-week high


def fetch_quote(ticker: str) -> Quote | None:
    """Fetch live quote (incl. pre-market, after-hours, and 30m velocity) via Yahoo Finance."""
    if not ticker:
        return None
    symbol = urllib.parse.quote(ticker.strip().upper())
    url = YAHOO_CHART_URL.format(symbol=symbol)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None

    results = payload.get("chart", {}).get("result") or []
    if not results:
        return None

    result = results[0]
    meta = result.get("meta") or {}
    prev_close = meta.get("chartPreviousClose") or meta.get("previousClose")
    reg_price = meta.get("regularMarketPrice")

    timestamps = result.get("timestamp") or []
    closes = ((result.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []

    # Collect valid (timestamp, close) points for latest price & 30-min velocity
    valid_points: list[tuple[int, float]] = [
        (int(ts), float(px))
        for ts, px in zip(timestamps, closes)
        if ts is not None and px is not None
    ]

    latest_price = valid_points[-1][1] if valid_points else None
    latest_ts = valid_points[-1][0] if valid_points else None

    price = latest_price if latest_price is not None else (float(reg_price) if reg_price is not None else None)
    if price is None or not prev_close:
        return None

    prev_close = float(prev_close)
    change_pct = ((price - prev_close) / prev_close) * 100.0 if prev_close else 0.0

    # Compute 30-minute velocity if intraday bars span at least 15 minutes
    change_30m_pct: float | None = None
    if latest_ts is not None and len(valid_points) >= 5:
        target_ts = latest_ts - 30 * 60
        ref_price: float | None = None
        for ts, px in reversed(valid_points[:-1]):
            if ts <= target_ts:
                ref_price = px
                break
        # Only use if the reference bar is reasonably recent (within 60 min — avoids stale overnight gap)
        if ref_price is not None and ref_price > 0:
            # Find timestamp of that reference bar
            ref_ts = next((ts for ts, _ in reversed(valid_points[:-1]) if ts <= target_ts), None)
            if ref_ts is not None and (latest_ts - ref_ts) <= 65 * 60:
                change_30m_pct = ((price - ref_price) / ref_price) * 100.0

    # Determine trading session from tradingPeriods
    session = "Regular"
    tp = meta.get("currentTradingPeriod") or {}
    if latest_ts is not None:
        pre = tp.get("pre") or {}
        post = tp.get("post") or {}
        if pre.get("start") and pre.get("end") and pre["start"] <= latest_ts < pre["end"]:
            session = "Pre-market"
        elif post.get("start") and post.get("end") and post["start"] <= latest_ts <= post["end"]:
            session = "After-hours"

    volume = meta.get("regularMarketVolume")
    if volume is not None:
        try:
            volume = int(volume)
        except Exception:
            volume = None

    company_name = str(meta.get("shortName") or meta.get("longName") or "").strip()

    return Quote(
        ticker=ticker.upper(),
        price=price,
        prev_close=prev_close,
        change_pct=change_pct,
        session=session,
        volume=volume,
        currency=str(meta.get("currency") or "USD"),
        company_name=company_name,
        change_30m_pct=change_30m_pct,
    )


def fetch_history_metrics(ticker: str) -> HistoryMetrics | None:
    """Fetch 1W, 1M, 3M returns and drawdown from 52-week high via Yahoo Finance."""
    if not ticker:
        return None
    symbol = urllib.parse.quote(ticker.strip().upper())
    url = YAHOO_HISTORY_URL.format(symbol=symbol)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None

    results = payload.get("chart", {}).get("result") or []
    if not results:
        return None
    result = results[0]
    meta = result.get("meta") or {}
    quote_block = ((result.get("indicators") or {}).get("quote") or [{}])[0]
    closes = [float(c) for c in (quote_block.get("close") or []) if c is not None]
    highs = [float(h) for h in (quote_block.get("high") or []) if h is not None]

    if len(closes) < 6:
        return None

    cur = closes[-1]
    if cur <= 0:
        return None

    def _pct_ago(days_back: int) -> float:
        idx = max(0, len(closes) - 1 - days_back)
        base = closes[idx]
        return ((cur - base) / base) * 100.0 if base > 0 else 0.0

    # Crypto trades 7d/week; equities trade ~5d/week
    is_crypto = ticker.upper().endswith("-USD")
    w1_bars = 7 if is_crypto else 5
    m1_bars = 30 if is_crypto else 21
    m3_bars = 90 if is_crypto else 63

    high_52w = max(highs) if highs else max(closes)
    if cur > high_52w:
        high_52w = cur
    drawdown = ((cur - high_52w) / high_52w) * 100.0 if high_52w > 0 else 0.0

    return HistoryMetrics(
        ticker=ticker.upper(),
        company_name=str(meta.get("shortName") or meta.get("longName") or ticker.upper()).strip(),
        price=cur,
        chg_1w_pct=_pct_ago(w1_bars),
        chg_1m_pct=_pct_ago(m1_bars),
        chg_3m_pct=_pct_ago(m3_bars),
        high_52w=high_52w,
        drawdown_52w_pct=drawdown,
    )


def format_volume(vol: int | None) -> str:
    if not vol:
        return ""
    if vol >= 1_000_000_000:
        return f"{vol / 1_000_000_000:.2f}B"
    if vol >= 1_000_000:
        return f"{vol / 1_000_000:.1f}M"
    if vol >= 1_000:
        return f"{vol / 1_000:.0f}K"
    return str(vol)
