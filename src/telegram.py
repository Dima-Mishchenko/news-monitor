from __future__ import annotations

import html
import json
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
        ago = "just now"
    elif delta_min < 60:
        ago = f"{delta_min}m ago"
    else:
        ago = f"{delta_min // 60}h {delta_min % 60}m ago"

    return f"{local_dt.strftime('%H:%M')} {tz_abbr} ({ago})"


def format_alert_html(alert: ScoredAlert, tz_name: str = "Asia/Bangkok") -> str:
    badge = "🔴" if alert.impact == "HIGH" else "🟠"
    impact_label = html.escape(alert.impact)
    category_label = html.escape(alert.category)

    ticker_str = " ".join(f"${html.escape(t)}" for t in alert.tickers[:3])
    company = alert.item.company_name or (alert.quote.company_name if alert.quote else "")
    if ticker_str and company:
        header_line = f"<b>{ticker_str}</b> — {html.escape(company)}"
    elif ticker_str:
        header_line = f"<b>{ticker_str}</b>"
    elif company:
        header_line = f"<b>{html.escape(company)}</b>"
    else:
        header_line = "<b>Market Catalyst</b>"

    headline = html.escape(alert.headline_summary)
    why = html.escape(alert.why_it_matters)
    risk = html.escape(alert.key_risk)

    lines = [
        f"{badge} <b>{impact_label} IMPACT · {category_label}</b>",
        header_line,
        "",
        f"<b>{headline}</b>",
        why,
    ]

    if risk:
        lines.extend(["", f"⚠️ <i>Risk:</i> {risk}"])

    if alert.quote:
        q = alert.quote
        arrow = "📈" if q.change_pct >= 0 else "📉"
        vol_str = format_volume(q.volume)
        vol_part = f" · Vol {vol_str}" if vol_str else ""
        lines.append(
            f"{arrow} <b>${q.price:.2f}</b> ({q.change_pct:+.1f}% vs ${q.prev_close:.2f} prev close · "
            f"{html.escape(q.session)}){vol_part}"
        )

    time_str = _format_local_time(alert.item.published_at, tz_name)
    source_str = html.escape(alert.item.source)
    ai_tag = " · AI" if alert.ai_scored else ""
    lines.append(f"🕒 {html.escape(time_str)} · {source_str}{ai_tag}")

    if alert.item.url:
        safe_url = html.escape(alert.item.url, quote=True)
        lines.append(f'🔗 <a href="{safe_url}">Read full release</a>')

    return "\n".join(lines)


def send_telegram_message(bot_token: str, chat_id: str, html_text: str) -> None:
    if not bot_token or not chat_id:
        raise ValueError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set.")

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": html_text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            result = json.loads(resp.read().decode("utf-8"))
        if not result.get("ok"):
            raise RuntimeError(f"Telegram API error: {result}")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Telegram HTTP {exc.code}: {detail}") from exc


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
