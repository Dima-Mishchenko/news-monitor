from __future__ import annotations

import html
import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .filter import ScoredAlert
from .market import format_volume


def _format_local_time(dt: datetime, tz_name: str) -> str:
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = timezone.utc
    local_dt = dt.astimezone(tz)
    tz_abbr = local_dt.tzname() or tz_name

    now = datetime.now(timezone.utc)
    delta_min = max(0, int((now - dt.astimezone(timezone.utc)).total_seconds() // 60))
    if delta_min < 1:
        ago = "now"
    elif delta_min < 60:
        ago = f"{delta_min}m ago"
    else:
        ago = f"{delta_min // 60}h ago"

    return f"{local_dt.strftime('%H:%M')} {tz_abbr} ({ago})"


def _short_company_name(name: str) -> str:
    """Trim noisy corporate suffixes for cleaner mobile display."""
    cleaned = name.strip()
    for suffix in (
        ", Inc.", " Inc.", ", Inc", " Inc", ", Corp.", " Corp.", " Corporation",
        ", Ltd.", " Ltd.", " Limited", " Holdings", ", PBC", " PBC", " PLC", " plc",
    ):
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)].strip()
    return cleaned


def _pretty_category(cat: str) -> str:
    return cat.replace("_", " ").title().replace("Fda", "FDA").replace("M&A", "M&A").replace("30M", "30m").replace("Sec 8-K", "SEC 8-K")


def format_alert_html(alert: ScoredAlert, tz_name: str = "Asia/Bangkok") -> str:
    """
    Clean, mobile-first Telegram HTML layout:
    - Line 1: Direction/icon + Ticker + % Move + Price (instantly scannable)
    - Line 2: Quiet metadata (Company · Vol · Session or Category)
    - Body: Bold headline (for news) + compact <blockquote> context
    - Footer: Single compact line (Tag/Source · Time · clickable Read link)
    """
    is_mover = alert.item.id.startswith("mover:")
    q = alert.quote
    tickers = alert.tickers[:3]
    ticker_str = " ".join(f"${html.escape(t)}" for t in tickers)
    raw_company = alert.item.company_name or (q.company_name if q else "")
    company = _short_company_name(raw_company)
    cat_pretty = html.escape(_pretty_category(alert.category))

    lines: list[str] = []

    if is_mover and q is not None:
        # ── PRICE MOVER / MACRO SHOCK CARD ──
        icon = "📈" if q.change_pct >= 0 else "📉"
        if alert.category.startswith("MARKET"):
            icon = "🌍"
        pct_str = f"{q.change_pct:+.1f}%"
        if "30M" in alert.category and q.change_30m_pct is not None:
            pct_str = f"{q.change_30m_pct:+.1f}% (30m) · Day {q.change_pct:+.1f}%"

        lines.append(f"{icon} <b>{ticker_str}  {pct_str}</b>  (${q.price:,.2f})")

        meta_parts = [p for p in [company, f"Vol {format_volume(q.volume)}" if q.volume else "", q.session] if p]
        if meta_parts:
            lines.append(f"<i>{html.escape(' · '.join(meta_parts))}</i>")

        if alert.why_it_matters:
            body_lines = [html.escape(ln.strip()) for ln in alert.why_it_matters.splitlines() if ln.strip()]
            lines.append("<blockquote>" + "\n".join(body_lines) + "</blockquote>")

        if alert.key_risk and alert.ai_scored:
            lines.append(f"⚠️ <i>{html.escape(alert.key_risk)}</i>")

        time_str = _format_local_time(alert.item.published_at, tz_name)
        footer_parts = [f"🏷 {cat_pretty}", html.escape(time_str)]
        if alert.item.url:
            footer_parts.append(f'🔗 <a href="{html.escape(alert.item.url, quote=True)}">Read</a>')
        lines.append(" · ".join(footer_parts))
        return "\n".join(lines)

    # ── BREAKING NEWS / CATALYST CARD ──
    if alert.category == "MACRO / POLICY" and not tickers:
        lines.append("🌍 <b>MACRO / POLICY</b>")
    else:
        icon = "🔴" if alert.impact == "HIGH" else "🟠"
        if ticker_str and q is not None:
            session_part = f" · {html.escape(q.session)}" if q.session != "Regular" else ""
            lines.append(
                f"{icon} <b>{ticker_str}  {q.change_pct:+.1f}%</b>  (${q.price:,.2f}{session_part})"
            )
            meta = [p for p in [company, _pretty_category(alert.category)] if p]
            if meta:
                lines.append(f"<i>{html.escape(' · '.join(meta))}</i>")
        elif ticker_str:
            lines.append(f"{icon} <b>{ticker_str}</b> · <i>{cat_pretty}</i>")
            if company:
                lines.append(f"<i>{html.escape(company)}</i>")
        else:
            lines.append(f"{icon} <b>{cat_pretty}</b>")

    lines.append("")
    lines.append(f"<b>{html.escape(alert.headline_summary)}</b>")

    if alert.why_it_matters:
        lines.append(f"<blockquote>{html.escape(alert.why_it_matters)}</blockquote>")

    if alert.key_risk and alert.ai_scored:
        lines.append(f"⚠️ <i>{html.escape(alert.key_risk)}</i>")

    time_str = _format_local_time(alert.item.published_at, tz_name)
    source_str = html.escape(alert.item.source) + (" · AI" if alert.ai_scored else "")
    footer_parts = [f"🕒 {html.escape(time_str)}", source_str]
    if alert.item.url:
        footer_parts.append(f'🔗 <a href="{html.escape(alert.item.url, quote=True)}">Read</a>')
    lines.append(" · ".join(footer_parts))

    return "\n".join(lines)


def send_telegram_message(bot_token: str, chat_id: str, html_text: str) -> None:
    if not bot_token or not chat_id:
        raise ValueError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set.")

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = json.dumps(
        {
            "chat_id": chat_id,
            "text": html_text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
    ).encode("utf-8")

    last_exc: Exception | None = None
    for attempt in range(1, 4):
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json", "Connection": "close"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                result = json.loads(resp.read().decode("utf-8"))
            if not result.get("ok"):
                raise RuntimeError(f"Telegram API error: {result}")
            return
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            if exc.code in {429, 500, 502, 503, 504} and attempt < 3:
                time.sleep(attempt * 1.5)
                last_exc = RuntimeError(f"Telegram HTTP {exc.code}: {detail}")
                continue
            raise RuntimeError(f"Telegram HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionResetError, OSError) as exc:
            last_exc = exc
            if attempt < 3:
                time.sleep(attempt * 1.5)
                continue
            raise RuntimeError(f"Telegram network error after 3 attempts: {exc}") from exc

    if last_exc:
        raise last_exc


def detect_chat_ids(bot_token: str) -> list[tuple[str, str]]:
    """Fetch recent chats that messaged the bot so the user can copy their TELEGRAM_CHAT_ID."""
    url = f"https://api.telegram.org/bot{bot_token}/getUpdates"
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if not data.get("ok"):
        raise RuntimeError(f"Telegram API error: {data}")

    found: dict[str, str] = {}
    for update in data.get("result", []):
        for key in ("message", "channel_post", "edited_message"):
            msg = update.get(key)
            if not isinstance(msg, dict):
                continue
            chat = msg.get("chat") or {}
            cid = chat.get("id")
            if cid is None:
                continue
            label = (
                chat.get("title")
                or chat.get("username")
                or " ".join(filter(None, [chat.get("first_name"), chat.get("last_name")]))
                or "Chat"
            )
            found[str(cid)] = f"{label} ({chat.get('type', 'unknown')})"

    return list(found.items())
