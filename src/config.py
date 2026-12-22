from __future__ import annotations

import os
from dataclasses import dataclass, field

from .gemini import parse_api_keys


def _env_bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None or val == "":
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    val = os.getenv(name)
    if val is None or val.strip() == "":
        return default
    try:
        return int(val.strip())
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    val = os.getenv(name)
    if val is None or val.strip() == "":
        return default
    try:
        return float(val.strip())
    except ValueError:
        return default


def _env_list(name: str) -> list[str]:
    val = os.getenv(name, "")
    if not val.strip():
        return []
    return [item.strip().upper() for item in val.split(",") if item.strip()]


@dataclass
class Config:
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    gemini_api_keys: list[str] = field(default_factory=list)
    gemini_model: str = "gemini-2.5-flash"
    finnhub_api_key: str = ""
    sec_user_agent: str = "StockCatalystRadar contact@catalystradar.app"
    min_impact: str = "HIGH"  # HIGH or MEDIUM
    min_price: float = 1.0  # skip sub-$1 illiquid penny stocks (set 0 to disable)
    enable_mover_scanner: bool = True
    enable_macro_scanner: bool = True
    top20_move_pct: float = 7.0
    top100_move_pct: float = 10.0
    top20_30m_pct: float = 4.0
    top100_30m_pct: float = 6.0
    big_mover_pct: float = 20.0
    big_mover_min_mcap_b: float = 2.0
    mover_step_pct: float = 5.0  # re-alert same stock only if it moves another >=5%
    digest_always_send: bool = False
    max_item_age_minutes: int = 480
    max_alerts_per_run: int = 8
    timezone: str = "Asia/Bangkok"
    state_path: str = "state/seen.json"
    tickers_cache_path: str = "state/sec_tickers.json"
    watchlist: list[str] = field(default_factory=list)
    dry_run: bool = False

    @classmethod
    def from_env(cls, *, dry_run_override: bool | None = None) -> "Config":
        min_impact = os.getenv("MIN_IMPACT", "HIGH").strip().upper()
        if min_impact not in {"HIGH", "MEDIUM"}:
            min_impact = "HIGH"

        dry_run = _env_bool("DRY_RUN", False)
        if dry_run_override is not None:
            dry_run = dry_run_override

        return cls(
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
            telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
            gemini_api_keys=parse_api_keys(
                os.getenv("GEMINI_API_KEYS", ""),
                os.getenv("GEMINI_API_KEY", ""),
            ),
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash",
            finnhub_api_key=os.getenv("FINNHUB_API_KEY", "").strip(),
            sec_user_agent=os.getenv(
                "SEC_USER_AGENT",
                "StockCatalystRadar contact@catalystradar.app",
            ).strip(),
            min_impact=min_impact,
            min_price=_env_float("MIN_PRICE", 1.0),
            enable_mover_scanner=_env_bool("ENABLE_MOVER_SCANNER", True),
            enable_macro_scanner=_env_bool("ENABLE_MACRO_SCANNER", True),
            top20_move_pct=_env_float("TOP20_MOVE_PCT", 7.0),
            top100_move_pct=_env_float("TOP100_MOVE_PCT", 10.0),
            top20_30m_pct=_env_float("TOP20_30M_PCT", 4.0),
            top100_30m_pct=_env_float("TOP100_30M_PCT", 6.0),
            big_mover_pct=_env_float("BIG_MOVER_PCT", 20.0),
            big_mover_min_mcap_b=_env_float("BIG_MOVER_MIN_MCAP_B", 2.0),
            mover_step_pct=_env_float("MOVER_STEP_PCT", 5.0),
            digest_always_send=_env_bool("DIGEST_ALWAYS_SEND", False),
            max_item_age_minutes=_env_int("MAX_ITEM_AGE_MINUTES", 480),
            max_alerts_per_run=_env_int("MAX_ALERTS_PER_RUN", 8),
            timezone=os.getenv("TIMEZONE", "Asia/Bangkok").strip() or "Asia/Bangkok",
            state_path=os.getenv("STATE_PATH", "state/seen.json").strip() or "state/seen.json",
            tickers_cache_path=os.getenv("TICKERS_CACHE_PATH", "state/sec_tickers.json").strip()
            or "state/sec_tickers.json",
            watchlist=_env_list("WATCHLIST"),
            dry_run=dry_run,
        )
