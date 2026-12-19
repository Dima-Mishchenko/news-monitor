from __future__ import annotations

import hashlib
import json
import os
import re
import time

RETENTION_SECONDS = 7 * 24 * 3600  # keep dedup history for 7 days
TICKER_COOLDOWN_SECONDS = 4 * 3600  # avoid duplicate wire/8-K alerts for same ticker+category within 4h

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _title_fingerprint(title: str) -> str:
    norm = _NON_ALNUM_RE.sub(" ", title.lower()).strip()
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16]


class StateStore:
    """JSON-backed deduplication store persisted across GitHub Actions runs via cache."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.seen_ids: dict[str, float] = {}
        self.seen_titles: dict[str, float] = {}
        self.sent_ticker_keys: dict[str, float] = {}
        self.mover_alerts: dict[str, dict] = {}
        self.is_cold_start: bool = True

    def load(self) -> None:
        if not os.path.exists(self.path):
            self.is_cold_start = True
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.seen_ids = {str(k): float(v) for k, v in (data.get("seen_ids") or {}).items()}
            self.seen_titles = {str(k): float(v) for k, v in (data.get("seen_titles") or {}).items()}
            self.sent_ticker_keys = {
                str(k): float(v) for k, v in (data.get("sent_ticker_keys") or {}).items()
            }
            self.mover_alerts = {
                str(k): dict(v) for k, v in (data.get("mover_alerts") or {}).items() if isinstance(v, dict)
            }
            self.is_cold_start = len(self.seen_ids) == 0
        except Exception as exc:
            print(f"[state] Warning: could not read state file ({exc}); starting fresh.")
            self.is_cold_start = True

    def is_seen(self, item_id: str, title: str) -> bool:
        if item_id in self.seen_ids:
            return True
        fp = _title_fingerprint(title)
        return fp in self.seen_titles

    def mark_seen(self, item_id: str, title: str) -> None:
        now = time.time()
        self.seen_ids[item_id] = now
        self.seen_titles[_title_fingerprint(title)] = now

    def is_ticker_in_cooldown(self, tickers: list[str], category: str) -> bool:
        if not tickers:
            return False
        now = time.time()
        key = f"{tickers[0].upper()}::{category.upper()}"
        ts = self.sent_ticker_keys.get(key)
        return ts is not None and (now - ts) < TICKER_COOLDOWN_SECONDS

    def mark_alert_sent(self, tickers: list[str], category: str) -> None:
        if not tickers:
            return
        key = f"{tickers[0].upper()}::{category.upper()}"
        self.sent_ticker_keys[key] = time.time()

    def should_alert_mover(self, ticker: str, change_pct: float, step_pct: float = 5.0) -> bool:
        """Alert once per move threshold; only re-alert if price extends >= step_pct or flips sign."""
        sym = ticker.upper()
        prev = self.mover_alerts.get(sym)
        if not prev:
            return True
        last_pct = float(prev.get("pct", 0.0))
        last_ts = float(prev.get("ts", 0.0))
        # Ignore identical frozen quote (e.g., weekends / holidays / overnight)
        if abs(change_pct - last_pct) < 0.15:
            return False
        # Reset after 16 hours (new trading day)
        if (time.time() - last_ts) >= 16 * 3600:
            return True
        # Flip from positive to negative or vice versa
        if (change_pct > 0) != (last_pct > 0):
            return True
        # Require meaningful further extension in the same direction
        return abs(change_pct) >= abs(last_pct) + step_pct

    def mark_mover_alerted(self, ticker: str, change_pct: float) -> None:
        self.mover_alerts[ticker.upper()] = {
            "pct": round(change_pct, 2),
            "ts": time.time(),
        }

    def prune_and_save(self) -> None:
        now = time.time()
        cutoff = now - RETENTION_SECONDS
        self.seen_ids = {k: v for k, v in self.seen_ids.items() if v >= cutoff}
        self.seen_titles = {k: v for k, v in self.seen_titles.items() if v >= cutoff}
        self.sent_ticker_keys = {k: v for k, v in self.sent_ticker_keys.items() if v >= cutoff}
        self.mover_alerts = {
            k: v for k, v in self.mover_alerts.items() if float(v.get("ts", 0.0)) >= cutoff
        }

        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "seen_ids": self.seen_ids,
                    "seen_titles": self.seen_titles,
                    "sent_ticker_keys": self.sent_ticker_keys,
                    "mover_alerts": self.mover_alerts,
                    "updated_at": now,
                },
                f,
                separators=(",", ":"),
            )
