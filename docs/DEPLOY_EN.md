# Deployment Guide

This document explains how to deploy the AI Stock Analysis System to a server.

## Deployment Options Comparison

| Option | Pros | Cons | Recommended For |
|------|------|------|----------|
| **Docker Compose** ⭐ | One-click deploy, isolated environment, easy migration, easy upgrade | Requires Docker installation | **Recommended**: Most scenarios |
| **Direct Deployment** | Simple, no extra dependencies | Environment dependencies, migration difficulties | Temporary testing |
| **Systemd Service** | System-level management, auto-start on boot | Complex configuration | Long-term stable operation |
| **Supervisor** | Process management, auto-restart | Requires additional installation | Multi-process management |

**Conclusion: Docker Compose is recommended for the fastest and most convenient migration!**

---

## Option 1: Docker Compose Deployment (Recommended)

### 1. Install Docker

```bash
# Ubuntu/Debian
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker $USER

# CentOS
sudo yum install -y docker docker-compose
sudo systemctl start docker
sudo systemctl enable docker
```

### 2. Prepare Configuration Files

```bash
# Clone code (or upload code to server)
git clone <your-repo-url> /opt/stock-analyzer
cd /opt/stock-analyzer

# Copy and edit configuration file
cp .env.example .env
vim .env  # Fill in real API Keys and configuration
```

### 3. One-Click Start

```bash
# Build and start
docker-compose -f ./docker/docker-compose.yml up -d

# View logs
docker-compose -f ./docker/docker-compose.yml logs -f

# View running status
docker-compose -f ./docker/docker-compose.yml ps
```

### 4. Common Management Commands

```bash
# Stop services
docker-compose -f ./docker/docker-compose.yml down

# Restart services
docker-compose -f ./docker/docker-compose.yml restart

# Redeploy after code update
git pull
docker-compose -f ./docker/docker-compose.yml build --no-cache
docker-compose -f ./docker/docker-compose.yml up -d

# Enter container for debugging
docker-compose -f ./docker/docker-compose.yml exec -u dsa stock-analyzer bash

# Manually run analysis once
docker-compose -f ./docker/docker-compose.yml exec -u dsa stock-analyzer python main.py --no-notify
```

### 5. Data Persistence

Data is automatically saved to host directories:
- `./data/` - Database files
- `./logs/` - Log files
- `./reports/` - Analysis reports

### 6. Permissions

The Docker image startup entrypoint automatically creates and fixes ownership for the mounted `./data`, `./logs`, and `./reports` directories, then drops privileges to the non-root `dsa` user (UID 1000). Normal deployments do not require manual host-side `chown` / `chmod`.

If you explicitly set `--user` / Compose `user:`, or use read-only mounts, rootless Docker, NFS, or another environment that prevents the container from fixing ownership, make sure the actual runtime user can write to these directories.

---

## Option 2: Direct Deployment

### 1. Install Python Environment

```bash
# Install Python 3.10+
sudo apt update
sudo apt install -y python3.10 python3.10-venv python3-pip

# Create virtual environment
python3.10 -m venv /opt/stock-analyzer/venv
source /opt/stock-analyzer/venv/bin/activate
```

### 2. Install Dependencies

```bash
cd /opt/stock-analyzer
pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

### 3. Configure Environment Variables

```bash
cp .env.example .env
vim .env  # Fill in configuration
```

### 4. Run

```bash
# Single run
python main.py

# Scheduled task mode (foreground)
python main.py --schedule

# Background run (using nohup)
nohup python main.py --schedule > /dev/null 2>&1 &
```

---

## Option 3: Systemd Service

Create systemd service file for auto-start on boot and auto-restart:

### 1. Create Service File

```bash
sudo vim /etc/systemd/system/stock-analyzer.service
```

Contents:
```ini
[Unit]
Description=AI Stock Analysis System
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=/opt/stock-analyzer
Environment="PATH=/opt/stock-analyzer/venv/bin"
ExecStart=/opt/stock-analyzer/venv/bin/python main.py --schedule
Restart=always
RestartSec=30

[Install]
WantedBy=multi-user.target
```

### 2. Start Service

```bash
# Reload configuration
sudo systemctl daemon-reload

# Start service
sudo systemctl start stock-analyzer

# Enable auto-start on boot
sudo systemctl enable stock-analyzer

# View status
sudo systemctl status stock-analyzer

# View logs
journalctl -u stock-analyzer -f
```

---

## Configuration Guide

### Required Configuration

| Config Item | Description | How to Get |
|--------|------|----------|
| `ANSPIRE_API_KEYS` / `AIHUBMIX_KEY` / `GEMINI_API_KEY` / `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` | Configure at least one AI model key; Anspire or AIHubMix is recommended first | Provider console |
| `STOCK_LIST` | Watchlist | Comma-separated stock codes |
| Notification channel | Configure at least one, such as WeChat Work, Feishu, Telegram, or email | Notification provider |

### Optional Configuration

| Config Item | Default | Description |
|--------|--------|------|
| `SCHEDULE_ENABLED` | `false` | Enable scheduled tasks |
| `SCHEDULE_TIME` | `18:00` | Daily execution time |
| `MARKET_REVIEW_ENABLED` | `true` | Enable market review |
| `ANSPIRE_API_KEYS` | - | Anspire LLM and news search (recommended) |
| `AIHUBMIX_KEY` | - | AIHubMix one-key multi-model access (recommended) |
| `SERPAPI_API_KEYS` | - | SerpAPI realtime financial news search (recommended) |
| `TAVILY_API_KEYS` | - | Tavily news search (optional) |
| `MINIMAX_API_KEYS` | - | MiniMax search (optional) |

---

## Proxy Configuration

If server is in mainland China, accessing Gemini API requires proxy:

### Docker Method

Edit `docker-compose.yml`:
```yaml
environment:
  - http_proxy=http://your-proxy:port
  - https_proxy=http://your-proxy:port
```

### Direct Deployment Method

Edit top of `main.py`:
```python
os.environ["http_proxy"] = "http://your-proxy:port"
os.environ["https_proxy"] = "http://your-proxy:port"
```

---

## Monitoring & Maintenance

### View Logs

```bash
# Docker method
docker-compose -f ./docker/docker-compose.yml logs -f --tail=100

# Direct deployment
tail -f /opt/stock-analyzer/logs/stock_analysis_*.log
```

### Health Check

```bash
# Check process
ps aux | grep main.py

# Check recent reports
ls -la /opt/stock-analyzer/reports/
```

### Routine Maintenance

```bash
# Clean old logs (keep 7 days)
find /opt/stock-analyzer/logs -mtime +7 -delete

# Clean old reports (keep 30 days)
find /opt/stock-analyzer/reports -mtime +30 -delete
```

---

## FAQ

### 1. Docker build failed

```bash
# Clear cache and rebuild
docker-compose -f ./docker/docker-compose.yml build --no-cache
```

### 2. API access timeout

Check proxy configuration, ensure server can access Gemini API.

### 3. Database locked

```bash
# Stop service then delete lock file
rm /opt/stock-analyzer/data/*.lock
```

### 4. Insufficient memory

Adjust memory limits in `docker-compose.yml`:
```yaml
deploy:
  resources:
    limits:
      memory: 1G
```

---

## Quick Migration

Migrate from one server to another:

```bash
# Source server: Package
cd /opt/stock-analyzer
tar -czvf stock-analyzer-backup.tar.gz .env data/ logs/ reports/

# Target server: Deploy
mkdir -p /opt/stock-analyzer
cd /opt/stock-analyzer
git clone <your-repo-url> .
tar -xzvf stock-analyzer-backup.tar.gz
docker-compose -f ./docker/docker-compose.yml up -d
```

---

## Option 4: GitHub Actions Deployment (Serverless)

**The simplest option!** No server needed, leverages GitHub's free compute resources.

### Advantages
- ✅ **Completely free** (2000 minutes/month)
- ✅ **No server needed**
- ✅ **Auto-scheduled execution**
- ✅ **Zero maintenance cost**

### Limitations
- ⚠️ Stateless (fresh environment each run)
- ⚠️ Scheduled timing may have few minutes delay
- ⚠️ Cannot provide HTTP API

### Deployment Steps

#### 1. Create GitHub Repository

```bash
# Initialize git (if not already)
cd /path/to/daily_stock_analysis
git init
git add .
git commit -m "Initial commit"

# Create GitHub repo and push
# After creating new repo on GitHub web:
git remote add origin https://github.com/your-username/daily_stock_analysis.git
git branch -M main
git push -u origin main
```

#### 2. Configure Secrets (Important!)

Go to repo page → **Settings** → **Secrets and variables** → **Actions** → **New repository secret**

Add these Secrets:

| Secret Name | Description | Required |
|------------|------|------|
| `ANSPIRE_API_KEYS` | Anspire Open API Key (one key for LLM and search) | Recommended |
| `AIHUBMIX_KEY` | AIHubMix API Key (one key for multiple model families) | Recommended |
| `ANTHROPIC_API_KEY` | Anthropic API Key | Optional |
| `GEMINI_API_KEY` | Gemini AI API Key | Optional |
| `OPENAI_API_KEY` | OpenAI-compatible API Key | Optional |
| `WECHAT_WEBHOOK_URL` | WeChat Work Bot Webhook | Optional* |
| `FEISHU_WEBHOOK_URL` | Feishu Bot Webhook | Optional* |
| `TELEGRAM_BOT_TOKEN` | Telegram Bot Token | Optional* |
| `TELEGRAM_CHAT_ID` | Telegram Chat ID | Optional* |
| `TELEGRAM_MESSAGE_THREAD_ID` | Telegram Topic ID | Optional* |
| `EMAIL_SENDER` | Sender email | Optional* |
| `EMAIL_PASSWORD` | Email authorization code | Optional* |
| `SERVERCHAN3_SENDKEY` | ServerChan v3 Sendkey | Optional* |
| `CUSTOM_WEBHOOK_URLS` | Custom Webhook (comma-separated for multiple) | Optional* |
| `STOCK_LIST` | Watchlist, e.g., `600519,300750` | ✅ |
| `SERPAPI_API_KEYS` | SerpAPI Key | Recommended |
| `TAVILY_API_KEYS` | Tavily Search API Key | Optional |
| `BOCHA_API_KEYS` | Bocha Search API Key | Optional |
| `BRAVE_API_KEYS` | Brave Search API Key | Optional |
| `MINIMAX_API_KEYS` | MiniMax Coding Plan Web Search | Optional |
| `TUSHARE_TOKEN` | Tushare Token | Optional |
| `GEMINI_MODEL` | Model name (default gemini-2.0-flash) | Optional |

> *Note: Configure at least one notification channel, multiple channels supported for simultaneous push

#### 3. Verify Workflow File

Ensure `.github/workflows/00-daily-analysis.yml` file exists and is committed:

```bash
git add .github/workflows/00-daily-analysis.yml
git commit -m "Add GitHub Actions workflow"
git push
```

#### 4. Manual Test Run

1. Go to repo page → **Actions** tab
2. Select **"Daily Stock Analysis"** workflow
3. Click **"Run workflow"** button
4. Select run mode:
   - `full` - Full analysis (stocks + market)
   - `market-only` - Market review only
   - `stocks-only` - Stock analysis only
5. Click green **"Run workflow"** button

#### 5. View Execution Logs

- Actions page shows run history
- Click specific run record to view detailed logs
- Standard manual runs upload reports and logs. Use the encrypted watchlist modes below for private data on a public repository.

### Watchlist and discovery reports

Restrict the `stock-daily` GitHub environment to the `main` branch. Set `WATCHLIST_APP_ID`, `WATCHLIST_APP_SECRET`, `WATCHLIST_CHAT_ID` and `WATCHLIST_ARCHIVE_KEY` as environment secrets. Keep a secure backup of the Base64-encoded 32-byte archive key before rotation. Configure the repository watchlist (`STOCK_LIST`), model and data sources. The app must list chats, read group messages and send cards. Both the chat ID and the group name digest must match.

- `watchlist-clock.yml` uses the actual Shanghai start time. It requests drafts at 18:54 on weekdays, starts delivery at 21:04 and checks for gaps at 22:34, 05:19 and 08:04. A weekday audit runs at 14:49. Scheduled runs can be delayed. Run this workflow manually in Actions to check the current window without a resident service on a personal computer.
- From 18:45 until 21:04, `watchlist-stage` only stages or restores today's encrypted draft and checks the group. From 21:04 until 09:15 the next day, `watchlist-auto` checks receipts and reuses the draft before publishing. Both skip exchange holidays. From 09:15 until 18:45, `watchlist-check` compares the most recent encrypted receipt with group history. An unsafe missing draft is reported as `expired`. Even manual publishing cannot regenerate a missing issue after the next opening auction. Tracking dates beyond calendar coverage are deferred. An unknown issue date stops publication.
- The clock only uses the repository job token to dispatch `00-daily-analysis.yml` on `main`. It verifies the specific run and distinguishes `draft-ready`, `already-delivered`, `receipt-saved` and `check-only`. The last status does not confirm a new delivery. Only reads are retried.
- An external scheduler can use Python 3.11 and a GitHub CLI with Actions read/write access to run `python scripts/watchlist_clock.py OWNER/REPO` for read-only verification or add `--deliver` to follow the same time windows. To stop automatic scheduling, disable `watchlist-clock.yml` in Actions and any external triggers.
- `watchlist-discovery` makes an isolated encrypted preview. `watchlist-prepare` stages or restores production reports and verifies chat access without sending. `watchlist-publish` delivers the report. The last two require the last completed session as `trading_date` (YYYY-MM-DD). Later deliveries show the actual time and may include later news.
- The encrypted `watchlist-private-v2` report and history and `watchlist-receipt-v2` receipts are retained for 30 days. With the same archive key, use `scripts.watchlist_issue.unpack(name, zip_bytes)` to read them offline. Recovery restores the same issue and checks the bot's group history before sending. Transient network errors get up to three attempts.

Optional manual backfill edits use `reviewed_cards`. Encrypt JSON containing `day`, `source` (SHA-256 hex of the original card file) and `cards` (same date and card count) with the archive SecretBox, then Base64 encode it. The encrypted receipt holds the delivery copy separately from the draft. Never submit plaintext in workflow inputs.

#### Screening, evidence and follow-up

- No extra configuration is required. Use up to five entries from each of ten non-degraded AlphaSift A-share rule rankings for the session. Single-list hits must be in the top three. Sort by hit count and summed reciprocal rank. Exclude the watchlist, recent selections from the past five sessions and risk-flagged names. Review up to four names with at most one per known industry. Watchlist hits are shown separately.
- Public requests include stock codes. Tencent supplies daily prices and Eastmoney supplies financials and notices. The model receives dated evidence and prior watch conditions. Defer candidates on missing or mismatched prices, missing financials or earnings growth, failed notice checks, major risk headlines, a year-on-year parent net income decline of at least 50%, a bearish assessment or incomplete thesis, risk or watch conditions. Keep zero to three names. These are research filters without return optimization.
- Before delivery, check for new filings and append up to three titles to the existing card. Mark them as outside the original assessment. If the check fails, show the earlier cutoff. Reviewed cards remain unchanged. This check sends no separate messages.
- Each encrypted history carries a rolling 180 calendar days. T+1 and T+3 use unadjusted prices from the following open to the target close. Missing prices and flat entry or exit bars leave results pending. T+5, T+10 and T+20 use the original ranking's settlement after matching run, security and dates. Excess returns are percentage points versus CSI 300. Paper observations exclude fees and can be affected by corporate actions. The range comparison checks price only. Defer unknown sessions and show late results when available.
- Statistics in the last trading issue of the week require a verified receipt and a fully settled cohort with both initial and selected names at the given horizon. Win rate is the share of positive observations. Hide the scorecard if no cohort qualifies. Older unmatched records remain visible without entering the statistics. Each individual archive still expires after 30 days. Back up before a long pause.

#### Reading follow-up cards

- Keep the original model opinion and sentiment score when available. Scores do not estimate win probability. The cover prioritizes risk, changes, disclosures and settlements for up to four names. Only the most recent active entry per name appears there. Each entry retains its own returns. HTML includes daily prices and Feishu summarizes milestones.
- Refresh public financials and seven days of announcements in batches. Flag major risk headlines first. Mark a name cautious on a parent profit decline of at least 50%, a break below the original five-day low, or a close below the five-day average with at least 3 percentage points of underperformance. Mark incomplete data pending. High priority requires three sessions, positive earnings growth and operating cash flow per share, a close at or above the five-day average and both absolute and excess gains. Other names remain under observation. These are research priorities. Drawdown uses the following open and daily closes.
- A new production draft may recover legacy views from the same repository's encrypted main-branch archives within 30 days. Check up to 10 receipts and 12 drafts for matching dates, candidates and runs. The original model view may differ from manually corrected cards. Never invent missing scores or include unmatched issues on the cover or in performance statistics. No new credentials, model calls or scheduled sends are needed.

#### Advice and prospective evaluation

- Each watchlist stock and new pick receives separate paper views for 5, 20 and 60 trading sessions. The short horizon uses price, moving averages and volume versus the prior five sessions. The swing view adds profit growth and operating cash flow to the 20-day trend. The medium view requires growing revenue and net income, positive operating cash flow and trailing EPS, and an indicative P/E of at most 25. Estimated trailing EPS uses the latest annual basic EPS plus current cumulative EPS less the prior-year equivalent. Share count changes can distort it.
- Major risk notices or a net income decline of at least 50% trigger avoidance. A negative model assessment, recent inquiries or investigations, or a close more than 10% above the 20-day average block paper buys. Missing evidence leaves a view unrated. These research rules do not place orders.
- Score only matching card text with complete delivery receipts confirmed from the signal close until just before 09:15 Shanghai time on the next session. Exclude replays, edited issues, recovered message IDs, late and unconfirmed views. Consecutive unchanged calls on the same security and horizon count once until expiry. Wait and avoid calls remain independent. Do not reconstruct older advice.
- The cover lists new paper buys by stock and horizon. Until the first buy expires, even a reversal back to buy only tracks that trial with its original deadline and verified review price. A lingering overlapping signal after expiry stays under observation until it changes or expires. A fresh signal can start at the close on the original maturity date.
- Show median excess return for first trials and, with multiple stocks, recompute the mean after removing the largest contributor by total excess return. Compare first trials with all distinct buy signals, including overlaps, in the final issue of each trading week. Fall back to Friday at the end of calendar coverage. Compare hit counts and mean excess returns per observation on dates with fully priced buys for that horizon. Price overlapping signals after formal reviews, screened observations and interim marks.
- Measure Tencent forward-adjusted prices and the CSI 300 price index from next open to horizon close. Drawdown uses the opening value and daily closes. Defer incomplete calendars, missing sessions and flat entry or exit bars. Each draft can retrieve up to 32 security and maturity pairs within a rolling 180 calendar days.
- Subtract 0.20 percentage points of assumed round-trip costs. A buy succeeds only if net return is positive and beats the benchmark. Track declines avoided and rallies missed for avoid calls, and missed qualifying gains for wait calls. Report separately by horizon and action. Separate watchlist names, new picks and unclassified legacy entries. Compare equal-weight gross returns of buy and other groups on complete dates with both groups, then weight dates equally. Fewer than ten dates are flagged. Overlapping periods can be correlated.
- Encrypted receipts add confirmation time and flags for edits and message recovery. No deployment settings, schedule, destination or credentials change. Revert this commit to restore the prior format.

#### Financial checks and rule comparisons

- Query Eastmoney consolidated cash flow, income and balance sheets for at most six current symbols per batch. Match issuer, period, notice and update dates. Omit ambiguous periods. Match CNINFO full reports by code, fiscal period, publication date and attachment ID. These optional links permit manual verification of the Eastmoney figures. Missing sources leave the existing workflow available.
- Derive quarterly operating cash flow from consecutive cumulative figures within a fiscal year. Use Q1 directly. Trailing cash flow equals prior annual plus current cumulative less prior comparable, or just the annual for Q4. Compare adjusted profit, receivables and inventory only against positive bases. Disable the cash comparison on conflicting aggregate and per-share signs. Highlight one question on divergent earnings and cash, a positive quarter with negative cumulative cash, or positive receivables or inventory growth exceeding revenue growth by at least 20 percentage points. These flags do not directly override a call.
- Following [Qlib point-in-time data](https://qlib.readthedocs.io/en/stable/advanced/PIT.html) and [Freqtrade lookahead analysis](https://www.freqtrade.io/en/latest/lookahead-analysis/), retain the financial inputs available at issue time in the encrypted history. Test invariance to truncating future quotes and later revisions. Never backfill missing vintages.
- Change one input at the original signal date. Compare 20-day buys added or removed by trailing operating cash flow and count buys blocked solely by the model by horizon and model family. Keep the original rule. Use timely, deduplicated calls on fully settled dates for that horizon. Show mean net excess per observation and the result excluding the stock contributing the largest total excess. Different model samples can cover different dates and do not establish a ranking.
- Show changes since the previous confirmed issue. Mark open 60-day paper buys every five sessions from day 25 to 55 without scoring early. Maturities take priority within the existing 32-pair cap. No additional keys or model calls are needed. Revert the commit to restore the earlier behavior.

#### Screened opportunities and shortlist evaluation

- When a cautious model excludes a candidate, remove only that objection at the original decision time. Keep the same price, notices, statements and other gates. Record the symbol, model family and eligible horizons in the exclusion text only if a slot was available at its rank and the respective paper buy would have qualified. Missing analysis, material risks, inquiries, excessive prices and full lists do not count as model vetoes.
- Keep the comparison separate in encrypted history and require exact exclusion text on a timely receipt. Ignore previews, edited issues, recovered IDs and late receipts. Use the same forward-adjusted prices and costs at 5, 20 and 60 sessions, deduplicated separately by symbol and horizon. Give due published calls priority over screened candidates and interim marks within the same 32-pair budget. Backfill at the original deadline. No missing values are scored and no screened observations affect published recommendations, totals or delivery.
- The weekly comparison measures the whole review process. Use complete, delivered cohorts with identical entry and exit dates and a nonempty strict subset of the original candidates. Compare equal-weight gross returns within each date and weight dates equally. This includes all screening criteria and cannot isolate the model alone.
- No new model channel is required. For an optional OpenAI switch, check the API organization's credits and model access first. Use a dedicated `LLM_OPENAI_API_KEY` environment secret under `stock-daily`, `LLM_OPENAI_PROTOCOL=openai` and `LLM_OPENAI_BASE_URL=https://api.openai.com/v1`. Set `LLM_CHANNELS`, `LLM_OPENAI_MODELS`, `LITELLM_MODEL` and a separately configured fallback. Valid LiteLLM YAML takes precedence. Keep the official key away from any existing compatibility endpoint. Verify access and response format in an isolated preview before switching.

#### Investor meetings, policy and supply chains

- The watchlist digest uses the existing staging and delivery path. Install the updated `requirements.txt` for `pypdf`. No new secrets or data subscriptions are required. Public lookups make no extra paid search or model calls. The existing model receives additional evidence in its prompt.
- East Money indexes the most recent 75 days of disclosures by ticker, actual display time and document ID. PDF and DOCX processing has size and runtime limits and reads up to eight PDF pages. Extracts require a matching security code and meeting record, and use marked answers or issuer presentations. A title-only reference is marked unverified. A truncated notice index is reported.
- The NDRC notice directory and Chinese government policy search feed industry-specific matches. Date-only publications wait until the next day. Excerpts require matching titles and dates. Selected sectors use comparable upstream and downstream companies' records or financial results. These references do not establish supply contracts or grant a mechanical ranking bonus.
- Up to 12 issuer lookups prioritize the watchlist and candidate pool, with spare slots for at most six active historical picks. The digest also follows up to 12 comparators and six policy topics, with seven workers and a 43-second wait budget. Source failures are isolated. Recent developments are deduplicated against confirmed issues in encrypted history. Background remains available in collapsible panels. Drafts and previews do not consume new items.

#### Source-based comparisons

- Rerank the same pool after all price, financial, risk and model checks. Show a separate paper list only on a change. Keep the original order within ties. Label which new watchlist and candidate paper buys the comparison would retain. The comparison changes no official positions and makes no extra model calls.
- Use operational issuer answers excluding plan language, awards, major contracts, commissioning and formal matched policies from the last 45 days. Use disclosed reference-company revenue changes from the last 120 days. Reference interviews cannot replace financial statements. Require positive issuer revenue and profit growth plus issuer evidence or a policy accompanied by positive reference growth. Prioritize issuer evidence with industry context. Mixed reference trends do not qualify as positive. Rank falling sales with falling reference sales and no positive reference last. Missing evidence is neutral. These records do not establish new orders.
- Require exact delivery text from the close until before the next 09:15 Shanghai auction. Exclude edits, recovered messages, late receipts and previews. In the last issue of each trading week, compare changed full lists and changed first names separately over identical, complete 5/10/20-session gross ranking windows. Compare retained first trials to all first trials with a verified comparison over 5/20/60 sessions after the existing 0.20 percentage point cost. Counts differ and per-trial means cannot be treated as portfolio returns. Revert this commit to remove the comparison while preserving readable archives.

#### Market and concentration comparisons

- Compare the CSI 300 close with the 20 and 60 session averages. Pause new paper exposure below both, use full size at or above both, and half otherwise. For fresh short-term trials, track ten sessions, admit in code order, cap each industry at two and skip correlations of at least 0.75 with admitted names. Use the last 60 sessions of unadjusted daily returns, with at least 45 paired consecutive observations after excluding absolute moves above 21%. Leave incomplete checks ungraded. Independently compare market sizing on new 20-session swing trials. Formal recommendations and actual holdings stay unchanged.
- Require timely matched receipts. Use complete priced cohorts for weekly per-idea comparisons, scoring skipped trials at zero and half size at half the net result. Compare with the original mean at the same mean size. Separately check a ten-session exit at the first available non-flat open after the index closes below both averages. Missing observations do not imply a fill.
- Within the existing 43-second research wait, check up to three supported issuer operating updates. Rotate up to two issuers and two brokers each, using current fiscal year parent-profit forecasts from April onward. Require a same-broker pair with the latest report in the preceding 75 days. Reuse published evidence. Omit uncertain comparisons. These are descriptive only and use existing encrypted storage and delivery. Revert the change to disable.

#### Annual checks and ten-session paper trials

- Stop broker sampling before the earliest known same-year guidance, preliminary release or annual filing. Keep the latest comparable guidance for the issuer band. Prioritize newly released annuals within the existing limit. Accept a three-year forecast table with explicit parent profit in CNY millions or hundreds of millions only if prior actuals match within 0.5% or about half a displayed unit. Reject text and table discrepancies over CNY 5.1 million. Without prior actuals use explicit prose only.
- Track two separate 10, 20 and 40 session studies. Freeze the first fresh short paper buy per issuer in a 40-session window. Separately observe covered watchlist and selected names on the first session strictly after annual publication with at least two broker estimates and a positive median. Flag known earlier releases. This second study does not require a buy. Never backfill a missed observation. Use timely verbatim receipts only, excluding previews, edits and recoveries.
- Record operating growth, static close divided by positive annual basic EPS and the last 20 unadjusted sessions relative to the CSI 300. Share changes can distort this static multiple. Keep the rolling valuation in the formal rules unchanged. At session 40, compare three closes with the same next open and adjusted series after a 0.20 percentage point round trip. Leave missing bars or flat endpoints pending. Compare complete cohorts weekly, separating annual events, operating checks with static PE at most 25, and earnings versus broker samples. Keep formal calls first within the existing 32 review jobs. No new notifications, schedules, credentials or trades. Revert this change to disable.

- Rotate up to two uncovered issuers per issue. Parse up to four distinct brokers from dated Eastmoney research PDFs in isolation, using September to December of the fiscal year before known issuer guidance and preliminary results. Require explicit three-year profit units and years, two estimates and a positive median. Reuse published matching samples. Broker estimates are descriptive only.

- Batch issuer net profit guidance and preliminary results from Eastmoney in groups of six. Use a full year disclosed before the signal within 400 days. Compare parent profit with the last same-year band before both the preliminary release and the annual report. Require growing sales and parent earnings, positive parent profit and operating cash flow per share, and no miss below guidance. Without comparable guidance use operations alone. Failed requests, conflicting or incomplete bands remain ungraded. Skip missing annuals. Issuer guidance is distinct from analyst consensus.
- Freeze the first new short paper buy per stock for ten sessions. Match the advice, review condition and comparison text against the timely receipt. Score retained and skipped observations from the next open to the tenth close after a 0.20 percentage point cost versus CSI 300. Report complete batches weekly. Keep the advice, schedule and model workload unchanged. Preserve inputs and outcomes in the encrypted history without retroactive edits. Revert this change to disable.

#### First-hour watch and two paper accounts

- Only scheduled events on main in the designated repository run `watchlist-intraday.yml`. Wake at 09:53 and 10:18 Shanghai time under one concurrency lock. Fetch the completed first hour, then post at most one card to the existing verified group from 10:35 until before 10:45. Skip late starts. Check encrypted receipts and chat history, including after a timeout. Keep intraday receipts encrypted for 14 days with the existing stock-daily key. No manual send, paid model, search key or broker access. Keep evening delivery and recovery unchanged.
- Fetch Tencent, Sina and disclosures concurrently at the first check with at most six workers per quote provider. Wake again at 11:07, 13:07 and 14:07 Shanghai time. Wait 40 seconds after the completed 11:30, 13:30 and 14:30 bars and skip starts from minute 45. Require the same-day first-hour receipt. Cross-check the previous close, open and 10:30 price and reuse frozen levels. Retry missing public data once. Deduplicate each checkpoint and retain the separate encrypted snapshots for seven days.
- Include coverage and the latest three changes in the evening issue, without additional messages, paid searches, model calls or changes to paper execution. Monitor range entries and exits, target or review levels, material risk disclosures and declines of at least 2% trailing CSI 300 by at least two percentage points. Keep the first decision and the 13:00 fill rule fixed. Revert the frequency change to return to one intraday check.
- Count 60 exchange sessions from 2026-12-21. Start each book at CNY 100,000. Take only fresh 20-session trials verified against the previous issue delivered before 09:15. Bootstrap prices from the last verified issue and its historical bars, then freeze them nightly. Keep legacy scoring separate. Cap each holding at CNY 10,000 including costs, rounding down to 100 shares. No borrowing or adding. Charge 0.10% per leg. Use unadjusted cents without interest, distributions, corporate actions, slippage or order queues.
- Buy at the open inside the inclusive range from the five-session low to the lower of the previous close and (2 × target + 3 × stop) / 5.01 rounded down to cents. Require stop below the range and target above it. Freeze the 20-session high and the published 20-session average as target and stop. From the following session require a strict trade through the target, allowing a better opening fill. Exit at the next eligible open after a close below the stop or at the twentieth close counting entry as day one. Defer failed exits. Filter extreme opening or afternoon deviations of 9.5% or more.
- Use the completed 10:30 Sina bar against Tencent prices, CSI 300 and the previous 20 first-hour volumes. B alone can adjust if volume meets its mean. After an opening miss below the range, require a return to the range, a nonnegative move since open, performance at least matching CSI 300, a clear disclosure check and a 13:00 price still inside the range. For an eligible holding below the original range and trailing the index by at least one percentage point, sell at 13:00 unless the morning target filled first. Require an on-time receipt. Use the open of the 14:00 hourly bar only when all four bars reconcile to daily OHLC.
- Both books follow baseline rules without a verified signal. Flag stale marks and carry the last price. Store trades, costs, holdings, equity and drawdowns in encrypted evening history. Mark to market on day 60 without forced liquidation or automatic restart. Continue the morning watch. A single window cannot establish long-run performance. Revert this change to remove the workflow and experiment together.

#### Following published ideas and their original conditions

- Watchlist names and new candidates show their latest five price and volume checks. Freeze the printed maximum of the close and the five- and twenty-session means, and the printed five-session low. A close strictly above the upper level is tagged by whether volume exceeds the mean for the five sessions ending on the issue date. A close strictly below the lower level triggers review. This check is independent of recommendations, volatility bands, paper trades and scoring.
- Require the exact delivered question and confirmation from the issue close until before 09:15 Shanghai time on the next session. Retry missing bars for 30 calendar days using the original session only. Disputed prices remain unresolved. Replay examples use historical bars only. Previous picks retain the five latest priority changes and reasons. The paper observation panel groups scheduled and existing trials by issuer. A change of view keeps the original review period intact.
- Maturities outside the available XSHG sessions are marked pending and recomputed from the original signal when the calendar extends. Check XSHG coverage in the installed `exchange-calendars` before year-end. Beyond bundled coverage, require complete exchange-published SZSE calendar months for the uncovered dates. Fail closed on missing or inconsistent dates or session flags.
- The digest prioritizes risk disclosures and changes to review conditions for the watchlist and tracked picks. It checks seven days of releases against IDs from delivered issues, flags incomplete searches and can recover missing releases within the window. It compares dated statements for changes in profit growth, revenue growth and operating cash flow per share. Headline matches prompt a check of the linked original.
- Tracking starts at the next open. The report marks a reversal in profit or relative performance against the CSI 300, and gives one follow-up check. Updated priority is separate from the original opinion. Only timely, confirmed simulated buys with matching delivered condition text enter condition monitoring. Older calls keep their original scoring rules.
- The printed five-session low or twenty-session mean stays fixed. Unadjusted closes determine breaches and recoveries, without inferring a crossing over missing data. Sixty-session calls check later disclosed reports for negative net profit growth or negative cumulative operating cash flow per share even after removal from the watchlist. Recent changes in undelivered drafts can appear in the next issue within seven days.
- A separate comparison assumes exit at the next open after the first breach, then zero interest. Both paths use the same adjusted prices and a 0.20 percentage point round-trip cost. Exclusions include a breach at maturity, missing prices, a single-price exit session or a change in the adjustment offset between signal and breach. Check corporate actions before interpreting unadjusted prices. Original maturity results remain intact. No orders, extra model requests, delivery windows or new credentials are involved.

#### Next-session risk and timing

- Use 61 consecutive unadjusted daily bars. For each day take the larger absolute deviation of high or low from the previous close as a fraction of that close. Multiply the latest close by the 49th smallest of 60 deviations to obtain the half-width. Round bounds to cents. This targets roughly 80% full-session coverage. Gaps, corporate actions and news can breach the range. It supplies no directional forecast, price target, stop or profit probability.
- Only score timely, receipt-matched ranges against the exact following high and low. Show coverage, mean half-width and new breaches separately from paper performance. Suspended and missing sessions stay pending with active lookups for 30 calendar days. Never invent historical ranges.
- Compare four completed Sina hourly bars with Tencent daily open and close. A discrepancy over CNY 0.006 blocks selection, advice and forecasts. Missing secondary data simply omits intraday context. First-hour volume is compared with the previous 20 opening hours. Include basic EPS excluding nonrecurring items when available.
- The watchlist workflow defaults to two workers unless `MAX_WORKERS` is set. Set it to 1 if rate limited. Fetch business profiles alongside quotes. Checks and restores install minimal dependencies. Only full analysis requires the complete stack. Extract `watchlist-timing` seconds for collection, analysis and review/rendering and `watchlist-search-success` counts for successful Bocha and Anspire searches by the main analysis pipeline. These exclude model calls, failed attempts and other paths. Use vendor invoices for actual charges.

### Modify Watchlist

Method 1: Modify repo Secret `STOCK_LIST`

Method 2: Modify code directly then push:
```bash
# Modify .env.example or set default value in code
git commit -am "Update stock list"
git push
```

### FAQ

**Q: Why isn't the scheduled task running?**
A: GitHub Actions may delay or drop scheduled jobs under load. Check the workflow state, session guard and receipts.

**Q: How to view historical reports?**
A: Actions → Select run record → Artifacts → Download `analysis-reports-xxx`

**Q: Is the free quota enough?**
A: Each run takes about 2-5 minutes, 22 workdays per month = 44-110 minutes, well below the 2000 minute limit.

---

**Wishing you a smooth deployment!**
