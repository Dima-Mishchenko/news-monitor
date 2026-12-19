from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from dataclasses import dataclass

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
CACHE_TTL_SECONDS = 7 * 24 * 3600  # refresh weekly

# Exchanges commonly referenced in press releases
EXCHANGE_TICKER_RE = re.compile(
    r"\b(?:NASDAQ|Nasdaq|NYSE|NYSE\s+American|NYSE\s+Arca|AMEX|OTCQB|OTCQX|CBOE)"
    r"\s*(?:GS|GM|CM|Capital\s+Market|Global\s+Select|Global\s+Market)?\s*[:\-]\s*"
    r"\$?([A-Z]{1,5}(?:[.-][A-Z])?)\b"
)

# Standalone $TICKER cashtags
CASHTAG_RE = re.compile(r"(?<!\w)\$([A-Z]{2,5})\b")

# Common English/finance acronyms that look like tickers but shouldn't match loosely
TICKER_STOPWORDS = {
    "AI", "ALL", "AM", "AN", "ARE", "AS", "AT", "BE", "BIG", "BY", "CAN", "CEO", "CFO",
    "COO", "CTO", "DAY", "DO", "FDA", "FOR", "GET", "GO", "HAS", "HE", "HER", "HIM",
    "HIS", "HOW", "IN", "INC", "IPO", "IS", "IT", "ITS", "LAW", "LLC", "LTD", "MAY",
    "NEW", "NO", "NOT", "NOW", "OF", "OFF", "ON", "ONE", "OR", "OUR", "OUT", "OWN",
    "PER", "PR", "PRO", "Q1", "Q2", "Q3", "Q4", "RUN", "SAY", "SEC", "SEE", "SHE",
    "SO", "THE", "TOP", "TWO", "UK", "UP", "US", "USA", "USD", "USE", "VIA", "WAY",
    "WE", "WHO", "WHY", "WIN", "YOU", "YOUR",
}


@dataclass(frozen=True)
class CompanyInfo:
    ticker: str
    cik: str
    title: str


class TickerDirectory:
    """SEC-backed lookup for US public tickers, CIKs, and company names."""

    def __init__(self, cache_path: str, sec_user_agent: str) -> None:
        self.cache_path = cache_path
        self.sec_user_agent = sec_user_agent
        self.by_ticker: dict[str, CompanyInfo] = {}
        self.by_cik: dict[str, CompanyInfo] = {}
        self._name_index: list[tuple[str, CompanyInfo]] = []

    def load(self) -> None:
        raw = self._load_or_fetch_raw()
        if not raw:
            return
        for entry in raw.values():
            ticker = str(entry.get("ticker", "")).strip().upper()
            title = str(entry.get("title", "")).strip()
            cik_num = entry.get("cik_str")
            if not ticker or cik_num is None:
                continue
            cik = str(int(cik_num)).zfill(10)
            info = CompanyInfo(ticker=ticker, cik=cik, title=title)
            if ticker not in self.by_ticker:
                self.by_ticker[ticker] = info
            if cik not in self.by_cik:
                self.by_cik[cik] = info

        # Build normalized name index for fallback matching (e.g., FDA releases)
        seen_names: set[str] = set()
        for info in self.by_ticker.values():
            norm = _normalize_company_name(info.title)
            if len(norm) >= 5 and norm not in seen_names:
                seen_names.add(norm)
                self._name_index.append((norm, info))

    def _load_or_fetch_raw(self) -> dict:
        if os.path.exists(self.cache_path):
            age = time.time() - os.path.getmtime(self.cache_path)
            if age < CACHE_TTL_SECONDS:
                try:
                    with open(self.cache_path, "r", encoding="utf-8") as f:
                        return json.load(f)
                except Exception:
                    pass

        try:
            req = urllib.request.Request(
                SEC_TICKERS_URL,
                headers={
                    "User-Agent": self.sec_user_agent,
                    "Accept": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            parent = os.path.dirname(self.cache_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(self.cache_path, "w", encoding="utf-8") as f:
                json.dump(data, f)
            return data
        except Exception as exc:
            print(f"[tickers] Warning: failed to fetch SEC tickers: {exc}")
            if os.path.exists(self.cache_path):
                try:
                    with open(self.cache_path, "r", encoding="utf-8") as f:
                        return json.load(f)
                except Exception:
                    return {}
            return {}

    def lookup_cik(self, cik: str) -> CompanyInfo | None:
        digits = re.sub(r"\D", "", cik or "")
        if not digits:
            return None
        return self.by_cik.get(digits.zfill(10))

    def lookup_ticker(self, ticker: str) -> CompanyInfo | None:
        return self.by_ticker.get((ticker or "").strip().upper())

    def extract_tickers(self, text: str, *, allow_name_match: bool = False) -> list[str]:
        """Extract verified US public stock tickers from headline/summary text."""
        found: list[str] = []
        seen: set[str] = set()

        def _add(sym: str) -> None:
            sym = sym.strip().upper().replace(".", "-")
            if not sym or sym in seen:
                return
            if self.by_ticker:
                if sym not in self.by_ticker:
                    return
            elif sym in TICKER_STOPWORDS:
                return
            seen.add(sym)
            found.append(sym)

        # 1. Explicit exchange notation: (NASDAQ: MRNA), (NYSE: MRK)
        for match in EXCHANGE_TICKER_RE.finditer(text):
            _add(match.group(1))

        # 2. Explicit $CASHTAGS
        for match in CASHTAG_RE.finditer(text):
            sym = match.group(1)
            if sym not in TICKER_STOPWORDS:
                _add(sym)

        # 3. Optional company-name matching (useful for FDA press releases with no ticker)
        if allow_name_match and not found and self._name_index:
            lowered = " " + re.sub(r"[^a-z0-9]+", " ", text.lower()) + " "
            for norm_name, info in self._name_index:
                if f" {norm_name} " in lowered:
                    _add(info.ticker)
                    if len(found) >= 3:
                        break

        return found[:5]


_CORP_SUFFIX_RE = re.compile(
    r"\b(?:inc|incorporated|corp|corporation|co|company|ltd|limited|plc|nv|sa|ag|se|lp|llc|holdings|holding|group|pharmaceuticals|pharma|therapeutics|biosciences|biotechnology|biotech|technologies|technology|international|systems|enterprises|solutions)\b"
)


def _normalize_company_name(title: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\s]", " ", title.lower())
    cleaned = _CORP_SUFFIX_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    # Avoid generic single short words matching randomly
    if len(cleaned) < 5 or cleaned in {"apple", "meta", "target", "block", "coach", "delta", "united", "general", "first", "american", "national", "global", "capital", "digital", "energy", "health", "medical", "pacific", "standard", "western", "eastern", "northern", "southern"}:
        return ""
    return cleaned
