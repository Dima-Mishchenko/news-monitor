from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass

YAHOO_CHART_URL = (
    "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
    "?interval=1m&range=1d&includePrePost=true"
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


def fetch_quote(ticker: str) -> Quote | None:
    """Fetch live quote (including pre-market & after-hours) via free Yahoo Finance chart API."""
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

    # Determine latest available price including extended hours from 1m closes
    timestamps = result.get("timestamp") or []
    closes = ((result.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    latest_price = None
    latest_ts = None
    for ts, px in zip(reversed(timestamps), reversed(closes)):
        if px is not None:
            latest_price = float(px)
            latest_ts = int(ts)
            break

    price = latest_price if latest_price is not None else (float(reg_price) if reg_price is not None else None)
    if price is None or not prev_close:
        return None

    prev_close = float(prev_close)
    change_pct = ((price - prev_close) / prev_close) * 100.0 if prev_close else 0.0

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
