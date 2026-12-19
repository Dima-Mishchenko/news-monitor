from __future__ import annotations

import html
import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

from .feeds import NewsItem
from .filter import ScoredAlert, refine_with_gemini
from .market import Quote, fetch_quote

# Top 20 largest US-listed stocks by market cap (alert threshold default: >= 7%)
TOP_20_TICKERS: list[str] = [
    "NVDA", "AAPL", "MSFT", "AMZN", "GOOGL", "META", "AVGO", "TSLA", "BRK-B", "LLY",
    "WMT", "JPM", "V", "MA", "XOM", "ORCL", "NFLX", "COST", "JNJ", "PLTR",
]

# Next 80 largest US-listed stocks (Top 21-100; alert threshold default: >= 10%)
TOP_21_TO_100_TICKERS: list[str] = [
    "TSM", "ABBV", "HD", "BAC", "PG", "CVX", "KO", "GE", "TMUS", "CSCO",
    "AMD", "UNH", "PM", "WFC", "IBM", "CRM", "ABT", "LIN", "MCD", "MRK",
    "T", "MS", "GS", "RTX", "AXP", "INTU", "CAT", "PEP", "UBER", "QCOM",
    "TXN", "BKNG", "NOW", "ISRG", "DIS", "TMO", "SPGI", "BLK", "VZ", "SCHW",
    "BA", "AMGN", "C", "HON", "NEE", "PGR", "DHR", "SYK", "TJX", "LOW",
    "UNP", "ETN", "DE", "COP", "GILD", "PFE", "ADBE", "PANW", "CRWD", "APP",
    "ANET", "MU", "LRCX", "KLAC", "AMAT", "ADI", "SNPS", "CDNS", "SHOP", "SPOT",
    "MELI", "COIN", "HOOD", "ARM", "ASML", "NVO", "AZN", "SAP", "BABA", "GEV",
]

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_JUNK_HEADLINE_RE = re.compile(
    r"stock\s+price,\s*news,\s*quote|quote\s+comparison|\b(?:put|call)\s*\([A-Z]{1,5}\d{6}[PC]\d+\)",
    re.I,
)

YAHOO_SEARCH_NEWS_URL = (
    "https://query1.finance.yahoo.com/v1/finance/search?q={symbol}&quotesCount=1&newsCount=5"
)
GOOGLE_NEWS_RSS_URL = (
    "https://news.google.com/rss/search?q={query}&hl=en-US&gl=US&ceid=US:en"
)
YAHOO_SCREENER_URL = (
    "https://query1.finance.yahoo.com/v1/finance/screener/predefined/saved"
    "?formatted=false&scrIds={scr_id}&count=25"
)


def _clean(text: str) -> str:
    return _WS_RE.sub(" ", _TAG_RE.sub(" ", html.unescape(text or ""))).strip()


def fetch_ticker_headlines(ticker: str, company_name: str = "") -> list[tuple[str, str]]:
    """Fetch 1-3 latest breaking headlines for a sudden mover to explain WHY it moved."""
    headlines: list[tuple[str, str]] = []
    seen: set[str] = set()

    # 1. Google News RSS (fast, ticker-specific within last 24h)
    query = f"{ticker} stock when:1d"
    if company_name:
        short_co = company_name.split(",")[0].split(".")[0].strip()
        if short_co and len(short_co) >= 4:
            query = f'("{ticker}" OR "{short_co}") stock when:1d'
    gn_url = GOOGLE_NEWS_RSS_URL.format(query=urllib.parse.quote_plus(query))
    try:
        req = urllib.request.Request(gn_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            root = ET.fromstring(resp.read())
        for item in root.iter("item"):
            title = _clean(item.findtext("title") or "")
            link = (item.findtext("link") or "").strip()
            if not title or title.lower() in seen or _JUNK_HEADLINE_RE.search(title):
                continue
            seen.add(title.lower())
            headlines.append((title, link))
            if len(headlines) >= 2:
                break
    except Exception:
        pass

    # 2. Fallback / supplement with Yahoo Finance Search News
    if len(headlines) < 2:
        yf_url = YAHOO_SEARCH_NEWS_URL.format(symbol=urllib.parse.quote(ticker))
        try:
            req = urllib.request.Request(yf_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            for row in data.get("news") or []:
                title = _clean(str(row.get("title") or ""))
                link = str(row.get("link") or "").strip()
                if not title or title.lower() in seen:
                    continue
                seen.add(title.lower())
                headlines.append((title, link))
                if len(headlines) >= 2:
                    break
        except Exception:
            pass

    return headlines


def _fetch_screener_breakouts(
    exclude_tickers: set[str],
    min_move_pct: float,
    min_mcap_billions: float,
    min_volume: int = 200_000,
) -> list[Quote]:
    """Catch Moderna-style breakouts outside Top 100 via Yahoo day_gainers / day_losers."""
    if min_move_pct <= 0:
        return []
    found: list[Quote] = []
    seen: set[str] = set()
    min_mcap = min_mcap_billions * 1_000_000_000

    for scr_id in ("day_gainers", "day_losers"):
        url = YAHOO_SCREENER_URL.format(scr_id=scr_id)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            quotes = ((data.get("finance") or {}).get("result") or [{}])[0].get("quotes") or []
        except Exception as exc:
            print(f"[movers] Screener {scr_id} warning: {exc}")
            continue

        for row in quotes:
            sym = str(row.get("symbol") or "").strip().upper()
            if not sym or sym in seen or sym in exclude_tickers or "." in sym:
                continue
            mcap = float(row.get("marketCap") or 0)
            vol = int(row.get("regularMarketVolume") or 0)
            chg = float(row.get("regularMarketChangePercent") or 0)
            px = float(row.get("regularMarketPrice") or 0)
            prev = float(row.get("regularMarketPreviousClose") or 0)

            if mcap < min_mcap or vol < min_volume or abs(chg) < min_move_pct or px < 1.0:
                continue

            seen.add(sym)
            found.append(
                Quote(
                    ticker=sym,
                    price=px,
                    prev_close=prev if prev else (px / (1.0 + chg / 100.0)),
                    change_pct=chg,
                    session="Regular",
                    volume=vol,
                    company_name=str(row.get("shortName") or row.get("longName") or "").strip(),
                )
            )
    return found


def scan_sudden_movers(
    *,
    top20_pct: float = 7.0,
    top100_pct: float = 10.0,
    big_mover_pct: float = 20.0,
    big_mover_min_mcap_b: float = 2.0,
    gemini_api_key: str = "",
    gemini_model: str = "gemini-2.5-flash",
    custom_top20: list[str] | None = None,
    custom_top100: list[str] | None = None,
) -> list[tuple[str, ScoredAlert]]:
    """
    Scan Top 20 (>=7%), Top 21-100 (>=10%), and market-wide mid/large-cap breakouts (>=20%, >=$2B cap).
    Returns list of (tier_label, ScoredAlert).
    """
    top20 = custom_top20 if custom_top20 else TOP_20_TICKERS
    top20_set = set(top20)
    top21_100 = [t for t in (custom_top100 if custom_top100 else TOP_21_TO_100_TICKERS) if t not in top20_set]
    all_tracked = list(dict.fromkeys(top20 + top21_100))

    # Fetch all 100 quotes in parallel (takes ~1.5s, includes pre-market & after-hours!)
    quotes: dict[str, Quote] = {}
    with ThreadPoolExecutor(max_workers=20) as pool:
        futs = {pool.submit(fetch_quote, sym): sym for sym in all_tracked}
        for fut in as_completed(futs):
            sym = futs[fut]
            try:
                q = fut.result()
                if q is not None:
                    quotes[sym] = q
            except Exception:
                pass

    print(f"[movers] Checked live quotes (incl. extended hours) for {len(quotes)}/{len(all_tracked)} Top-100 stocks.")

    triggered: list[tuple[str, float, Quote]] = []
    for sym in all_tracked:
        q = quotes.get(sym)
        if q is None:
            continue
        if sym in top20_set:
            if abs(q.change_pct) >= top20_pct:
                triggered.append(("TOP 20 MOVER", top20_pct, q))
        else:
            if abs(q.change_pct) >= top100_pct:
                triggered.append(("TOP 100 MOVER", top100_pct, q))

    # Market-wide Moderna-style breakout catch-all (>=20%, >=$2B mcap, >=200k vol)
    breakouts = _fetch_screener_breakouts(
        exclude_tickers=set(all_tracked),
        min_move_pct=big_mover_pct,
        min_mcap_billions=big_mover_min_mcap_b,
    )
    for q in breakouts:
        triggered.append(("BIG-CAP BREAKOUT", big_mover_pct, q))

    # Sort biggest % move first
    triggered.sort(key=lambda row: abs(row[2].change_pct), reverse=True)

    results: list[tuple[str, ScoredAlert]] = []
    now = datetime.now(timezone.utc)

    for tier, threshold, q in triggered:
        direction = "surges" if q.change_pct >= 0 else "drops"
        headlines = fetch_ticker_headlines(q.ticker, q.company_name)
        top_title = headlines[0][0] if headlines else ""
        top_url = headlines[0][1] if headlines else f"https://finance.yahoo.com/quote/{q.ticker}"

        if headlines:
            news_context = " | ".join(h[0] for h in headlines[:2])
            why = f"Latest headline: {headlines[0][0]}"
            if len(headlines) > 1:
                why += f" — Also: {headlines[1][0]}"
        else:
            news_context = f"{q.ticker} moved {q.change_pct:+.1f}% during {q.session}."
            why = f"Sudden {q.change_pct:+.1f}% move in {q.session} (crossed ±{threshold:.0f}% alert threshold). No major wire headline indexed yet."

        item = NewsItem(
            id=f"mover:{q.ticker}:{now.strftime('%Y-%m-%d')}",
            source=f"Price Scanner ({q.session})",
            title=f"{q.ticker} {direction} {q.change_pct:+.1f}% ({q.session}) — {top_title}" if top_title else f"{q.ticker} {direction} {q.change_pct:+.1f}% ({q.session})",
            summary=news_context,
            url=top_url,
            published_at=now,
            tickers=[q.ticker],
            company_name=q.company_name,
        )

        alert = ScoredAlert(
            item=item,
            impact="HIGH",
            category=tier,
            headline_summary=f"{q.company_name or q.ticker} {direction} {q.change_pct:+.1f}% ({q.session})",
            why_it_matters=why,
            key_risk="Sharp moves can be driven by earnings, guidance, macro shock, or thin extended-hours liquidity — check the catalyst before chasing.",
            tickers=[q.ticker],
            quote=q,
            rule_score=7 if tier == "TOP 20 MOVER" else 6,
            ai_scored=False,
        )

        # If Gemini is enabled and we found headlines, summarize the catalyst cleanly (keep HIGH impact!)
        if gemini_api_key and headlines:
            refined = refine_with_gemini(alert, gemini_api_key, gemini_model)
            alert.headline_summary = refined.headline_summary or alert.headline_summary
            alert.why_it_matters = refined.why_it_matters or alert.why_it_matters
            alert.key_risk = refined.key_risk or alert.key_risk
            alert.ai_scored = refined.ai_scored

        results.append((tier, alert))

    return results
