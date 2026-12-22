from __future__ import annotations

import email.utils
import html
import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .tickers import TickerDirectory

TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")
CIK_IN_TITLE_RE = re.compile(r"\((\d{7,10})\)")
EDGAR_ITEM_RE = re.compile(r"Item\s+(\d+\.\d+)", re.IGNORECASE)

# SEC 8-K item codes that are commonly market-moving
MATERIAL_8K_ITEMS = {
    "1.01": "Entry into Material Agreement",
    "1.02": "Termination of Material Agreement",
    "1.03": "Bankruptcy / Receivership",
    "2.01": "Completion of Acquisition or Disposition",
    "2.02": "Results of Operations / Earnings",
    "2.06": "Material Impairments",
    "3.01": "Delisting / Listing Notice",
    "4.02": "Non-Reliance on Financial Statements",
    "5.01": "Changes in Control",
    "5.02": "CEO / Executive Departure or Appointment",
    "7.01": "Regulation FD Disclosure",
    "8.01": "Other Material Events",
}

RSS_FEEDS: list[tuple[str, str, bool]] = [
    # (source_name, url, allow_name_match)
    # Financial breaking journalism (macro, policy, sector & mega-cap news)
    ("CNBC Top", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114", True),
    ("CNBC Markets", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258", True),
    ("CNBC Tech", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=19854910", True),
    ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories", True),
    ("Seeking Alpha", "https://seekingalpha.com/market_currents.xml", True),
    # Official corporate press wires & FDA
    ("Business Wire", "https://feed.businesswire.com/rss/home/?rss=G1QFDERJXkJeGVtQXg==", False),
    ("PR Newswire", "https://www.prnewswire.com/rss/news-releases-list.rss", False),
    ("PR Newswire Health", "https://www.prnewswire.com/rss/health-latest-news/health-latest-news-list.rss", False),
    ("PR Newswire Finance", "https://www.prnewswire.com/rss/financial-services-latest-news/financial-services-latest-news-list.rss", False),
    ("PR Newswire Tech", "https://www.prnewswire.com/rss/business-technology-latest-news/business-technology-latest-news-list.rss", False),
    ("FDA Press", "https://www.fda.gov/about-fda/contact-fda/stay-informed/rss-feeds/press-releases/rss.xml", True),
    ("FDA Drugs", "https://www.fda.gov/about-fda/contact-fda/stay-informed/rss-feeds/drugs/rss.xml", True),
]

SEC_8K_ATOM_URL = (
    "https://www.sec.gov/cgi-bin/browse-edgar"
    "?action=getcurrent&type=8-K&company=&dateb=&owner=include&start=0&count=40&output=atom"
)


@dataclass
class NewsItem:
    id: str
    source: str
    title: str
    summary: str
    url: str
    published_at: datetime
    tickers: list[str] = field(default_factory=list)
    company_name: str = ""
    raw_items: list[str] = field(default_factory=list)  # e.g. SEC 8-K item codes


def _clean_text(text: str) -> str:
    if not text:
        return ""
    unescaped = html.unescape(text)
    stripped = TAG_RE.sub(" ", unescaped)
    return WS_RE.sub(" ", stripped).strip()


def _parse_datetime(raw: str | None) -> datetime:
    if not raw:
        return datetime.now(timezone.utc)
    raw = raw.strip()
    # Try RFC 2822 (RSS pubDate)
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass
    # Try ISO 8601 (Atom updated/published)
    try:
        iso = raw.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return datetime.now(timezone.utc)


def _fetch_bytes(url: str, user_agent: str, timeout: int = 12) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": user_agent,
            "Accept": "application/rss+xml, application/atom+xml, application/xml, application/json, text/xml, */*",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _child_text(elem: ET.Element, *names: str) -> str:
    wanted = set(names)
    for child in elem:
        if _local_name(child.tag) in wanted and child.text:
            return child.text.strip()
    return ""


def fetch_rss_feed(
    source_name: str,
    url: str,
    tickers: TickerDirectory,
    user_agent: str,
    allow_name_match: bool = False,
) -> list[NewsItem]:
    data = _fetch_bytes(url, user_agent=user_agent)
    root = ET.fromstring(data)
    items: list[NewsItem] = []

    for node in root.iter():
        tag = _local_name(node.tag)
        if tag not in {"item", "entry"}:
            continue
        title = _clean_text(_child_text(node, "title"))
        if not title:
            continue

        link = _child_text(node, "link")
        if not link:
            for child in node:
                if _local_name(child.tag) == "link" and child.attrib.get("href"):
                    link = child.attrib["href"].strip()
                    break

        guid = _child_text(node, "guid", "id") or link or title
        summary = _clean_text(_child_text(node, "description", "summary", "content"))
        pub_raw = _child_text(node, "pubDate", "published", "updated", "date")
        published_at = _parse_datetime(pub_raw)

        combined = f"{title} {summary[:600]}"
        extracted = tickers.extract_tickers(
            combined,
            allow_name_match=allow_name_match,
            title_only=title,
        )
        company_name = ""
        if extracted:
            info = tickers.lookup_ticker(extracted[0])
            if info:
                company_name = info.title

        items.append(
            NewsItem(
                id=guid,
                source=source_name,
                title=title,
                summary=summary[:1000],
                url=link,
                published_at=published_at,
                tickers=extracted,
                company_name=company_name,
            )
        )

    return items


def fetch_sec_8k(tickers: TickerDirectory, sec_user_agent: str) -> list[NewsItem]:
    data = _fetch_bytes(SEC_8K_ATOM_URL, user_agent=sec_user_agent)
    root = ET.fromstring(data)
    items: list[NewsItem] = []

    for entry in root.iter():
        if _local_name(entry.tag) != "entry":
            continue
        raw_title = _clean_text(_child_text(entry, "title"))
        # Skip amendments or non-8K noise if any
        if not raw_title.startswith("8-K"):
            continue
        # Only issuer filings (skip "Reporting" duplicates)
        if "(Filer)" not in raw_title:
            continue

        link = ""
        for child in entry:
            if _local_name(child.tag) == "link" and child.attrib.get("href"):
                link = child.attrib["href"].strip()
                break

        guid = _child_text(entry, "id") or link or raw_title
        summary = _clean_text(_child_text(entry, "summary"))
        updated = _child_text(entry, "updated")
        published_at = _parse_datetime(updated)

        cik_match = CIK_IN_TITLE_RE.search(raw_title)
        info = tickers.lookup_cik(cik_match.group(1)) if cik_match else None
        if not info:
            # Skip unlisted/private filers without a US public ticker
            continue

        item_codes = sorted(set(EDGAR_ITEM_RE.findall(summary)))
        material_labels = [
            f"Item {code} ({MATERIAL_8K_ITEMS[code]})"
            for code in item_codes
            if code in MATERIAL_8K_ITEMS
        ]
        # Skip purely clerical 8-Ks (e.g., Item 5.07 shareholder vote only, Item 5.03 bylaws)
        if item_codes and not material_labels:
            continue

        label_str = "; ".join(material_labels) if material_labels else "Form 8-K Material Event"
        title = f"{info.title} ({info.ticker}) files 8-K: {label_str}"

        items.append(
            NewsItem(
                id=guid,
                source="SEC 8-K",
                title=title,
                summary=summary[:1000],
                url=link,
                published_at=published_at,
                tickers=[info.ticker],
                company_name=info.title,
                raw_items=item_codes,
            )
        )

    return items


def fetch_finnhub_news(api_key: str, tickers: TickerDirectory) -> list[NewsItem]:
    """Optional free Finnhub market & M&A news feed (60 req/min free tier)."""
    if not api_key:
        return []
    items: list[NewsItem] = []
    for category in ("general", "merger"):
        url = (
            "https://finnhub.io/api/v1/news?"
            + urllib.parse.urlencode({"category": category, "token": api_key})
        )
        try:
            data = json.loads(_fetch_bytes(url, user_agent="CatalystRadar/1.0").decode("utf-8"))
        except Exception as exc:
            print(f"[feeds] Finnhub ({category}) error: {exc}")
            continue

        if not isinstance(data, list):
            continue

        for row in data[:35]:
            headline = _clean_text(str(row.get("headline", "")))
            summary = _clean_text(str(row.get("summary", "")))
            link = str(row.get("url", "")).strip()
            ts = row.get("datetime")
            if not headline or not ts:
                continue
            published_at = datetime.fromtimestamp(int(ts), tz=timezone.utc)
            related = str(row.get("related", "")).strip()
            extracted = tickers.extract_tickers(f"{headline} {summary[:400]}")
            if related:
                for sym in related.split(","):
                    sym = sym.strip().upper()
                    if sym and tickers.lookup_ticker(sym) and sym not in extracted:
                        extracted.append(sym)

            company_name = ""
            if extracted:
                info = tickers.lookup_ticker(extracted[0])
                if info:
                    company_name = info.title

            src = str(row.get("source", "")).strip() or f"Finnhub ({category})"
            items.append(
                NewsItem(
                    id=f"finnhub:{row.get('id', link)}",
                    source=src,
                    title=headline,
                    summary=summary[:1000],
                    url=link,
                    published_at=published_at,
                    tickers=extracted[:5],
                    company_name=company_name,
                )
            )
    return items


def fetch_all_news(
    tickers: TickerDirectory,
    sec_user_agent: str,
    finnhub_api_key: str = "",
) -> list[NewsItem]:
    all_items: list[NewsItem] = []

    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = {}
        for name, url, allow_name_match in RSS_FEEDS:
            fut = pool.submit(
                fetch_rss_feed,
                name,
                url,
                tickers,
                sec_user_agent,
                allow_name_match,
            )
            futures[fut] = name

        futures[pool.submit(fetch_sec_8k, tickers, sec_user_agent)] = "SEC 8-K"
        if finnhub_api_key:
            futures[pool.submit(fetch_finnhub_news, finnhub_api_key, tickers)] = "Finnhub"

        for fut in as_completed(futures):
            name = futures[fut]
            try:
                batch = fut.result()
                print(f"[feeds] {name:20s} -> {len(batch)} items")
                all_items.extend(batch)
            except Exception as exc:
                print(f"[feeds] {name:20s} -> ERROR: {exc}")

    # Sort newest first
    all_items.sort(key=lambda item: item.published_at, reverse=True)
    return all_items
