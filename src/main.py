from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timedelta, timezone

from .config import Config
from .digest import build_investment_digest
from .feeds import NewsItem, fetch_all_news
from .filter import ScoredAlert, refine_with_gemini, rule_evaluate
from .gemini import GeminiRotator
from .market import Quote, fetch_quote
from .movers import scan_sudden_movers
from .state import StateStore
from .telegram import detect_chat_ids, format_alert_html, send_telegram_message
from .tickers import TickerDirectory

IMPACT_RANK = {"IGNORE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3}


def _load_dotenv(path: str = ".env") -> None:
    """Lightweight .env loader (no external dependencies)."""
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val


def _sample_moderna_alert() -> ScoredAlert:
    item = NewsItem(
        id="sample-mrna-phase3",
        source="Business Wire",
        title="Moderna and Merck Announce Positive Phase 3 Results for Personalized mRNA Cancer Vaccine in Melanoma (NASDAQ: MRNA)",
        summary=(
            "Moderna, Inc. (NASDAQ: MRNA) and Merck (NYSE: MRK) today announced that their pivotal Phase 3 trial "
            "met its primary endpoint with statistically significant and clinically meaningful improvement in recurrence-free survival."
        ),
        url="https://www.businesswire.com/",
        published_at=datetime.now(timezone.utc) - timedelta(minutes=2),
        tickers=["MRNA", "MRK"],
        company_name="Moderna, Inc.",
    )
    quote = Quote(
        ticker="MRNA",
        price=116.02,
        prev_close=62.96,
        change_pct=84.28,
        session="Pre-market",
        volume=14_200_000,
        company_name="Moderna, Inc.",
    )
    return ScoredAlert(
        item=item,
        impact="HIGH",
        category="CLINICAL / FDA",
        headline_summary="Phase 3 cancer vaccine trial succeeds",
        why_it_matters=(
            "First successful late-stage trial of an mRNA cancer therapy, opening a major new commercial oncology market."
        ),
        key_risk="Regulatory approval timeline, pricing, and commercial uptake remain pending.",
        tickers=["MRNA", "MRK"],
        quote=quote,
        rule_score=7,
        ai_scored=False,
    )


def run_test_telegram(cfg: Config) -> int:
    sample = _sample_moderna_alert()
    msg = "🧪 <b>TEST ALERT (Historical Example)</b>\n\n" + format_alert_html(sample, cfg.timezone)
    if cfg.dry_run:
        print("=== DRY RUN TEST MESSAGE ===")
        print(msg)
        return 0
    send_telegram_message(cfg.telegram_bot_token, cfg.telegram_chat_id, msg)
    print("[telegram] Test alert sent successfully!")
    return 0


def run_setup_telegram(cfg: Config) -> int:
    token = cfg.telegram_bot_token
    if not token:
        print("Set TELEGRAM_BOT_TOKEN in .env or environment first, then re-run --setup-telegram.")
        return 1
    chats = detect_chat_ids(token)
    if not chats:
        print(
            "No recent messages found for this bot.\n"
            "1. Open your bot in Telegram and tap Start (or send 'hi').\n"
            "2. Re-run: python3 -m src.main --setup-telegram"
        )
        return 1
    print("Detected Telegram chats:")
    for cid, label in chats:
        print(f"  TELEGRAM_CHAT_ID={cid}   # {label}")
    return 0


def run_replay_sample(cfg: Config) -> int:
    """Verify catalyst filtering against realistic high-impact vs noise headlines."""
    now = datetime.now(timezone.utc)
    samples = [
        NewsItem(
            id="1",
            source="Business Wire",
            title="Moderna and Merck Announce Positive Phase 3 Results for Personalized Melanoma Cancer Vaccine (NASDAQ: MRNA)",
            summary="Pivotal Phase 3 trial met its primary endpoint with statistically significant improvement.",
            url="https://example.com/mrna",
            published_at=now,
            tickers=["MRNA", "MRK"],
            company_name="Moderna, Inc.",
        ),
        NewsItem(
            id="2",
            source="PR Newswire",
            title="ROSEN LAW FIRM Reminds Investors of Important Lead Plaintiff Deadline in Class Action Lawsuit Against Acme Corp (NYSE: ACME)",
            summary="Shareholder alert regarding securities fraud class action.",
            url="https://example.com/noise1",
            published_at=now,
            tickers=["ACME"],
            company_name="Acme Corp",
        ),
        NewsItem(
            id="3",
            source="PR Newswire",
            title="BioCo Receives FDA Approval for First-in-Class Rare Disease Therapy (NASDAQ: BIOC)",
            summary="U.S. FDA approves therapy following priority review.",
            url="https://example.com/fda",
            published_at=now,
            tickers=["BIOC"],
            company_name="BioCo Inc.",
        ),
        NewsItem(
            id="4",
            source="Business Wire",
            title="TechCorp Declares Quarterly Cash Dividend of $0.25 Per Share (NYSE: TECH)",
            summary="Board declares regular quarterly dividend payable next month.",
            url="https://example.com/noise2",
            published_at=now,
            tickers=["TECH"],
            company_name="TechCorp",
        ),
        NewsItem(
            id="5",
            source="PR Newswire",
            title="BigPharma Enters Definitive Agreement to Acquire TargetBio for $4.2 Billion in All-Cash Deal (NASDAQ: TBIO)",
            summary="Definitive merger agreement at $48.00 per share.",
            url="https://example.com/ma",
            published_at=now,
            tickers=["TBIO"],
            company_name="TargetBio Inc.",
        ),
        NewsItem(
            id="6",
            source="Business Wire",
            title="CloudCo to Present at Morgan Stanley Technology Conference Fireside Chat (NASDAQ: CLDC)",
            summary="CEO to participate in fireside chat next week.",
            url="https://example.com/noise3",
            published_at=now,
            tickers=["CLDC"],
            company_name="CloudCo",
        ),
    ]

    min_rank = IMPACT_RANK[cfg.min_impact]
    print(f"Running replay check (MIN_IMPACT={cfg.min_impact}):\n")
    for item in samples:
        scored = rule_evaluate(item, set(cfg.watchlist))
        status = f"PASS [{scored.impact} | {scored.category} | score={scored.rule_score}]" if (
            scored and IMPACT_RANK[scored.impact] >= min_rank
        ) else "DROP"
        print(f"  {status:48s} | {item.title[:75]}")
    print("\nSample formatted Telegram alert:\n")
    print(format_alert_html(_sample_moderna_alert(), cfg.timezone))
    return 0


def run_poll(cfg: Config) -> int:
    tickers = TickerDirectory(cfg.tickers_cache_path, cfg.sec_user_agent)
    tickers.load()
    print(f"[tickers] Loaded {len(tickers.by_ticker)} SEC-listed US tickers.")

    gemini = GeminiRotator(cfg.gemini_api_keys, cfg.gemini_model)
    if gemini.enabled:
        print(f"[gemini] Enabled with {len(cfg.gemini_api_keys)} rotating key(s) ({cfg.gemini_model}).")

    state = StateStore(cfg.state_path)
    state.load()

    items = fetch_all_news(
        tickers=tickers,
        sec_user_agent=cfg.sec_user_agent,
        finnhub_api_key=cfg.finnhub_api_key,
    )
    print(f"[poll] Fetched {len(items)} total items across all sources.")

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(minutes=cfg.max_item_age_minutes)
    watchlist = set(cfg.watchlist)
    min_rank = IMPACT_RANK[cfg.min_impact]

    # On very first real run (cold cache), keep a tighter recency window (15 min) so we never spam backlog
    effective_cutoff = (
        (now - timedelta(minutes=15))
        if (state.is_cold_start and not cfg.dry_run)
        else cutoff
    )
    if state.is_cold_start and not cfg.dry_run:
        print("[state] Cold start detected — only alerting on items from the last 15 minutes (seeding older items).")

    quote_cache: dict[str, Quote | None] = {}

    def _get_quote(symbol: str) -> Quote | None:
        if symbol not in quote_cache:
            quote_cache[symbol] = fetch_quote(symbol)
        return quote_cache[symbol]

    candidates: list[ScoredAlert] = []
    batch_seen_titles: set[str] = set()
    skipped_seen = 0
    skipped_old = 0

    for item in items:
        norm_title = item.title.strip().lower()
        if state.is_seen(item.id, item.title) or norm_title in batch_seen_titles:
            skipped_seen += 1
            continue
        batch_seen_titles.add(norm_title)

        # Mark seen regardless so we don't re-process on the next 5-minute poll
        if not cfg.dry_run:
            state.mark_seen(item.id, item.title)

        if item.published_at < effective_cutoff:
            skipped_old += 1
            continue

        # For SEC 8-K, grab quote first so we can filter out quiet routine 8-Ks
        pre_quote = None
        if item.source == "SEC 8-K" and item.tickers:
            pre_quote = _get_quote(item.tickers[0])

        scored = rule_evaluate(item, watchlist=watchlist, quote=pre_quote)
        if not scored:
            continue

        # Enrich candidate with live premarket/regular/after-hours quote
        if scored.quote is None and scored.tickers:
            scored.quote = _get_quote(scored.tickers[0])
            # Re-evaluate impact if stock is making a huge move right now
            if scored.quote and abs(scored.quote.change_pct) >= 12.0 and scored.impact == "MEDIUM":
                scored.impact = "HIGH"

        # Skip illiquid sub-$1 penny stocks unless ticker is explicitly in WATCHLIST
        if (
            cfg.min_price > 0
            and scored.quote is not None
            and scored.quote.price < cfg.min_price
            and not any(t in watchlist for t in scored.tickers)
        ):
            print(
                f"[filter] Skipped penny stock (${scored.quote.price:.2f} < ${cfg.min_price:.2f}): "
                f"{','.join(scored.tickers)}"
            )
            continue

        # Optional Stage-2 Gemini AI classification (auto-rotates through GEMINI_API_KEYS)
        if gemini.enabled:
            scored = refine_with_gemini(scored, gemini)

        if IMPACT_RANK.get(scored.impact, 0) < min_rank:
            print(
                f"[filter] Dropped after scoring ({scored.impact}): "
                f"{','.join(scored.tickers) or 'N/A'} — {item.title[:80]}"
            )
            continue

        if state.is_ticker_in_cooldown(scored.tickers, scored.category):
            print(
                f"[dedup] Cooldown active for {scored.tickers[0]} ({scored.category}) — skipping duplicate."
            )
            continue

        candidates.append(scored)

    # Layer 2 & 3: Top 20/100 (daily + 30m flash), Broad Market/Macro shocks, & Big-Cap Breakouts
    mover_alerts_added = 0
    if cfg.enable_mover_scanner:
        movers = scan_sudden_movers(
            top20_pct=cfg.top20_move_pct,
            top100_pct=cfg.top100_move_pct,
            top20_30m_pct=cfg.top20_30m_pct,
            top100_30m_pct=cfg.top100_30m_pct,
            big_mover_pct=cfg.big_mover_pct,
            big_mover_min_mcap_b=cfg.big_mover_min_mcap_b,
            enable_macro=cfg.enable_macro_scanner,
            gemini=gemini,
        )
        for _tier, step_pct, mover_alert in movers:
            sym = mover_alert.tickers[0] if mover_alert.tickers else ""
            pct = mover_alert.quote.change_pct if mover_alert.quote else 0.0
            if not sym:
                continue
            effective_step = min(step_pct, cfg.mover_step_pct) if _tier.startswith("MARKET") else cfg.mover_step_pct
            if not cfg.dry_run and not state.should_alert_mover(sym, pct, effective_step):
                print(f"[movers] Cooldown active for {sym} ({pct:+.1f}%) — skipping duplicate.")
                continue
            candidates.append(mover_alert)
            mover_alerts_added += 1

    # Sort highest impact / score first and cap per-run alerts
    candidates.sort(
        key=lambda a: (IMPACT_RANK.get(a.impact, 0), a.rule_score, a.item.published_at),
        reverse=True,
    )
    to_send = candidates[: cfg.max_alerts_per_run]

    print(
        f"[poll] Summary: seen_skip={skipped_seen}, old_skip={skipped_old}, "
        f"movers={mover_alerts_added}, qualified={len(candidates)}, sending={len(to_send)}"
    )

    sent_count = 0
    for alert in to_send:
        msg = format_alert_html(alert, cfg.timezone)
        if cfg.dry_run:
            print("\n" + "=" * 60)
            print(msg)
            print("=" * 60)
            sent_count += 1
        else:
            if not cfg.telegram_bot_token or not cfg.telegram_chat_id:
                print(
                    "[error] TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required to push alerts. "
                    "Use --dry-run to preview locally."
                )
                return 1
            try:
                send_telegram_message(cfg.telegram_bot_token, cfg.telegram_chat_id, msg)
                if alert.item.id.startswith("mover:") and alert.tickers and alert.quote:
                    state.mark_mover_alerted(alert.tickers[0], alert.quote.change_pct)
                else:
                    state.mark_alert_sent(alert.tickers, alert.category)
                sent_count += 1
                print(
                    f"[sent] {alert.impact} | {','.join(alert.tickers) or 'MARKET'} | "
                    f"{alert.headline_summary[:70]}"
                )
                time.sleep(0.3)
            except Exception as exc:
                print(f"[error] Failed to send alert for {','.join(alert.tickers) or 'MARKET'}: {exc}")

    if not cfg.dry_run:
        state.prune_and_save()
        print(f"[state] Saved {len(state.seen_ids)} seen item IDs to {cfg.state_path}.")

    print(f"[done] Alerts delivered: {sent_count}")
    return 0


def run_digest(cfg: Config, *, force: bool = False) -> int:
    gemini = GeminiRotator(cfg.gemini_api_keys, cfg.gemini_model)
    msg, stats = build_investment_digest(
        tz_name=cfg.timezone,
        gemini=gemini,
        force=force or cfg.digest_always_send,
    )
    print(f"[digest] Stats: {stats}")
    if not msg:
        return 0
    if cfg.dry_run:
        print("\n" + "=" * 60)
        print(msg)
        print("=" * 60)
        return 0
    if not cfg.telegram_bot_token or not cfg.telegram_chat_id:
        print("[error] TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required to send digest.")
        return 1
    send_telegram_message(cfg.telegram_bot_token, cfg.telegram_chat_id, msg)
    print("[digest] Investment Opportunity Digest sent to Telegram!")
    return 0


def main(argv: list[str] | None = None) -> int:
    _load_dotenv()

    parser = argparse.ArgumentParser(
        description="Free Stock Catalyst News Radar with Telegram push alerts."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Poll live feeds and print matching alerts without sending to Telegram or saving state.",
    )
    parser.add_argument(
        "--test-telegram",
        action="store_true",
        help="Send a sample Moderna-style test alert to verify Telegram credentials.",
    )
    parser.add_argument(
        "--setup-telegram",
        action="store_true",
        help="Auto-detect your TELEGRAM_CHAT_ID from recent messages sent to your bot.",
    )
    parser.add_argument(
        "--replay-sample",
        action="store_true",
        help="Run built-in high-impact vs noise sample headlines through the filter.",
    )
    parser.add_argument(
        "--digest",
        action="store_true",
        help="Run the multi-timeframe (1W / 1M / 52W-high) Investment Opportunity Digest.",
    )
    parser.add_argument(
        "--force-digest",
        action="store_true",
        help="Always send the Investment Opportunity Digest even on quiet mid-week days.",
    )
    args = parser.parse_args(argv)

    cfg = Config.from_env(dry_run_override=True if args.dry_run else None)

    if args.setup_telegram:
        return run_setup_telegram(cfg)
    if args.test_telegram:
        return run_test_telegram(cfg)
    if args.replay_sample:
        return run_replay_sample(cfg)
    if args.digest or args.force_digest:
        return run_digest(cfg, force=args.force_digest)
    return run_poll(cfg)


if __name__ == "__main__":
    sys.exit(main())
