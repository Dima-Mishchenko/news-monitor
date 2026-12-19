from __future__ import annotations

import html
import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone

from .feeds import NewsItem
from .filter import ScoredAlert, refine_with_gemini
from .market import Quote, fetch_quote

# Top 20 largest US-listed stocks by market cap (daily >= 7% or 30m >= 4%)
TOP_20_TICKERS: list[str] = [
    "NVDA", "AAPL", "MSFT", "AMZN", "GOOGL", "META", "AVGO", "TSLA", "BRK-B", "LLY",
    "WMT", "JPM", "V", "MA", "XOM", "ORCL", "NFLX", "COST", "JNJ", "PLTR",
]

# Next 80 largest US-listed stocks (Top 21-100; daily >= 10% or 30m >= 6%)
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


@dataclass(frozen=True)
class MacroAsset:
    ticker: str
    label: str
    daily_pct: float
    flash_30m_pct: float | None  # None = daily only
    up_only: bool = False  # e.g., VIX spike UP is a fear shock
    news_query: str = ""
    step_pct: float = 1.5  # re-alert step if move continues further


# Broad Market & Macro Shock Watchlist
MACRO_ASSETS: list[MacroAsset] = [
    MacroAsset("SPY", "S&P 500", daily_pct=2.0, flash_30m_pct=1.2, news_query='"S&P 500" OR "stock market" OR "Federal Reserve" when:1d', step_pct=1.5),
    MacroAsset("QQQ", "Nasdaq 100", daily_pct=2.5, flash_30m_pct=1.5, news_query='"Nasdaq" OR "tech stocks" OR "stock market" when:1d', step_pct=1.5),
    MacroAsset("IWM", "Russell 2000 Small Caps", daily_pct=3.0, flash_30m_pct=2.0, news_query='"Russell 2000" OR "small cap stocks" OR "Federal Reserve" when:1d', step_pct=2.0),
    MacroAsset("^VIX", "VIX Fear Index", daily_pct=20.0, flash_30m_pct=12.0, up_only=True, news_query='"VIX" OR "market selloff" OR "stock market" when:1d', step_pct=12.0),
    MacroAsset("SMH", "Semiconductors ETF", daily_pct=4.0, flash_30m_pct=2.5, news_query='"semiconductor stocks" OR "chip stocks" OR "NVDA" when:1d', step_pct=2.5),
    MacroAsset("TLT", "20Y US Treasuries", daily_pct=2.5, flash_30m_pct=1.5, news_query='"Treasury yields" OR "bond market" OR "Federal Reserve" when:1d', step_pct=1.5),
    MacroAsset("GLD", "Gold", daily_pct=3.0, flash_30m_pct=2.0, news_query='"gold price" OR "gold surges" OR "gold drops" when:1d', step_pct=2.0),
    MacroAsset("USO", "Crude Oil", daily_pct=5.0, flash_30m_pct=3.0, news_query='"crude oil" OR "oil prices" OR "OPEC" when:1d', step_pct=3.0),
    MacroAsset("BTC-USD", "Bitcoin", daily_pct=6.0, flash_30m_pct=4.0, news_query='"Bitcoin" OR "crypto market" when:1d', step_pct=4.0),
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


def fetch_ticker_headlines(
    ticker: str,
    company_name: str = "",
    *,
    custom_query: str = "",
) -> list[tuple[str, str]]:
    """Fetch 1-2 latest breaking headlines for a moving stock or macro index."""
    headlines: list[tuple[str, str]] = []
    seen: set[str] = set()

    if custom_query:
        query = custom_query
    else:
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

    if len(headlines) < 2 and not custom_query:
        yf_url = YAHOO_SEARCH_NEWS_URL.format(symbol=urllib.parse.quote(ticker))
        try:
            req = urllib.request.Request(yf_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            for row in data.get("news") or []:
                title = _clean(str(row.get("title") or ""))
                link = str(row.get("link") or "").strip()
                if not title or title.lower() in seen or _JUNK_HEADLINE_RE.search(title):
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
    top20_30m_pct: float = 4.0,
    top100_30m_pct: float = 6.0,
    big_mover_pct: float = 20.0,
    big_mover_min_mcap_b: float = 2.0,
    enable_macro: bool = True,
    gemini_api_key: str = "",
    gemini_model: str = "gemini-2.5-flash",
    custom_top20: list[str] | None = None,
    custom_top100: list[str] | None = None,
) -> list[tuple[str, float, ScoredAlert]]:
    """
    Scan:
    1. Top 20 US stocks (daily >=7% OR 30m flash >=4%)
    2. Top 21-100 US stocks (daily >=10% OR 30m flash >=6%)
    3. Broad Market & Macro assets (SPY, QQQ, IWM, ^VIX, SMH, TLT, GLD, USO, BTC-USD)
    4. Market-wide $2B+ breakouts (>=20%)

    Returns list of (state_key_step_pct_info: category, re_alert_step_pct, ScoredAlert).
    """
    top20 = custom_top20 if custom_top20 else TOP_20_TICKERS
    top20_set = set(top20)
    top21_100 = [t for t in (custom_top100 if custom_top100 else TOP_21_TO_100_TICKERS) if t not in top20_set]
    stock_symbols = list(dict.fromkeys(top20 + top21_100))

    macro_by_sym = {m.ticker: m for m in MACRO_ASSETS} if enable_macro else {}
    all_symbols = stock_symbols + [m.ticker for m in macro_by_sym.values() if m.ticker not in stock_symbols]

    # Fetch all 109 live quotes in parallel (~1.5s, incl. pre-market, after-hours & 30m velocity)
    quotes: dict[str, Quote] = {}
    with ThreadPoolExecutor(max_workers=20) as pool:
        futs = {pool.submit(fetch_quote, sym): sym for sym in all_symbols}
        for fut in as_completed(futs):
            sym = futs[fut]
            try:
                q = fut.result()
                if q is not None:
                    quotes[sym] = q
            except Exception:
                pass

    stock_ok = sum(1 for s in stock_symbols if s in quotes)
    macro_ok = sum(1 for s in macro_by_sym if s in quotes)
    print(f"[movers] Checked live quotes: {stock_ok}/{len(stock_symbols)} Top-100 stocks, {macro_ok}/{len(macro_by_sym)} macro assets.")

    # (tier, trigger_desc, step_pct, custom_news_query, display_name, quote)
    triggered: list[tuple[str, str, float, str, str, Quote]] = []

    # 1 & 2. Top 20 & Top 21-100 stocks (Daily + 30-min flash shock)
    for sym in stock_symbols:
        q = quotes.get(sym)
        if q is None:
            continue
        is_t20 = sym in top20_set
        d_thresh = top20_pct if is_t20 else top100_pct
        f_thresh = top20_30m_pct if is_t20 else top100_30m_pct
        tier_base = "TOP 20" if is_t20 else "TOP 100"

        daily_hit = abs(q.change_pct) >= d_thresh
        flash_hit = q.change_30m_pct is not None and abs(q.change_30m_pct) >= f_thresh

        if daily_hit:
            desc = f"Daily {q.change_pct:+.1f}%"
            if flash_hit and q.change_30m_pct is not None:
                desc += f" ({q.change_30m_pct:+.1f}% in 30m)"
            triggered.append((f"{tier_base} MOVER", desc, 5.0, "", q.company_name or sym, q))
        elif flash_hit and q.change_30m_pct is not None:
            desc = f"Flash {q.change_30m_pct:+.1f}% in 30m (day {q.change_pct:+.1f}%)"
            triggered.append((f"{tier_base} 30M SHOCK", desc, 4.0, "", q.company_name or sym, q))

    # 3. Broad Market & Macro Shocks
    for sym, macro in macro_by_sym.items():
        q = quotes.get(sym)
        if q is None:
            continue
        daily_hit = (q.change_pct >= macro.daily_pct) if macro.up_only else (abs(q.change_pct) >= macro.daily_pct)
        flash_hit = False
        if macro.flash_30m_pct is not None and q.change_30m_pct is not None:
            flash_hit = (
                (q.change_30m_pct >= macro.flash_30m_pct)
                if macro.up_only
                else (abs(q.change_30m_pct) >= macro.flash_30m_pct)
            )
        if daily_hit:
            desc = f"Daily {q.change_pct:+.1f}%"
            if flash_hit and q.change_30m_pct is not None:
                desc += f" ({q.change_30m_pct:+.1f}% in 30m)"
            triggered.append(("MARKET / MACRO SHOCK", desc, macro.step_pct, macro.news_query, macro.label, q))
        elif flash_hit and q.change_30m_pct is not None:
            desc = f"Flash {q.change_30m_pct:+.1f}% in 30m (day {q.change_pct:+.1f}%)"
            triggered.append(("MARKET 30M FLASH", desc, macro.step_pct, macro.news_query, macro.label, q))

    # 4. Market-wide Moderna-style breakout catch-all (>=20%, >=$2B mcap, >=200k vol)
    breakouts = _fetch_screener_breakouts(
        exclude_tickers=set(all_symbols),
        min_move_pct=big_mover_pct,
        min_mcap_billions=big_mover_min_mcap_b,
    )
    for q in breakouts:
        triggered.append(("BIG-CAP BREAKOUT", f"Daily {q.change_pct:+.1f}%", 8.0, "", q.company_name or q.ticker, q))

    # Prioritize Macro shocks & Top 20 first, then magnitude
    def _sort_key(row: tuple[str, str, float, str, str, Quote]) -> tuple[int, float]:
        tier = row[0]
        prio = 3 if tier.startswith("MARKET") else (2 if tier.startswith("TOP 20") else 1)
        return (prio, abs(row[5].change_pct))

    triggered.sort(key=_sort_key, reverse=True)

    results: list[tuple[str, float, ScoredAlert]] = []
    now = datetime.now(timezone.utc)

    for tier, trigger_desc, step_pct, news_query, display_name, q in triggered:
        is_up = (q.change_30m_pct >= 0) if ("30M" in tier and q.change_30m_pct is not None) else (q.change_pct >= 0)
        direction = "surges" if is_up else "drops"

        headlines = fetch_ticker_headlines(q.ticker, display_name, custom_query=news_query)
        top_title = headlines[0][0] if headlines else ""
        top_url = headlines[0][1] if headlines else f"https://finance.yahoo.com/quote/{urllib.parse.quote(q.ticker)}"

        if headlines:
            news_context = " | ".join(h[0] for h in headlines[:2])
            why = f"Latest headline: {headlines[0][0]}"
            if len(headlines) > 1:
                why += f" — Also: {headlines[1][0]}"
        else:
            news_context = f"{display_name} ({q.ticker}): {trigger_desc} during {q.session}."
            why = f"{trigger_desc} during {q.session}. No major wire headline indexed yet."

        item = NewsItem(
            id=f"mover:{q.ticker}:{now.strftime('%Y-%m-%d')}",
            source=f"Price Scanner ({q.session})",
            title=f"{display_name} ({q.ticker}) {direction} — {trigger_desc}" + (f" | {top_title}" if top_title else ""),
            summary=news_context,
            url=top_url,
            published_at=now,
            tickers=[q.ticker],
            company_name=display_name,
        )

        alert = ScoredAlert(
            item=item,
            impact="HIGH",
            category=tier,
            headline_summary=f"{display_name} {direction} — {trigger_desc}",
            why_it_matters=why,
            key_risk=(
                "Broad macro moves can whip-saw around Fed/data releases — watch follow-through and bond yields."
                if tier.startswith("MARKET")
                else "Sharp moves can be driven by earnings, guidance, macro shock, or thin extended-hours liquidity."
            ),
            tickers=[q.ticker],
            quote=q,
            rule_score=8 if tier.startswith("MARKET") else (7 if tier.startswith("TOP 20") else 6),
            ai_scored=False,
        )

        if gemini_api_key and headlines:
            refined = refine_with_gemini(alert, gemini_api_key, gemini_model)
            alert.headline_summary = refined.headline_summary or alert.headline_summary
            alert.why_it_matters = refined.why_it_matters or alert.why_it_matters
            alert.key_risk = refined.key_risk or alert.key_risk
            alert.ai_scored = refined.ai_scored

        results.append((tier, step_pct, alert))

    return results
