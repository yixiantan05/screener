# yx Screener

A swing and day-trading screener website that updates itself on GitHub for free.

- **Swing screener**: scans every eligible US stock after every US close (6:15am Singapore, Tue–Sat). Tabs: Market (with a position-size calculator), Triggered, Waiting, Forming, Sectors, News, History, plus a candlestick chart for each listed stock. Each stock shows its sector trend, the IWM trend and its next earnings date.
- **Day trading screener**: tabs are Live, Daily results, Top gappers, High-of-day momentum, News & halts.
  - **Live** runs in your codespace during the session: `git pull && pip install -q -r requirements.txt && python3 live/day_live.py`, then open the private link it prints. Trades and notes stay in `live/data` in the codespace and are never committed. Practise on a past day with `--replay`.
  - **Daily results** runs the same rules over every US stock after each session (`.github/workflows/day-results.yml`) and keeps the running score.
  - **Top gappers, momentum, news** come from the pre-market scan. The scan uses Ross Cameron's 5 pillars.

## Set it up (about 15 minutes)

1. **Make a GitHub account** at github.com if you don't have one.
2. **Create a repository**: click **+** → **New repository**. Name it `screener`, choose **Public**, and click **Create repository**.
3. **Upload the files**:
   - Unzip this package on your computer.
   - In the new repository, click **uploading an existing file**.
   - Drag in everything inside the unzipped folder, including the hidden `.github` folder. On a Mac, press Cmd+Shift+. in Finder to show it.
   - Click **Commit changes**.
   - Check that `.github/workflows/swing.yml` is listed in the repository. If the web uploader skipped the folder, create the two workflow files by hand with **Add file → Create new file**. Paste in their contents, using the same paths.
4. **Turn on the website**:
   - Go to **Settings → Pages**.
   - Under *Build and deployment*, set Source to **Deploy from a branch**, Branch to **main**, and folder to **/docs**.
   - Click **Save**.
   - After about a minute your site is live at `https://YOUR-USERNAME.github.io/screener/`.
5. **Run the first scans**:
   - Go to **Actions**. If GitHub asks, click **I understand… enable them**.
   - Click **Swing scan → Run workflow**.
   - Then click **Day trading pre-market scan → Run workflow**.
   - Each takes 5–15 minutes. When they turn green, refresh your site.
6. **Optional secrets**: go to **Settings → Secrets and variables → Actions → New repository secret**.
   - `ANTHROPIC_API_KEY`: adds a one-line "Why it matters" to each news item. You can get a key at console.anthropic.com. It costs well under US$1 a month at this volume.
   - `TELEGRAM_TOKEN` and `TELEGRAM_CHAT_ID`: turns on phone alerts (new setups, market filter changes, big news and Fed/CPI/jobs reminders). `MY_STOCKS`, e.g. `AAPL, MSFT`, is the starting list of stocks to follow; after that, text the bot `add NVDA`, `remove NVDA` or `list`.

## On your phone

Open your site link in Safari (iPhone) or Chrome (Android). Then:
- **iPhone**: tap **Share → Add to Home Screen**.
- **Android**: tap **⋮ → Add to Home screen**.

It opens full screen like an app. Data refreshes every time you open it.

## Good to know

- **Data comes from Yahoo Finance.** It's free but unofficial, so a scan can occasionally fail. If a run fails, just run it again from the Actions tab.
- **The GitHub day scan is pre-market only.** GitHub can start scheduled runs hours late, so the workflow is asked every hour and the first run that starts in time does the 8:00, 8:45 and 9:15am New York scans. Live setups need the program running in your codespace. Yahoo's float figures are approximate.
- **GitHub can start scheduled runs hours late.**
- **GitHub pauses schedules after 60 days with no activity in the repository.** If the site stops updating, go to **Actions** and re-enable the workflows.
- **Universe (26 Dec 2026 rules):** all US-listed stocks in every sector, with market cap $100M–10B, price $2–50, US$1M+ and 200k+ shares traded a day. Stocks in the sectors that did best in the backtest (tech, industrials, energy, and health care in the Russell 2000 `universe.csv`) get a "Strong sector" badge; others get "Weak sector". Sector and market cap come from the Nasdaq symbol lists. To scan the Russell 2000 only, use `python scripts/build_swing.py --scope r2k` in `.github/workflows/swing.yml`. Refresh `universe.csv` from the iShares IWM holdings page after each Russell reconstitution.
- **Two setups:** Bounce (a dip to the 9/21 EMA within 6 days of a surge) and Tight flag (3–10 days after a surge, whole range within 15%, every close above the 21 EMA, flag high at most 3% over the surge high). Both trigger on a close above the bounce or flag high on 1.5× volume with ADX 30–50 and CVD positive. A marubozu trigger candle (green, body 80%+ of the range) adds 1% risk.
- **Market and money rules:** QQQ and IWM must both be in uptrends for new trades. A setups (ADX 30–40) risk 4%, B setups (ADX 40–50) risk 2%; add the same size at +1R; max hold 20 days, stop 12–20% below entry (or the swing low in between), max 10 open and 5 new a week. Idle money goes in QQQ while QQQ is above its 200-day SMA, otherwise cash: the Market banner shows which.
- **Changing the rules:**
  - Swing rules are in `scripts/screener.py` (`RULES`).
  - Day pillars are in `scripts/build_day.py` (`P`).
  - The stock universe is `universe.csv` (iShares Russell 2000 holdings). Replace it with a fresh download any time.
- **Test on your own computer**: run `pip install -r requirements.txt`, then `python scripts/build_swing.py`, then `python -m http.server -d docs` and open http://localhost:8000.

## Files

| Path | What it does |
| --- | --- |
| `scripts/screener.py` | Your swing rules: Triggered / Waiting / Forming |
| `scripts/build_swing.py` | Runs the rules, index and sector trends, charts, news → `docs/data/` |
| `scripts/history.py` | Signal history: follows every Triggered signal with your exit rules → `docs/data/history.json` |
| `scripts/universe.py` | Builds the all-US stock list (optional wider scan, and the day scan's fallback list) |
| `scripts/build_day.py` | Pre-market gapper scan → `docs/data/day.json` |
| `scripts/day_scans.sh` | Runs the pre-market scan at set New York times |
| `scripts/build_day_results.py` | Day-trading results after each session → `docs/data/day_results/` |
| `live/day_live.py` | Live day-trading scan and paper trades, run in your codespace |
| `scripts/summarise.py` | Optional Claude "Why it matters" lines |
| `docs/` | The website (GitHub Pages serves this folder) |
| `.github/workflows/` | The schedules |
