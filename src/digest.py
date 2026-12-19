from __future__ import annotations

import html
import json
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .market import HistoryMetrics, fetch_history_metrics
from .movers import MACRO_ASSETS, TOP_20_TICKERS, TOP_21_TO_100_TICKERS, fetch_ticker_headlines

MACRO_SHORT_NAMES: dict[str, str] = {
    "SPY": "SPY",
    "QQQ": "QQQ",
    "IWM": "IWM",
    "^VIX": "VIX",
    "SMH": "SMH",
    "TLT": "TLT",
    "GLD": "GLD",
    "USO": "USO",
    "BTC-USD": "BTC",
}


def _gemini_digest_takeaway(summary_text: str, api_key: str, model: str) -> str:
    if not api_key:
        return ""
    prompt = (
        "You are a concise equity & macro investment strategist. Given today's multi-week/monthly market "
        "snapshot (macro indices, biggest blue-chip dips, and strongest momentum leaders), write exactly "
        "2 crisp sentences highlighting the biggest investment theme or risk/opportunity right now. "
        "No fluff, no markdown bullets, plain text only.\n\n"
        + summary_text
    )
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{urllib.parse.quote(model)}:generateContent?key={urllib.parse.quote(api_key)}"
    )
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 180},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return (
            body.get("candidates", [{}])[0]
            .get("content", {})
            .get("parts", [{}])[0]
            .get("text", "")
            .strip()
        )
    except Exception as exc:
        print(f"[digest] Gemini takeaway skipped ({exc})")
        return ""


def _fmt_price_compact(px: float) -> str:
    if px >= 10_000:
        return f"${px / 1000:.1f}k"
    if px >= 1_000:
        return f"${px:,.0f}"
    return f"${px:.2f}"


def _fmt_pct(val: float) -> str:
    return f"{val:+.1f}%"


def _table(headers: tuple[str, ...], rows: list[tuple[str, ...]], widths: tuple[int, ...]) -> str:
    """Format a compact <=32-char monospace table that never wraps on mobile Telegram."""
    def _row(cols: tuple[str, ...]) -> str:
        parts = []
        for idx, (col, w) in enumerate(zip(cols, widths)):
            if idx == 0:
                parts.append(col[:w].ljust(w))
            else:
                parts.append(col[:w].rjust(w))
        return " ".join(parts)

    sep = "-" * (sum(widths) + len(widths) - 1)
    out = [_row(headers), sep] + [_row(r) for r in rows]
    return "<pre>" + html.escape("\n".join(out)) + "</pre>"


def build_investment_digest(
    *,
    tz_name: str = "Asia/Bangkok",
    gemini_api_key: str = "",
    gemini_model: str = "gemini-2.5-flash",
    force: bool = False,
) -> tuple[str | None, dict[str, int]]:
    """
    Scan Top 100 US stocks + Macro ETFs across 1W, 1M, 3M, and 52W-high drawdown.
    Formatted with compact mobile-friendly monospace tables and concise callouts.
    """
    top20_set = set(TOP_20_TICKERS)
    stock_symbols = list(dict.fromkeys(TOP_20_TICKERS + TOP_21_TO_100_TICKERS))
    macro_symbols = [m.ticker for m in MACRO_ASSETS]
    all_symbols = list(dict.fromkeys(macro_symbols + stock_symbols))

    metrics: dict[str, HistoryMetrics] = {}
    with ThreadPoolExecutor(max_workers=20) as pool:
        futs = {pool.submit(fetch_history_metrics, sym): sym for sym in all_symbols}
        for fut in as_completed(futs):
            sym = futs[fut]
            try:
                m = fut.result()
                if m is not None:
                    metrics[sym] = m
            except Exception:
                pass

    print(f"[digest] Loaded 1Y daily history for {len(metrics)}/{len(all_symbols)} symbols.")

    macro_rows: list[HistoryMetrics] = [metrics[s] for s in macro_symbols if s in metrics]
    macro_alerts: list[HistoryMetrics] = []
    for m in macro_rows:
        if m.ticker in {"SPY", "QQQ", "IWM"}:
            if m.chg_1w_pct <= -4.0 or m.chg_1m_pct <= -7.0 or m.drawdown_52w_pct <= -10.0:
                macro_alerts.append(m)
        elif m.ticker == "BTC-USD":
            if abs(m.chg_1w_pct) >= 12.0 or abs(m.chg_1m_pct) >= 20.0:
                macro_alerts.append(m)
        elif m.ticker in {"GLD", "USO", "TLT"}:
            if abs(m.chg_1w_pct) >= 6.0 or abs(m.chg_1m_pct) >= 10.0:
                macro_alerts.append(m)

    fresh_dips: list[tuple[bool, HistoryMetrics]] = []
    deep_value: list[tuple[bool, HistoryMetrics]] = []
    momentum: list[tuple[bool, HistoryMetrics]] = []

    for sym in stock_symbols:
        m = metrics.get(sym)
        if m is None:
            continue
        is_t20 = sym in top20_set

        if (is_t20 and (m.chg_1w_pct <= -8.0 or m.chg_1m_pct <= -12.0)) or (
            not is_t20 and (m.chg_1w_pct <= -12.0 or m.chg_1m_pct <= -18.0)
        ):
            fresh_dips.append((is_t20, m))
        elif (is_t20 and m.drawdown_52w_pct <= -20.0) or (not is_t20 and m.drawdown_52w_pct <= -30.0):
            deep_value.append((is_t20, m))

        if (is_t20 and (m.chg_1w_pct >= 10.0 or m.chg_1m_pct >= 18.0)) or (
            not is_t20 and (m.chg_1w_pct >= 15.0 or m.chg_1m_pct >= 25.0)
        ):
            momentum.append((is_t20, m))

    fresh_dips.sort(key=lambda x: (0 if x[0] else 1, min(x[1].chg_1w_pct, x[1].chg_1m_pct)))
    deep_value.sort(key=lambda x: (0 if x[0] else 1, x[1].drawdown_52w_pct))
    momentum.sort(key=lambda x: (0 if x[0] else 1, -max(x[1].chg_1w_pct, x[1].chg_1m_pct)))

    stats = {
        "macro_alerts": len(macro_alerts),
        "fresh_dips": len(fresh_dips),
        "deep_value": len(deep_value),
        "momentum": len(momentum),
    }

    now_utc = datetime.now(timezone.utc)
    try:
        local_now = now_utc.astimezone(ZoneInfo(tz_name))
    except Exception:
        local_now = now_utc
    is_friday = local_now.weekday() == 4

    if not force and not is_friday and not (fresh_dips or momentum or macro_alerts):
        print("[digest] Quiet mid-week tape — skipping send.")
        return None, stats

    # Fetch 1 headline for top 3 fresh dips
    dip_reasons: list[tuple[str, str, str]] = []
    for _is_t20, m in fresh_dips[:3]:
        hl = fetch_ticker_headlines(m.ticker, m.company_name)
        if hl:
            title = hl[0][0]
            if len(title) > 85:
                title = title[:82].rsplit(" ", 1)[0] + "..."
            dip_reasons.append((m.ticker, title, hl[0][1]))

    title_prefix = "WEEKLY INVESTMENT RADAR" if is_friday else "INVESTMENT RADAR"
    lines: list[str] = [f"📊 <b>{title_prefix}</b> · {local_now.strftime('%b %d')}"]

    # Highlight Callout Box (AI takeaway if Gemini key set, else crisp auto-highlights)
    highlights: list[str] = []
    if gemini_api_key:
        plain_summary = (
            "Macro: "
            + ", ".join(f"{m.ticker} 1W {m.chg_1w_pct:+.1f}% 1M {m.chg_1m_pct:+.1f}% 52W {m.drawdown_52w_pct:+.1f}%" for m in macro_rows)
            + "\nFresh Dips: "
            + ", ".join(f"{m.ticker} 1W {m.chg_1w_pct:+.1f}% 1M {m.chg_1m_pct:+.1f}%" for _, m in fresh_dips[:5])
            + "\nDeep Value: "
            + ", ".join(f"{m.ticker} 52W {m.drawdown_52w_pct:+.1f}% 1W {m.chg_1w_pct:+.1f}%" for _, m in deep_value[:5])
            + "\nMomentum: "
            + ", ".join(f"{m.ticker} 1W {m.chg_1w_pct:+.1f}% 1M {m.chg_1m_pct:+.1f}%" for _, m in momentum[:5])
        )
        takeaway = _gemini_digest_takeaway(plain_summary, gemini_api_key, gemini_model)
        if takeaway:
            highlights.append(html.escape(takeaway))

    if not highlights:
        for m in macro_alerts[:2]:
            short = MACRO_SHORT_NAMES.get(m.ticker, m.ticker)
            if abs(m.chg_1m_pct) >= 15:
                highlights.append(f"• <b>{short}</b> {m.chg_1m_pct:+.1f}% this month ({m.drawdown_52w_pct:+.1f}% off high)")
            elif abs(m.chg_1w_pct) >= 5:
                highlights.append(f"• <b>{short}</b> {m.chg_1w_pct:+.1f}% this week ({m.drawdown_52w_pct:+.1f}% off high)")
            else:
                highlights.append(f"• <b>{short}</b> {m.drawdown_52w_pct:+.1f}% below 52W high")
        if fresh_dips:
            top_dip = fresh_dips[0][1]
            highlights.append(
                f"• Top dip: <b>${html.escape(top_dip.ticker)}</b> (1W {top_dip.chg_1w_pct:+.1f}%, 1M {top_dip.chg_1m_pct:+.1f}%)"
            )
        elif deep_value:
            d1 = deep_value[0][1]
            highlights.append(
                f"• Deepest Top-20 discount: <b>${html.escape(d1.ticker)}</b> ({d1.drawdown_52w_pct:+.1f}% off high)"
            )

    if highlights:
        lines.append("<blockquote>" + "\n".join(highlights) + "</blockquote>")

    # 1. Macro Table (30 chars wide — crisp alignment on mobile)
    macro_table_rows = [
        (
            MACRO_SHORT_NAMES.get(m.ticker, m.ticker),
            _fmt_pct(m.chg_1w_pct),
            _fmt_pct(m.chg_1m_pct),
            _fmt_pct(m.drawdown_52w_pct),
        )
        for m in macro_rows
    ]
    lines.append(
        "\n🌍 <b>MACRO PULSE</b>\n"
        + _table(("Asset", "1W", "1M", "vs52W"), macro_table_rows, (5, 7, 7, 7))
    )

    # 2. Fresh 1W/1M Pullbacks Table (when present)
    if fresh_dips:
        dip_rows = [
            (
                m.ticker,
                _fmt_price_compact(m.price),
                _fmt_pct(m.chg_1w_pct),
                _fmt_pct(m.chg_1m_pct),
            )
            for _, m in fresh_dips[:5]
        ]
        lines.append(
            "\n📉 <b>FRESH PULLBACKS</b>\n"
            + _table(("Stock", "Price", "1W", "1M"), dip_rows, (5, 7, 7, 7))
        )
        if dip_reasons:
            reason_lines = []
            for sym, title, url in dip_reasons:
                safe_title = html.escape(title)
                if url:
                    reason_lines.append(f'• <b>${html.escape(sym)}</b>: <a href="{html.escape(url, quote=True)}">{safe_title}</a>')
                else:
                    reason_lines.append(f"• <b>${html.escape(sym)}</b>: {safe_title}")
            lines.append("<blockquote>" + "\n".join(reason_lines) + "</blockquote>")

    # 3. Deep Discounts Off 52W High Table
    if deep_value:
        val_rows = [
            (
                m.ticker,
                _fmt_price_compact(m.price),
                _fmt_pct(m.drawdown_52w_pct),
                _fmt_pct(m.chg_1m_pct),
            )
            for _, m in deep_value[:5]
        ]
        lines.append(
            "\n🏷️ <b>BIGGEST DISCOUNTS (Top 20/100)</b>\n"
            + _table(("Stock", "Price", "vs52W", "1M"), val_rows, (5, 7, 7, 7))
        )

    # 4. Multi-Week Momentum Table
    if momentum:
        mom_rows = [
            (
                m.ticker,
                _fmt_price_compact(m.price),
                _fmt_pct(m.chg_1w_pct),
                _fmt_pct(m.chg_1m_pct),
            )
            for _, m in momentum[:5]
        ]
        lines.append(
            "\n🚀 <b>TOP MOMENTUM</b>\n"
            + _table(("Stock", "Price", "1W", "1M"), mom_rows, (5, 7, 7, 7))
        )

    msg = "\n".join(lines)
    if len(msg) > 3950:
        msg = msg[:3940] + "\n…"
    return msg, stats
