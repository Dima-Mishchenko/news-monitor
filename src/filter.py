from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from .feeds import NewsItem
from .market import Quote

# ---------------------------------------------------------------------------
# Stage 1: Hard noise exclusions (drop PR spam & opinion/clickbait articles)
# ---------------------------------------------------------------------------
NOISE_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\bclass\s+action\b", re.I),
    re.compile(r"\bsecurities\s+fraud\b", re.I),
    re.compile(r"\bshareholder\s+(?:alert|notice|investigation|lawsuit)\b", re.I),
    re.compile(r"\blead\s+plaintiff\s+deadline\b", re.I),
    re.compile(r"\breminds\s+(?:investors|shareholders)\b", re.I),
    re.compile(
        r"\b(?:rosen\s+law|pomerantz|kessler\s+topaz|glancy\s+prongay|levi\s*&\s*korsinsky|"
        r"schall\s+law|bronstein,?\s+gewirtz|faruqi\s*&\s*faruqi|hagens\s+berman|"
        r"robbins\s+geller|bernstein\s+liebhard|scott\+scott|kahn\s+swick|rigrodsky|"
        r"halper\s+sadeh|weiss\s+law|brodsky\s*&\s*smith|moore\s+kuehn)\b",
        re.I,
    ),
    re.compile(r"\bto\s+(?:present|participate|host|speak|appear)\s+at\b", re.I),
    re.compile(r"\bfireside\s+chat\b", re.I),
    re.compile(r"\b(?:to\s+report|announces\s+date\s+for|schedules)\b.{0,50}\b(?:earnings|results|conference\s+call)\b", re.I),
    re.compile(r"\bdeclares\s+(?:quarterly|monthly|regular|cash)\s+dividend\b", re.I),
    re.compile(r"\bquarterly\s+cash\s+dividend\b", re.I),
    re.compile(r"\bmarket\s+(?:size|share|forecast|report)\b.{0,40}\b(?:reach|grow|cagr|billion|203\d)\b", re.I),
    re.compile(r"\bresearch\s+and\s+markets\b|\bprecedence\s+research\b|\bfortune\s+business\s+insights\b|\bgrand\s+view\s+research\b", re.I),
    re.compile(r"\bfiles\s+form\s+(?:10-q|10-k|20-f|s-3|424b)\b", re.I),
    re.compile(r"\bannounces\s+(?:closing|pricing)\s+of\b.{0,40}\b(?:public\s+offering|notes|bonds|senior\s+notes)\b", re.I),
    re.compile(r"\bannual\s+meeting\s+of\s+(?:stockholders|shareholders)\b", re.I),
    re.compile(r"\bwebinar\b|\bpodcast\b|\bwhite\s+paper\b|\bebook\b", re.I),
    # Journalism opinion / personal finance / clickbait fluff
    re.compile(r"^(?:opinion|commentary|analysis|watch|cramer|jim\s+cramer)\b", re.I),
    re.compile(r"\b(?:should\s+you\s+buy|stocks\s+to\s+buy|how\s+to\s+retire|personal\s+finance|best\s+credit\s+cards|homeowners\s+should\s+do|person\s+of\s+the\s+year|year\s+in\s+review|my\s+top\s+\d+\s+stocks)\b", re.I),
    re.compile(r"\b(?:why\s+four\s+trading\s+days|santa\s+claus\s+rally|prediction[s]?\s+for\s+20\d\d)\b", re.I),
]

JOURNALISM_SOURCES = {"CNBC Top", "CNBC Markets", "CNBC Tech", "MarketWatch", "Seeking Alpha"}

# ---------------------------------------------------------------------------
# Stage 1: Catalyst rules (corporate catalysts + macro/policy/geopolitical shocks)
# Each rule: (category, weight, regex)
# ---------------------------------------------------------------------------
CATALYST_RULES: list[tuple[str, int, re.Pattern[str]]] = [
    # 0. Macro, Central Banks, Policy & Geopolitical Market Shocks
    (
        "MACRO / POLICY",
        5,
        re.compile(
            r"\b(?:(?:fed|federal\s+reserve|ecb|european\s+central\s+bank|boj|bank\s+of\s+japan|bank\s+of\s+england|pboc|japan|china)\b.{0,60}\b(?:raises\s+rates|cuts\s+rates|rate\s+hike|rate\s+cut|emergency\s+rate|surprise\s+hold|hikes\s+rates|slashes\s+rates)|"
            r"(?:house|senate|congress|white\s+house|trump|u\.?s\.?|china|eu)\b.{0,70}\b(?:export\s+controls|tariffs?\s+on|bans?\s+(?:chips?|ai|exports?|imports?)|sanctions?\s+on|passes\s+bill\b.{0,40}\b(?:export|chip|ai|tariff|tax|energy|crypto))|"
            r"(?:cpi|inflation|pce|payrolls|jobs\s+report|gdp)\b.{0,55}\b(?:surges|jumps|plunges|beats|misses|hotter\s+than|cooler\s+than|recession)|"
            r"opec\+?\b.{0,50}\b(?:cuts?\s+output|boosts?\s+output|slashes\s+production|supply\s+cut))\b",
            re.I,
        ),
    ),
    (
        "MACRO / POLICY",
        4,
        re.compile(
            r"\b(?:chip\s+stocks\s+(?:fall|plunge|tumble|surge|rally)|"
            r"treasury\s+yields?\s+(?:surge|plunge|spike|soar)|"
            r"bond\s+yields?\s+(?:hit|surge|plunge|record[- ]low|record[- ]high)|"
            r"government\s+shutdown|debt\s+ceiling|trade\s+war|retaliatory\s+tariffs)\b",
            re.I,
        ),
    ),
    # 1. Clinical Trials & FDA
    (
        "CLINICAL / FDA",
        5,
        re.compile(
            r"\b(?:phase\s*(?:3|iii|2b|iib)\b.{0,90}\b(?:positive|succeed|success|met\s+(?:its\s+)?primary\s+endpoint|"
            r"statistically\s+significant|superior|efficacy|survival|breakthrough|topline|top-line)|"
            r"(?:positive|statistically\s+significant|met\s+(?:its\s+)?primary\s+endpoint)\b.{0,90}\bphase\s*(?:3|iii|2b|iib)\b)",
            re.I,
        ),
    ),
    (
        "CLINICAL / FDA",
        5,
        re.compile(
            r"\b(?:u\.?s\.?\s+)?fda\s+(?:approves|approved|approval|grants\s+(?:full\s+|accelerated\s+|breakthrough\s+therapy|priority\s+review|fast\s+track)|"
            r"clears|clearance|authorizes|authorization|rejects|halts)\b",
            re.I,
        ),
    ),
    (
        "CLINICAL / FDA",
        4,
        re.compile(
            r"\b(?:pivotal\s+(?:trial|study)\b.{0,70}\b(?:met|positive|success|endpoint|significant)|"
            r"met\s+(?:its\s+|both\s+|all\s+)?primary\s+endpoint|complete\s+response\s+letter|clinical\s+hold|"
            r"ema\s+(?:approves|approval|recommends\s+approval)|pdufa\s+(?:approval|action))\b",
            re.I,
        ),
    ),
    (
        "CLINICAL / FDA",
        3,
        re.compile(
            r"\b(?:phase\s*(?:2|ii)\b.{0,60}\b(?:positive|met\s+primary|statistically\s+significant|topline)|"
            r"breakthrough\s+therapy\s+designation|accelerated\s+approval|new\s+drug\s+application\s+accepted)\b",
            re.I,
        ),
    ),
    # 2. M&A / Acquisitions & Takeovers
    (
        "M&A / TAKEOVER",
        5,
        re.compile(
            r"\b(?:definitive\s+(?:merger\s+)?agreement\s+to\s+(?:acquire|be\s+acquired|merge)|"
            r"agrees\s+to\s+(?:acquire|be\s+acquired|buy)|"
            r"to\s+(?:acquire|be\s+acquired\s+by|buy)\b.{0,80}\b(?:\$\d|billion|million|per\s+share|all-cash)|"
            r"tender\s+offer\s+to\s+acquire|unsolicited\s+(?:proposal|offer|bid)\s+to\s+acquire|"
            r"going[- ]private\s+transaction|take[- ]private|in\s+talks\s+to\s+(?:acquire|buy|merge))\b",
            re.I,
        ),
    ),
    (
        "M&A / TAKEOVER",
        3,
        re.compile(
            r"\b(?:exploring\s+strategic\s+alternatives|receives\s+acquisition\s+proposal|"
            r"takeover\s+(?:bid|offer)|buyout\s+offer|strategic\s+merger)\b",
            re.I,
        ),
    ),
    # 3. Earnings Beats & Guidance Raises / Cuts
    (
        "EARNINGS / GUIDANCE",
        5,
        re.compile(
            r"\b(?:raises|increases|lifts|hikes|slashes|cuts|withdraws)\s+(?:full[- ]year|annual|fy\s*\d{2,4}|20\d{2}|revenue|earnings|eps|ebitda|profit)\s+(?:guidance|outlook|forecast)|"
            r"(?:beats|tops|crushes|surpasses|misses)\s+(?:q[1-4]\s+)?(?:revenue|earnings|eps|estimates|expectations)\b.{0,50}\b(?:raises|cuts|surges|plunges|jumps|tumbles|guidance)\b",
            re.I,
        ),
    ),
    (
        "EARNINGS / GUIDANCE",
        4,
        re.compile(
            r"\b(?:preliminary\b.{0,50}\b(?:exceed|above|beats|record\s+revenue)|"
            r"(?:beats|tops|crushes|surpasses)\s+(?:q[1-4]\s+)?(?:revenue|earnings|eps|estimates|expectations)|"
            r"stock\s+(?:surges|plunges|tumbles|soars|sinks)\s+\d+%)\b",
            re.I,
        ),
    ),
    # 4. Major Commercial & Government Contracts / Partnerships
    (
        "MAJOR CONTRACT",
        4,
        re.compile(
            r"\b(?:awarded|wins|secures|signs|inks)\b.{0,70}\b(?:\$\d+(?:\.\d+)?\s*(?:billion|million|b|m)\b.{0,40}\b(?:contract|agreement|award|order|deal|pact)|"
            r"(?:multi[- ]year|billion[- ]dollar)\s+(?:contract|supply\s+agreement|partnership|deal|pact)|"
            r"(?:u\.?s\.?\s+army|u\.?s\.?\s+navy|u\.?s\.?\s+air\s+force|department\s+of\s+defense|pentagon|dod|nasa|barda|darpa)\s+contract)\b",
            re.I,
        ),
    ),
    (
        "MAJOR CONTRACT",
        3,
        re.compile(
            r"\b(?:strategic\s+(?:collaboration|licensing|supply)\s+agreement\b.{0,80}\b(?:\$\d|up\s+to\s+\$|billion|million)|"
            r"exclusive\s+(?:global\s+)?licensing\s+agreement)\b",
            re.I,
        ),
    ),
    # 5. Technological Breakthroughs / Major Product Shocks
    (
        "TECH BREAKTHROUGH",
        3,
        re.compile(
            r"\b(?:breakthrough\s+(?:in|technology|milestone|achievement|quantum|fusion|battery|ai|chip|semiconductor)|"
            r"first[- ]ever\s+(?:commercial|clinical|demonstration|successful)|"
            r"world[- ]record\s+(?:efficiency|performance|density|speed))\b",
            re.I,
        ),
    ),
    # 6. Regulatory & Legal Decisions
    (
        "REGULATORY / LEGAL",
        5,
        re.compile(
            r"\b(?:antitrust\s+(?:clearance|approval|lawsuit|ruling|breakup)|ftc\s+(?:clears|approves|sues|blocks|closes\s+investigation)|"
            r"doj\s+(?:clears|approves|sues|blocks|closes\s+investigation)|"
            r"patent\s+(?:victory|ruling|verdict|injunction)|"
            r"sec\s+(?:closes|ends|terminates|charges|sues)\b|"
            r"export\s+(?:license|approval|restrictions\s+lifted)|"
            r"wins\s+\$\d+(?:\.\d+)?\s*(?:million|billion)\s+(?:verdict|award|settlement))\b",
            re.I,
        ),
    ),
    # 7. Strategic Investments, Activism, Buybacks & Crisis Events
    (
        "STRATEGIC / CAPITAL",
        4,
        re.compile(
            r"\b(?:strategic\s+investment\s+(?:of|from)\b.{0,60}\b(?:\$\d|billion|million|nvidia|microsoft|google|alphabet|amazon|apple|meta|berkshire|softbank)|"
            r"takes\s+(?:a\s+)?(?:\d+(?:\.\d+)?%\s+)?stake\s+in|"
            r"activist\s+investor|"
            r"(?:authorizes|announces)\s+(?:new\s+)?\$\d+(?:\.\d+)?\s*billion\s+(?:share\s+repurchase|buyback)|"
            r"chapter\s+11\s+bankruptcy|files\s+for\s+bankruptcy)\b",
            re.I,
        ),
    ),
]


@dataclass
class ScoredAlert:
    item: NewsItem
    impact: str  # HIGH, MEDIUM, LOW, IGNORE
    category: str
    headline_summary: str
    why_it_matters: str
    key_risk: str = ""
    tickers: list[str] = field(default_factory=list)
    quote: Quote | None = None
    rule_score: int = 0
    ai_scored: bool = False


def is_noise(item: NewsItem) -> bool:
    text = f"{item.title} {item.summary[:400]}"
    return any(p.search(text) for p in NOISE_PATTERNS)


def rule_evaluate(
    item: NewsItem,
    watchlist: set[str],
    quote: Quote | None = None,
) -> ScoredAlert | None:
    """Fast Stage-1 deterministic scoring. Returns a candidate ScoredAlert or None."""
    if is_noise(item):
        return None

    in_watchlist = any(t in watchlist for t in item.tickers)

    # Special handling for SEC 8-K
    if item.source == "SEC 8-K":
        rare_items = {"1.03", "2.01", "4.02", "5.01"}
        has_rare = any(code in rare_items for code in item.raw_items)
        big_move = quote is not None and abs(quote.change_pct) >= 5.0
        if not (has_rare or big_move or in_watchlist):
            return None

        score = 5 if (has_rare or (quote is not None and abs(quote.change_pct) >= 10.0)) else 4
        impact = "HIGH" if score >= 5 else "MEDIUM"
        cat = "SEC 8-K FILING"
        if "2.01" in item.raw_items:
            cat = "M&A / TAKEOVER"
        elif "2.02" in item.raw_items:
            cat = "EARNINGS / GUIDANCE"
        elif "1.03" in item.raw_items or "4.02" in item.raw_items:
            cat = "REGULATORY / LEGAL"

        items_part = item.title.split("files 8-K:", 1)[-1].strip() if "files 8-K:" in item.title else item.title
        return ScoredAlert(
            item=item,
            impact=impact,
            category=cat,
            headline_summary=f"Form 8-K: {items_part}",
            why_it_matters="",
            key_risk="",
            tickers=list(item.tickers),
            quote=quote,
            rule_score=score,
            ai_scored=False,
        )

    title_text = item.title
    body_text = f"{item.title}. {item.summary[:700]}"

    best_score = 0
    best_category = ""
    matched_categories: set[str] = set()

    for category, weight, pattern in CATALYST_RULES:
        if pattern.search(title_text):
            score = weight
        elif pattern.search(body_text):
            score = max(weight - 1, 2)
        else:
            continue

        matched_categories.add(category)
        if score > best_score:
            best_score = score
            best_category = category

    is_macro_hit = best_category == "MACRO / POLICY" and item.source in JOURNALISM_SOURCES
    # Require a verified US public ticker unless it's FDA or a breaking Macro/Policy story from CNBC/MW/SA
    if not item.tickers and not item.source.startswith("FDA") and not is_macro_hit:
        return None

    if best_score == 0:
        if in_watchlist and quote is not None and abs(quote.change_pct) >= 4.0:
            best_score = 4
            best_category = "WATCHLIST MOVER"
        else:
            return None

    if len(matched_categories) >= 2:
        best_score += 1
    if in_watchlist:
        best_score += 1
    if quote is not None:
        if abs(quote.change_pct) >= 12.0:
            best_score += 2
        elif abs(quote.change_pct) >= 5.0:
            best_score += 1

    if best_score >= 5:
        impact = "HIGH"
    elif best_score >= 3:
        impact = "MEDIUM"
    else:
        return None

    snippet = item.summary.strip()
    # Avoid repeating the exact same text as the title
    if snippet.lower().startswith(item.title.lower()[:40]):
        snippet = ""
    if len(snippet) > 200:
        snippet = snippet[:197].rsplit(" ", 1)[0] + "..."

    return ScoredAlert(
        item=item,
        impact=impact,
        category=best_category or "CATALYST",
        headline_summary=item.title,
        why_it_matters=snippet,
        key_risk="",
        tickers=list(item.tickers),
        quote=quote,
        rule_score=best_score,
        ai_scored=False,
    )


# ---------------------------------------------------------------------------
# Stage 2: Optional Gemini Free-Tier AI Classifier
# ---------------------------------------------------------------------------
GEMINI_PROMPT = """You are a disciplined equity & macro catalyst analyst filtering breaking news for an investor.
Your job is to reject routine PR fluff and opinion pieces, and ONLY mark genuinely market-moving news as HIGH impact.

HIGH impact examples:
- Central bank rate hikes/cuts, major AI/chip export controls, sweeping tariffs, CPI/jobs shocks
- Positive Phase 3 / pivotal clinical trial results or FDA drug approval
- Definitive M&A acquisition / takeover offer / buyout at a meaningful premium
- Major earnings beat + full-year guidance raise (or shock guidance cut)
- Transformative commercial/government contract or strategic investment
- Major regulatory/antitrust/patent win or crisis (bankruptcy, accounting restatement)

LOW or IGNORE examples:
- Opinion columns, "stocks to buy", minor product updates, awards, executive interviews, conferences
- Routine earnings in line with expectations, routine debt offerings, dividends, stock splits
- Class-action lawsuits, market research reports, promotional fluff

Analyze this news item and respond ONLY with valid JSON matching this exact schema:
{
  "impact": "HIGH" | "MEDIUM" | "LOW" | "IGNORE",
  "category": "MACRO / POLICY" | "CLINICAL / FDA" | "M&A / TAKEOVER" | "EARNINGS / GUIDANCE" | "MAJOR CONTRACT" | "TECH BREAKTHROUGH" | "REGULATORY / LEGAL" | "STRATEGIC / CAPITAL",
  "headline_summary": "Crisp 6-14 word headline of the core catalyst",
  "why_it_matters": "1-2 short sentences on novelty and market/business impact.",
  "key_risk": "1 short sentence on the main risk or caveat."
}
"""


def refine_with_gemini(
    candidate: ScoredAlert,
    api_key: str,
    model: str = "gemini-2.5-flash",
) -> ScoredAlert:
    """Optionally score & summarize a Stage-1 candidate using Gemini free tier."""
    if not api_key:
        return candidate

    quote_line = "No live quote available."
    if candidate.quote:
        q = candidate.quote
        quote_line = (
            f"Ticker: {q.ticker}, Price: ${q.price:.2f} ({q.change_pct:+.1f}% vs "
            f"${q.prev_close:.2f} prev close, {q.session})"
        )

    user_content = (
        f"Source: {candidate.item.source}\n"
        f"Tickers: {', '.join(candidate.tickers) or 'Market-wide'}\n"
        f"Company: {candidate.item.company_name or 'Market-wide'}\n"
        f"Market: {quote_line}\n"
        f"Title: {candidate.item.title}\n"
        f"Summary: {candidate.item.summary[:900]}\n"
    )

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{urllib.parse.quote(model)}:generateContent?key={urllib.parse.quote(api_key)}"
    )
    payload = {
        "contents": [
            {
                "role": "user",
                "parts": [{"text": GEMINI_PROMPT + "\n\n---\n" + user_content}],
            }
        ],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
            "maxOutputTokens": 350,
        },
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
        text = (
            body.get("candidates", [{}])[0]
            .get("content", {})
            .get("parts", [{}])[0]
            .get("text", "")
            .strip()
        )
        if text.startswith("```"):
            text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S).strip()
        parsed = json.loads(text)
    except (urllib.error.URLError, json.JSONDecodeError, KeyError, IndexError, TimeoutError) as exc:
        print(f"[gemini] Falling back to rule score ({exc})")
        return candidate

    impact = str(parsed.get("impact", candidate.impact)).strip().upper()
    if impact not in {"HIGH", "MEDIUM", "LOW", "IGNORE"}:
        impact = candidate.impact

    return ScoredAlert(
        item=candidate.item,
        impact=impact,
        category=str(parsed.get("category") or candidate.category).strip().upper(),
        headline_summary=str(parsed.get("headline_summary") or candidate.headline_summary).strip(),
        why_it_matters=str(parsed.get("why_it_matters") or candidate.why_it_matters).strip(),
        key_risk=str(parsed.get("key_risk") or candidate.key_risk).strip(),
        tickers=candidate.tickers,
        quote=candidate.quote,
        rule_score=candidate.rule_score,
        ai_scored=True,
    )
