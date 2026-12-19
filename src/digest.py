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


def _fmt_price(px: float) -> str:
    if px >= 1000:
        return f"${px:,.0f}"
    return f"${px:.2f}"


def build_investment_digest(
    *,
    tz_name: str = "Asia/Bangkok",
    gemini_api_key: str = "",
    gemini_model: str = "gemini-2.5-flash",
    force: bool = False,
) -> tuple[str | None, dict[str, int]]:
    """
    Scan Top 100 US stocks + Macro ETFs across 1W, 1M, 3M, and 52W-high drawdown.
    Returns (telegram_html_or_None, stats_dict).
    On Mon-Thu (unless force=True), returns None if there are no fresh 1W/1M dip/momentum/macro triggers.
    On Fridays (or force=True), always generates the full Weekly Investment Wrap.
    """
    top20_set = set(TOP_20_TICKERS)
    stock_symbols = list(dict.fromkeys(TOP_20_TICKERS + TOP_21_TO_100_TICKERS))
    macro_symbols = [m.ticker for m in MACRO_ASSETS]
    macro_labels = {m.ticker: m.label for m in MACRO_ASSETS}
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

    # 1. Macro pulse & macro correction flags
    macro_rows: list[HistoryMetrics] = [metrics[s] for s in macro_symbols if s in metrics]
    macro_alerts: list[str] = []
    for m in macro_rows:
        if m.ticker in {"SPY", "QQQ", "IWM"}:
            if m.chg_1w_pct <= -4.0 or m.chg_1m_pct <= -7.0 or m.drawdown_52w_pct <= -10.0:
                macro_alerts.append(m.ticker)
        elif m.ticker == "BTC-USD":
            if abs(m.chg_1w_pct) >= 12.0 or abs(m.chg_1m_pct) >= 20.0:
                macro_alerts.append(m.ticker)
        elif m.ticker in {"GLD", "USO", "TLT"}:
            if abs(m.chg_1w_pct) >= 6.0 or abs(m.chg_1m_pct) >= 10.0:
                macro_alerts.append(m.ticker)

    # 2. Fresh Pullbacks (1W / 1M dips — timely investment opportunities)
    fresh_dips: list[tuple[bool, HistoryMetrics]] = []
    deep_value: list[tuple[bool, HistoryMetrics]] = []
    momentum: list[tuple[bool, HistoryMetrics]] = []

    for sym in stock_symbols:
        m = metrics.get(sym)
        if m is None:
            continue
        is_t20 = sym in top20_set

        # Fresh 1W / 1M pullback thresholds
        if (is_t20 and (m.chg_1w_pct <= -8.0 or m.chg_1m_pct <= -12.0)) or (
            not is_t20 and (m.chg_1w_pct <= -12.0 or m.chg_1m_pct <= -18.0)
        ):
            fresh_dips.append((is_t20, m))
        # Deep 52W-high drawdown (even if flat this week)
        elif (is_t20 and m.drawdown_52w_pct <= -20.0) or (not is_t20 and m.drawdown_52w_pct <= -30.0):
            deep_value.append((is_t20, m))

        # Strong multi-week momentum
        if (is_t20 and (m.chg_1w_pct >= 10.0 or m.chg_1m_pct >= 18.0)) or (
            not is_t20 and (m.chg_1w_pct >= 15.0 or m.chg_1m_pct >= 25.0)
        ):
            momentum.append((is_t20, m))

    # Sort: Top 20 first, then sharpest move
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

    # On Mon-Thu (when not forced), only send if there are fresh 1W/1M opportunities or macro moves
    if not force and not is_friday and not (fresh_dips or momentum or macro_alerts):
        print("[digest] Quiet mid-week tape (no fresh 1W/1M dip/momentum/macro triggers) — skipping send.")
        return None, stats

    # Fetch 1 headline for top 3 fresh dips to explain WHY each stock pulled back
    dip_reasons: dict[str, str] = {}
    for _is_t20, m in fresh_dips[:3]:
        hl = fetch_ticker_headlines(m.ticker, m.company_name)
        if hl:
            title = hl[0][0]
            if len(title) > 100:
                title = title[:97].rsplit(" ", 1)[0] + "..."
            dip_reasons[m.ticker] = title

    header = (
        f"📊 <b>WEEKLY INVESTMENT RADAR</b> · {local_now.strftime('%b %d, %Y')}"
        if is_friday
        else f"📊 <b>INVESTMENT OPPORTUNITY RADAR</b> · {local_now.strftime('%b %d, %Y')}"
    )

    lines: list[str] = [header, ""]

    # Optional Gemini 2-sentence synthesis
    if gemini_api_key:
        plain_summary = (
            "Macro: "
            + ", ".join(f"{m.ticker} 1W {m.chg_1w_pct:+.1f}% 1M {m.chg_1m_pct:+.1f}% vs52wH {m.drawdown_52w_pct:+.1f}%" for m in macro_rows)
            + "\nFresh Dips: "
            + ", ".join(f"{m.ticker} 1W {m.chg_1w_pct:+.1f}% 1M {m.chg_1m_pct:+.1f}% vs52wH {m.drawdown_52w_pct:+.1f}%" for _, m in fresh_dips[:6])
            + "\nMomentum: "
            + ", ".join(f"{m.ticker} 1W {m.chg_1w_pct:+.1f}% 1M {m.chg_1m_pct:+.1f}%" for _, m in momentum[:6])
        )
        takeaway = _gemini_digest_takeaway(plain_summary, gemini_api_key, gemini_model)
        if takeaway:
            lines.extend([f"💡 <i>{html.escape(takeaway)}</i>", ""])

    # Section 1: Macro & Market Pulse
    lines.append("<b>🌍 Macro &amp; Market Pulse (1W · 1M · vs 52W High)</b>")
    for m in macro_rows:
        flag = "🔴 " if m.ticker in macro_alerts else ""
        label = html.escape(macro_labels.get(m.ticker, m.ticker))
        sym = html.escape(m.ticker)
        lines.append(
            f"{flag}<b>{sym}</b> ({label}): {_fmt_price(m.price)} | "
            f"1W {m.chg_1w_pct:+.1f}% · 1M {m.chg_1m_pct:+.1f}% · 52W {m.drawdown_52w_pct:+.1f}%"
        )

    # Section 2: Fresh Multi-Day / Monthly Pullbacks
    if fresh_dips:
        lines.extend(["", "<b>📉 Fresh Pullbacks (1W / 1M Dip Opportunities)</b>"])
        for is_t20, m in fresh_dips[:6]:
            tag = "★ Top 20" if is_t20 else "Top 100"
            lines.append(
                f"• <b>${html.escape(m.ticker)}</b> ({tag}) {_fmt_price(m.price)} — "
                f"1W <b>{m.chg_1w_pct:+.1f}%</b> · 1M <b>{m.chg_1m_pct:+.1f}%</b> · 52W {m.drawdown_52w_pct:+.1f}%"
            )
            if m.ticker in dip_reasons:
                lines.append(f"   ↳ <i>{html.escape(dip_reasons[m.ticker])}</i>")

    # Section 3: Deep Discounts Off 52-Week High (Top 20 & Top 100)
    if deep_value:
        lines.extend(["", "<b>🏷️ Deep Discounts Off 52-Week High</b>"])
        for is_t20, m in deep_value[:5]:
            tag = "★ Top 20" if is_t20 else "Top 100"
            lines.append(
                f"• <b>${html.escape(m.ticker)}</b> ({tag}) {_fmt_price(m.price)} — "
                f"<b>{m.drawdown_52w_pct:+.1f}%</b> off {_fmt_price(m.high_52w)} high (1M {m.chg_1m_pct:+.1f}%)"
            )

    # Section 4: Multi-Week Momentum Leaders
    if momentum:
        lines.extend(["", "<b>🚀 Strongest Multi-Week Momentum</b>"])
        for is_t20, m in momentum[:5]:
            tag = "★ Top 20" if is_t20 else "Top 100"
            lines.append(
                f"• <b>${html.escape(m.ticker)}</b> ({tag}) {_fmt_price(m.price)} — "
                f"1W <b>{m.chg_1w_pct:+.1f}%</b> · 1M <b>{m.chg_1m_pct:+.1f}%</b> · 3M {m.chg_3m_pct:+.1f}%"
            )

    lines.extend(["", "<i>Timeframes: 1W (5d) · 1M (21d) · 3M (63d) · 52W High</i>"])

    msg = "\n".join(lines)
    # Keep safely under Telegram's 4096-character limit
    if len(msg) > 3950:
        msg = msg[:3940] + "\n…"
    return msg, stats
