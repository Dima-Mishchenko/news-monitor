# Stock Catalyst News Radar (Free + GitHub Actions + Telegram)

A zero-cost, cloud-hosted stock catalyst alert bot that polls official corporate press wires, SEC Form 8-K filings, and FDA announcements every **5 minutes** via **GitHub Actions**, enriches matches with live **pre-market / regular / after-hours** quotes from Yahoo Finance, optionally scores them with **Gemini Free Tier**, and pushes concise alerts straight to **Telegram**.

Zero paid APIs. Zero `pip` dependencies (pure Python 3 standard library).

---

## What It Monitors (100% Free)

- **Breaking Financial News** (CNBC Top News, CNBC Markets, CNBC Tech, MarketWatch Top Stories, Seeking Alpha Breaking Currents) — catches Fed/ECB/BOJ rate decisions, AI/chip export controls, tariffs, CPI/jobs shocks, and mega-cap headlines
- **Official Corporate Press Wires & Filings**: Business Wire RSS, PR Newswire RSS (Main, Health/Biotech, Finance, Tech), SEC EDGAR Form 8-K Live Feed, FDA Press Releases & Drugs RSS
- **Yahoo Finance Live Quotes & Multi-Timeframe Scanner** (includes extended-hours pre-market & after-hours price, % move vs. previous close, 30-min flash velocity, and volume):
  - **Top 20 US mega-caps**: Daily `±7%` **or** 30-min flash `±4%` (`TOP20_MOVE_PCT`, `TOP20_30M_PCT`)
  - **Top 21–100 US large-caps**: Daily `±10%` **or** 30-min flash `±6%` (`TOP100_MOVE_PCT`, `TOP100_30M_PCT`)
  - **Broad Market & Macro Shocks**: `SPY` (`±2%` / 30m `±1.2%`), `QQQ` (`±2.5%` / 30m `±1.5%`), `IWM` (`±3%`), `^VIX` (`+20%` spike), `SMH` (`±4%`), `TLT` (`±2.5%`), `GLD` (`±3%`), `USO` (`±5%`), `BTC-USD` (`±6%`)
  - **Market-wide big-cap breakouts** (`≥ $2B` market cap, `≥ 200K` volume): Daily `±20%` (`BIG_MOVER_PCT`) to catch Moderna-style surges even outside the Top 100
  - **Investment Opportunity Digest** (`.github/workflows/investment-digest.yml`, weekdays at 20:00 Bangkok / 13:00 UTC): scans **1-Week, 1-Month, 3-Month, and 52-Week-High drawdowns** across Top 100 + Macro ETFs to surface blue-chip dips, deep value discounts, and multi-week momentum leaders
  - Automatically pulls the latest breaking headlines from **Google News RSS + Yahoo Finance News** to explain *why* the stock or market is moving!
- **Optional Free Add-ons**:
  - **Gemini API Free Tier** (`GEMINI_API_KEY`) — AI filter that drops corporate fluff and summarizes *why it matters* + *key risk*
  - **Finnhub Free Tier** (`FINNHUB_API_KEY`) — adds extra breaking market & M&A headlines

### High-Impact Catalysts Tracked
1. **Clinical Trials & FDA**: Positive Phase 3 / pivotal / Phase 2b readouts, primary endpoint met, FDA/EMA approvals, Breakthrough Therapy / Priority Review
2. **M&A & Takeovers**: Definitive acquisition agreements, tender offers, buyouts, take-private deals
3. **Earnings & Guidance**: Full-year guidance raises/cuts, unexpected earnings beats, record preliminary results
4. **Major Commercial Contracts**: Large multi-year, defense/government (DoD, NASA, BARDA), or licensing deals
5. **Tech Breakthroughs**: Major verified technical milestones
6. **Regulatory & Legal**: Antitrust clearances, patent wins, SEC investigations closed
7. **Strategic Investments & Capital**: Mega-cap/activist stakes, billion-dollar buybacks, bankruptcy filings

Hard noise filters automatically drop class-action law firm spam, routine dividends, conference fireside chats, earnings date notices, and market research spam.

---

## 3-Minute Setup

### Step 1: Create Your Telegram Bot (Free)
1. Open Telegram and message **[@BotFather](https://t.me/BotFather)**.
2. Send `/newbot`, give it a name (e.g. `Catalyst Radar`) and a username ending in `bot`.
3. Copy the **Bot Token** (`123456789:ABC...`).
4. Open your new bot in Telegram and tap **Start** (or send `hi`).
5. Find your **Chat ID** by running locally:
   ```bash
   TELEGRAM_BOT_TOKEN="YOUR_TOKEN" python3 -m src.main --setup-telegram
   ```
   *(Or open `https://api.telegram.org/botYOUR_TOKEN/getUpdates` in a browser and look for `"chat":{"id":...}`.)*

### Step 2: (Optional, Recommended) Get a Free Gemini API Key
1. Go to [Google AI Studio](https://aistudio.google.com/apikey) and click **Create API Key** (free tier).
2. This enables AI noise-filtering and concise Moderna-style summaries. Without it, the bot automatically runs on its deterministic rule engine.

### Step 3: Deploy to GitHub Actions (Runs 24/7 for \$0)
1. Create a new GitHub repository and push this folder:
   - **Recommended: Public repo** → GitHub Actions is **unlimited and \$0** for 5-minute polling 24/7. *(Your API keys and Telegram token stay encrypted in GitHub Secrets and are never exposed.)*
   - **If you prefer a Private repo** → GitHub gives 2,000 free minutes/month. Edit `.github/workflows/catalyst-radar.yml` and switch the cron to `"*/15 11-23 * * 1-5"` (~1,100 min/month, covering US pre-market through after-hours Mon–Fri).
2. In your GitHub repo, go to **Settings → Secrets and variables → Actions → Secrets** and add:
   - `TELEGRAM_BOT_TOKEN` *(required)*
   - `TELEGRAM_CHAT_ID` *(required)*
   - `GEMINI_API_KEYS` *(optional, recommended — comma-separated list or JSON array of Gemini keys; rotates automatically on quota/errors)*
   - `FINNHUB_API_KEY` *(optional)*
3. *(Optional)* Under **Settings → Secrets and variables → Actions → Variables**, you can customize:
   - `MIN_IMPACT`: `HIGH` *(default)* or `MEDIUM`
   - `TIMEZONE`: `Asia/Bangkok` *(default)*
   - `WATCHLIST`: comma-separated tickers for extra sensitivity, e.g. `MRNA,NVDA,TSLA`
4. Go to the **Actions** tab → **Stock Catalyst Radar** → **Run workflow** → check **`Send a sample Moderna-style test alert to Telegram`** → click **Run workflow**. You should receive a formatted test alert in Telegram within ~15 seconds!

---

### Step 4 (Recommended): Bypass GitHub's 4–9 Hour Cron Delay (Free, 2 Min)
GitHub Actions throttles built-in `on: schedule` crons heavily during busy hours (often delaying `*/5` runs by 4–9 hours), **but** executes `workflow_dispatch` API triggers in **~5 seconds**.

To get **true every-5-minute polling for \$0**:
1. Create a fine-grained GitHub Personal Access Token at [github.com/settings/personal-access-tokens/new](https://github.com/settings/personal-access-tokens/new) scoped **only** to this repo with **Actions: Read and write**.
2. Create a free account at [cron-job.org](https://cron-job.org) → **Create Cronjob**:
   - **URL**: `https://api.github.com/repos/YOUR_USER/YOUR_REPO/actions/workflows/catalyst-radar.yml/dispatches`
   - **Schedule**: Every 5 minutes
   - **Request Method**: `POST`
   - **Headers**:
     - `Authorization: Bearer YOUR_GITHUB_PAT`
     - `Accept: application/vnd.github+json`
     - `User-Agent: cron-job-trigger`
   - **Request Body**: `{"ref":"main"}`

---

## Local Testing Commands

```bash
# Test the catalyst filter & preview Telegram formatting (no keys needed)
python3 -m src.main --replay-sample

# Poll live feeds right now and print any matches (no Telegram push)
python3 -m src.main --dry-run

# Auto-detect your Telegram Chat ID
TELEGRAM_BOT_TOKEN="..." python3 -m src.main --setup-telegram

# Send a live test alert to your Telegram
TELEGRAM_BOT_TOKEN="..." TELEGRAM_CHAT_ID="..." python3 -m src.main --test-telegram
```
