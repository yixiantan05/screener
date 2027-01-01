"""
Day-trading backtest of yx's adjusted Ross Cameron method on 1-minute bars with real pre-market volume.

Data: Massive (formerly Polygon.io). The free Basic plan works but is limited to 5 requests a minute,
so the download is slow; it saves every file and can be stopped and restarted any time.

    export MASSIVE_KEY=your_key_here
    python research/day_backtest.py download --years 2                  # step 1: data, every gapper (resumable)
    python research/day_backtest.py news                                # step 2: news for stocks with signals (resumable)
    python research/day_backtest.py test                                # step 3: backtest -> research/out/
    python research/day_backtest.py grid                                # step 4: every combination -> research/out/grid.md
    python research/day_backtest.py support                             # which support works best for the pullback
    python research/day_backtest.py final [--from 2025-01-01 --to 2025-12-24]   # stress test of the best rules
    python research/day_backtest.py dux                                 # Steven Dux ideas, one at a time and combined

Send research/out/summary.md, research/out/grid.md and research/out/trades_base.csv back to Claude.

Rules tested (base):
- Entries 7:00-10:00 New York time (8-11pm Singapore in winter), everything closed by 11:00.
- At the setup bar the stock is: up 10%+ on the previous close, priced $2-20, float under 20M shares,
  relative volume 5x+ (volume so far today >= 25% of its 50-day average daily volume, roughly 5x for the time
  of day before the open), and one of the top 3 qualifying gainers at that minute.
- Setup: a push to a new high of day, then 1-5 one-minute pullback bars that give back no more than half the
  move, average pullback volume below the push bar's volume, MACD(12,26,9) above its signal line.
- Entry: buy-stop 2c above the last pullback bar's high, live for the next bar only (re-armed each bar).
- Stop 1c under the pullback low. Target 2R limit. Time stop: if 3 bars after the fill it has not closed
  above entry, sell at that close. Max 2 trades per stock per day.
- A bar that touches both stop and target counts as a stop. A stop inside the fill bar counts as hit.
- Account US$1,480 (S$2,000), 2% risk a trade, one position at a time, max 3 trades a day, stop after 2 losses.
"""
import argparse, json, os, sys, time, glob, itertools, datetime as dt
import numpy as np, pandas as pd

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, 'data')
OUT = os.path.join(ROOT, 'out')
API = 'https://api.polygon.io'


# ---------------------------------------------------------------- download
class Client:
    def __init__(self, key, per_min):
        import requests
        self.s, self.key, self.gap, self.last = requests.Session(), key, 60.0 / per_min + 0.3, 0.0

    def get(self, path, **params):
        params['apiKey'] = self.key
        for attempt in range(6):
            wait = self.gap - (time.time() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.last = time.time()
            r = self.s.get(API + path, params=params, timeout=60)
            if r.status_code == 429:
                time.sleep(20); continue
            if r.status_code >= 500:
                time.sleep(10); continue
            if r.status_code in (401, 403):
                # dates older than the plan allows: skip them instead of stopping the whole download
                print(f'skipped (not in plan): {path}', flush=True)
                return {}
            r.raise_for_status()
            return r.json()
        raise RuntimeError('too many retries: ' + path)


def trading_days(start, end):
    d = pd.bdate_range(start, end)
    return [x.strftime('%Y-%m-%d') for x in d]


def download(a):
    key = os.environ.get('MASSIVE_KEY') or os.environ.get('POLYGON_KEY')
    if not key:
        sys.exit('Set MASSIVE_KEY first: export MASSIVE_KEY=your_key')
    c = Client(key, a.per_min)
    os.makedirs(os.path.join(DATA, 'daily'), exist_ok=True)
    os.makedirs(os.path.join(DATA, 'min'), exist_ok=True)
    end = pd.Timestamp.now(tz='America/New_York').normalize() - pd.Timedelta(days=1)
    start = end - pd.DateOffset(years=a.years) - pd.Timedelta(days=90)   # extra 90 days for the 50-day average
    days = trading_days(start, end)
    # 1. whole-market daily bars, one request per day
    for i, day in enumerate(days):
        f = os.path.join(DATA, 'daily', day + '.json')
        if os.path.exists(f):
            continue
        j = c.get(f'/v2/aggs/grouped/locale/us/market/stocks/{day}', adjusted='true')
        json.dump(j.get('results') or [], open(f, 'w'))
        if i % 20 == 0:
            print(f'daily {day} ({i + 1}/{len(days)})', flush=True)
    # 2. pick gapper days
    cands = gappers(a.per_day, a.min_vol)
    cands = cands[cands.date >= (end - pd.DateOffset(years=a.years)).strftime('%Y-%m-%d')]
    cands.to_csv(os.path.join(DATA, 'candidates.csv'), index=False)
    print(f'{len(cands)} gapper stock-days to download ({cands.date.nunique()} days). '
          f'At {a.per_min} requests a minute that is about {len(cands) / a.per_min / 60:.1f} hours.', flush=True)
    # 3. 1-minute bars incl. pre-market for each gapper day
    for n, r in enumerate(cands.itertuples()):
        f = os.path.join(DATA, 'min', f'{r.ticker}_{r.date}.json')
        if os.path.exists(f):
            continue
        j = c.get(f'/v2/aggs/ticker/{r.ticker}/range/1/minute/{r.date}/{r.date}', adjusted='true', sort='asc', limit=50000)
        json.dump(j.get('results') or [], open(f, 'w'))
        if n % 25 == 0:
            print(f'minute bars {n + 1}/{len(cands)}', flush=True)
    # 4. floats (today's figure, from Yahoo: an approximation for past dates)
    floats(sorted(cands.ticker.unique()))
    print('download complete')


def load_daily():
    rows = []
    for f in sorted(glob.glob(os.path.join(DATA, 'daily', '*.json'))):
        day = os.path.basename(f)[:-5]
        for r in json.load(open(f)):
            if 'T' in r and 'c' in r:
                rows.append((r['T'], day, r.get('o'), r.get('h'), r.get('l'), r['c'], r.get('v', 0)))
    d = pd.DataFrame(rows, columns=['ticker', 'date', 'o', 'h', 'l', 'c', 'v'])
    d = d[d.ticker.str.fullmatch(r'[A-Z]{1,5}')].sort_values(['ticker', 'date'])
    g = d.groupby('ticker')
    d['pc'] = g.c.shift()
    d['av50'] = g.v.transform(lambda s: s.rolling(50, min_periods=20).mean().shift())
    return d


def gappers(per_day, vmin=0.25):
    """Every stock that could have qualified at some minute, using only conditions any traded stock must meet
    (no hindsight): prev close $1.50-20, day high at least 10% above prev close, full-day volume at least
    `vmin` x its 50-day average (the RVOL rule needs 25% of a normal day's volume by entry time).
    per_day=0 keeps every one; a number keeps only the top N by high-of-day gain (that uses hindsight)."""
    d = load_daily()
    d = d[d.pc.between(1.5, 20) & (d.h >= d.pc * 1.10) & (d.v >= vmin * d.av50)].copy()
    d['hi_gain'] = d.h / d.pc - 1
    d = d.sort_values(['date', 'hi_gain'], ascending=[True, False])
    if per_day:
        d = d.groupby('date').head(per_day)
    return d[['ticker', 'date', 'pc', 'av50', 'v', 'hi_gain']]


def floats(tickers):
    f = os.path.join(DATA, 'floats.json')
    fl = json.load(open(f)) if os.path.exists(f) else {}
    try:
        import yfinance as yf
    except ImportError:
        print('pip install yfinance for floats; skipping'); return
    for t in tickers:
        if t in fl:
            continue
        try:
            fl[t] = yf.Ticker(t).get_info().get('floatShares')
        except Exception:
            fl[t] = None
        json.dump(fl, open(f, 'w'))
    print(f'floats: {sum(v is not None for v in fl.values())}/{len(fl)} found')


# ---------------------------------------------------------------- backtest
P = dict(gain=0.10, pmin=2.0, pmax=20.0, max_float=20e6, rvol_frac=0.25, top=3, start='07:00', last_entry='10:00',
         flat='11:00', pb_min=1, pb_max=5, retrace=0.5, R=2.0, time_bars=3, per_stock=2, slip=0.002, need_macd=True,
         need_float=True, need_top=True, tick=0.02, bar='1min')


def load_minutes(r, bar):
    f = os.path.join(DATA, 'min', f'{r.ticker}_{r.date}.json')
    if not os.path.exists(f):
        return None
    j = json.load(open(f))
    if not j:
        return None
    x = pd.DataFrame(j)
    x.index = pd.to_datetime(x.t, unit='ms', utc=True).dt.tz_convert('America/New_York')
    x = x.rename(columns={'o': 'Open', 'h': 'High', 'l': 'Low', 'c': 'Close', 'v': 'Volume'})[['Open', 'High', 'Low', 'Close', 'Volume']]
    if bar != '1min':
        x = x.resample(bar, label='left', closed='left').agg({'Open': 'first', 'High': 'max', 'Low': 'min', 'Close': 'last', 'Volume': 'sum'}).dropna()
    e12, e26 = x.Close.ewm(span=12, adjust=False).mean(), x.Close.ewm(span=26, adjust=False).mean()
    x['macd'] = e12 - e26
    x['sig'] = x.macd.ewm(span=9, adjust=False).mean()
    return x


def frames(cands, fl, p):
    """{date: {ticker: bars 4:00-flat}} with gain, volume, 9 EMA, VWAP and the fixed pillar checks."""
    out = {}
    for r in cands.itertuples():
        x = load_minutes(r, p['bar'])
        if x is None:
            continue
        x['ema9'] = x.Close.ewm(span=9, adjust=False).mean()
        x['ema20'] = x.Close.ewm(span=20, adjust=False).mean()
        d = x.between_time('04:00', p['flat']).copy()
        if len(d) < 10 or len(d.between_time('04:00', '11:00')) < 10:
            continue
        d['gain'] = d.Close / r.pc - 1
        d['cumvol'] = d.Volume.cumsum()
        tp = (d.High + d.Low + d.Close) / 3
        d['vwap'] = (tp * d.Volume).cumsum() / d.Volume.cumsum().replace(0, np.nan)
        f = fl.get(r.ticker)
        d.attrs['float_ok'] = f is not None and f < p['max_float']
        d.attrs['float'] = f
        d.attrs['rv_ok'] = (d.cumvol >= p['rvol_frac'] * r.av50).values
        out.setdefault(r.date, {})[r.ticker] = d
    apply(out, p)
    return out


def apply(out, p):
    """(Re)compute the qualifying flag and the top-N rank for a gain range and filter set."""
    gmax = p.get('gain_max', 1e9)
    for day, fr in out.items():
        for t, d in fr.items():
            fv = d.attrs.get('float')
            fok = (fv is not None and p.get('fmin', 0) <= fv < p['max_float']) if p['need_float'] else True
            d['qual'] = (d.gain >= p['gain']) & (d.gain <= gmax) & d.Close.between(p['pmin'], p['pmax']) & d.attrs['rv_ok'] & fok
        g = pd.DataFrame({t: d.gain.where(d.qual) for t, d in fr.items()}).sort_index().ffill()
        q = pd.DataFrame({t: d.qual for t, d in fr.items()}).sort_index().ffill().fillna(False).astype(bool)
        rk = g.where(q).rank(axis=1, ascending=False, method='min')
        for t, d in fr.items():
            d['rank'] = rk[t].reindex(d.index)
            d['top'] = d['rank'] <= p['top']


def trades_for(t, d, p):
    o, h, l, cl, v = d.Open.values, d.High.values, d.Low.values, d.Close.values, d.Volume.values
    tm = d.index.strftime('%H:%M').values
    macd_ok = (d.macd > d.sig).values
    qual, top = d['qual'].values, d['top'].values
    e9, vw, e20 = d.ema9.values, d.vwap.values, d.ema20.values
    out = []
    hod, hod_i, low_before, run_low, pb_n, pb_low, n_tr, need_new = -1, -1, 1e9, 1e9, 0, 1e9, 0, False
    i = 0
    # bars after the flat time are ignored, so one set of frames can serve several sessions
    N = max(2, int(np.searchsorted(tm, p['flat'], side='right')))
    cumv = d.cumvol.values
    fv = d.attrs.get('float')
    while i < N - 1:
        if h[i] > hod:
            need_new = False
            hod, hod_i, low_before, pb_n, pb_low = h[i], i, run_low, 0, 1e9
        else:
            pb_n += 1
            pb_low = min(pb_low, l[i])
        run_low = min(run_low, l[i])
        armed = False
        if p['pb_min'] <= pb_n <= p['pb_max'] and not need_new and n_tr < p['per_stock'] and p['start'] <= tm[i] < p['last_entry']:
            base = low_before if low_before < 1e9 else l[hod_i]
            move = hod - base
            retr = (hod - pb_low) / move if move > 0 else 9
            pbv = v[hod_i + 1:i + 1].mean()
            armed = retr <= p['retrace'] and pbv < v[hod_i] and (macd_ok[i] or not p['need_macd']) \
                and bool(qual[i]) and (bool(top[i]) or not p['need_top'])
            if armed and p.get('ema9'):
                # 9 EMA as support: the pullback dipped to within 1% of the 1-minute 9 EMA and every pullback
                # candle closed above it
                lo_e9 = min(e9[hod_i + 1:i + 1])
                armed = pb_low <= lo_e9 * 1.01 and all(cl[hod_i + 1:i + 1] > e9[hod_i + 1:i + 1])
            if armed and (p.get('rot_min', 0) > 0 or p.get('rot_max', 1e9) < 1e9):
                # Dux's rotations: volume traded so far today divided by the float
                rot = cumv[i] / fv if fv else None
                armed = rot is not None and p.get('rot_min', 0) <= rot <= p.get('rot_max', 1e9)
            if armed and p.get('vwap'):
                armed = cl[i] > vw[i]
            if armed and (p.get('retr_min', 0) > 0 or p.get('retr_max', 9) < 9):
                armed = p.get('retr_min', 0) <= retr < p.get('retr_max', 9)
            sup = p.get('support', 'none')
            if armed and sup != 'none':
                seg = slice(hod_i + 1, i + 1)
                def held(line):
                    # the pullback dipped to within 1% of the line and no pullback candle closed below it
                    return pb_low <= min(line[seg]) * 1.01 and all(cl[seg] >= line[seg])
                ok = {'ema9': held(e9), 'ema20': held(e20), 'vwap': held(vw)}
                armed = ok['ema9'] or ok['vwap'] if sup == 'ema9_or_vwap' else ok[sup]
            if armed and p.get('entry', 'pb_high') == 'confirm':
                # wait for a confirmation candle: a green candle that closes above the previous candle's high
                armed = i > hod_i + 1 and cl[i] > o[i] and cl[i] > h[i - 1]
        if armed:
            trig, j = (hod if p.get('entry') == 'hod' else h[i]) + p['tick'], i + 1
            if h[j] >= trig:
                entry = max(o[j], trig) * (1 + p['slip'])
                stop = pb_low - 0.01
                risk = entry - stop
                if risk > 0:
                    target, res, k, why = entry + p['R'] * risk, None, j, ''
                    part = p.get('partial')
                    if l[j] <= stop:
                        res, why = stop * (1 - p['slip']), 'stop (fill bar)'
                    elif part:
                        # Dux-style scale-out: sell half at the first target, move the stop to entry, rest at the second
                        t1, t2, half, k = entry + part[0] * risk, entry + part[1] * risk, None, j + 1
                        while k < N:
                            if half is None:
                                if l[k] <= stop:
                                    res, why = min(o[k], stop) * (1 - p['slip']), 'stop'; break
                                if h[k] >= t1:
                                    half = (t1 if p.get('cap_target') else max(o[k], t1))
                                    if h[k] >= t2:
                                        res, why = (half + (t2 if p.get('cap_target') else max(o[k], t2))) / 2, 'both targets'; break
                                elif k - j >= p['time_bars'] and cl[k] <= entry:
                                    res, why = cl[k], 'time stop'; break
                            else:
                                if l[k] <= entry:
                                    res, why = (half + min(o[k], entry) * (1 - p['slip'])) / 2, 'half, rest at entry'; break
                                if h[k] >= t2:
                                    res, why = (half + (t2 if p.get('cap_target') else max(o[k], t2))) / 2, 'both targets'; break
                            k += 1
                        if res is None:
                            k = N - 1
                            res, why = ((half + cl[N - 1]) / 2 if half is not None else cl[N - 1]), 'flat close'
                    else:
                        k = j + 1
                        while k < N:
                            if l[k] <= stop:
                                res, why = min(o[k], stop) * (1 - p['slip']), 'stop'; break
                            if h[k] >= target:
                                res, why = (target if p.get('cap_target') else max(o[k], target)), 'target'; break
                            if k - j >= p['time_bars'] and cl[k] <= entry:
                                res, why = cl[k], 'time stop'; break
                            k += 1
                        if res is None:
                            k, res, why = N - 1, cl[N - 1], '11:00 close'
                    out.append(dict(ticker=t, day=str(d.index[j].date()), t_in=d.index[j], t_out=d.index[min(k, N - 1)],
                                    entry=round(entry, 4), stop=round(stop, 4), exit=round(res, 4), R=(res - entry) / risk,
                                    risk_ps=risk, stop_pct=risk / entry * 100, why=why, gain_at_setup=float(d.gain.iat[i]),
                                    rank=float(d['rank'].iat[i]), pre_market=tm[j] < '09:30',
                                    float=fv, rot=(cumv[i] / fv if fv else None), vol_at_setup=float(cumv[i])))
                    n_tr += 1
                    need_new, pb_n, pb_low = True, 0, 1e9
                    i = max(k, j) + 1
                    continue
        i += 1
    return out


FEES = {
    'IBKR Lite': lambda sh, px: 0.000195 * sh / 2 + 0.0000206 * sh * px / 2,
    'IBKR Pro': lambda sh, px: min(max(1.0, 0.005 * sh), 0.01 * sh * px) + 0.0002 * sh,
    'moomoo': lambda sh, px: 0.99 + 0.003 * sh,
    'Tiger': lambda sh, px: 1.99 + 0.003 * sh,
}


def portfolio(tr, start_usd=1480.0, risk_pct=0.02, max_day=3, max_losses=2, fee='IBKR Lite'):
    if tr.empty:
        return pd.DataFrame()
    eq, log = start_usd, []
    for day, g in tr.sort_values('t_in').groupby('day'):
        n = losses = 0; busy = None
        for x in g.itertuples():
            if n >= max_day or losses >= max_losses:
                break
            if busy is not None and x.t_in <= busy:
                continue
            risk_usd = eq * risk_pct
            sh = int(min(risk_usd / x.risk_ps, eq / x.entry))
            if sh < 1:
                continue
            fees = FEES[fee](sh, x.entry) + FEES[fee](sh, x.exit)
            pnl = sh * (x.exit - x.entry) - fees
            eq += pnl; n += 1; losses += pnl < 0; busy = x.t_out
            log.append(dict(**x._asdict(), shares=sh, fees=fees, pnl=pnl, equity=eq))
    return pd.DataFrame(log)


def run(cands, fl, fr=None, **kw):
    p = dict(P); p.update(kw)
    if fr is None:
        fr = frames(cands, fl, p)
    else:
        apply(fr, p)
    tr = [x for day, f in fr.items() for t, d in f.items() for x in trades_for(t, d, p)]
    return pd.DataFrame(tr)


# ---------------------------------------------------------------- news
def news_dl(a):
    """Download news for every ticker that gives at least one signal under the loosest rules."""
    key = os.environ.get('MASSIVE_KEY') or os.environ.get('POLYGON_KEY')
    if not key:
        sys.exit('Set MASSIVE_KEY first')
    c = Client(key, a.per_min)
    os.makedirs(os.path.join(DATA, 'news'), exist_ok=True)
    cands, fl = load_cands()
    loose = run(cands, fl, need_top=False, need_float=False, need_macd=False, gain=0.10, start='07:00', last_entry='10:30')
    tickers = sorted(loose.ticker.unique()) if len(loose) else []
    start, end = cands.date.min(), cands.date.max()
    print(f'news for {len(tickers)} tickers that give signals; about {len(tickers) / a.per_min:.0f} minutes', flush=True)
    for n, t in enumerate(tickers):
        f = os.path.join(DATA, 'news', t + '.json')
        if os.path.exists(f):
            continue
        items, url, params = [], f'/v2/reference/news', dict(ticker=t, limit=1000, order='asc',
                                                           **{'published_utc.gte': start, 'published_utc.lte': end + 'T23:59:59Z'})
        j = c.get(url, **params)
        items += [dict(time=x.get('published_utc'), title=x.get('title')) for x in j.get('results') or []]
        json.dump(items, open(f, 'w'))
        if n % 25 == 0:
            print(f'news {n + 1}/{len(tickers)}', flush=True)
    print('news complete')


RED = r"\b(offering|priced? (?:a |an |its )?(?:public|registered|underwritten|private placement)|private placement|registered direct|at[- ]the[- ]market|atm program|warrants?|reverse (?:stock )?split|going concern|delist|nasdaq (?:deficiency|notice|non-?compliance)|minimum bid|dilut|shelf registration|s-3|f-3|resale|convertible note|bankrupt|chapter 11|default)"
GRADE_A = r"\b(fda (?:approv|clear|grants|accept)|approv(?:al|ed) (?:of|for|by)|510\(k\)|breakthrough (?:therapy|device)|fast track|orphan drug|phase (?:2|ii|3|iii)\b.*(?:met|positive|success|statistically significant|achiev)|(?:met|achiev)\w* (?:its |the )?primary endpoint|topline|to (?:be )?acquire|acquisition of|merger agreement|definitive agreement|tender offer|buyout|take[- ]private|per share in cash|\$\d+(?:\.\d+)? per share|raises? (?:full[- ]year |fy|annual )?guidance|record (?:revenue|quarter)|beats?|contract (?:worth|valued)|\$\d+(?:\.\d+)? ?(?:million|billion|m|b) (?:contract|order|award|deal)|awarded|department of (?:defense|energy|war)|u\.s\. (?:army|navy|air force)|nvidia|microsoft|amazon|google|apple|tesla|openai)"
GRADE_B = r"\b(partner|collaborat|agreement|launch|unveil|introduc|expands?|selected|order|purchase order|upgrade|initiat\w* (?:coverage|at buy)|price target|phase (?:1|i)\b|preclinical|data|results|patent|license|licensing|milestone|revenue|earnings|quarter|pilot|deploy|ai\b|crypto|bitcoin|treasury|nasdaq uplisting|uplist)"


def grade(title):
    """Grade a headline: 'RED' (offering, reverse split, ...), 'A' (value-changing), 'B' (real but smaller), 'C' (weak)."""
    import re
    t = (title or '').lower()
    if re.search(RED, t):
        return 'RED'
    if re.search(GRADE_A, t):
        return 'A'
    if re.search(GRADE_B, t):
        return 'B'
    return 'C'


def news_info(tr):
    """Per trade: whether there was a headline between the previous trading day's 4pm ET and the entry, and the
    best grade among those headlines (RED wins over everything, because an offering usually caps the move)."""
    cache, has, best = {}, [], []
    order = {'A': 0, 'B': 1, 'C': 2}
    for x in tr.itertuples():
        if x.ticker not in cache:
            f = os.path.join(DATA, 'news', x.ticker + '.json')
            if os.path.exists(f):
                items = json.load(open(f))
                cache[x.ticker] = (pd.to_datetime([i['time'] for i in items], utc=True), [i.get('title') or '' for i in items])
            else:
                cache[x.ticker] = None
        c = cache[x.ticker]
        if c is None or len(c[0]) == 0:
            has.append(False); best.append('none'); continue
        ts, titles = c
        t_in = pd.Timestamp(x.t_in).tz_convert('UTC')
        prev = pd.Timestamp(x.day) - pd.tseries.offsets.BDay(1)
        since = pd.Timestamp(prev.strftime('%Y-%m-%d') + ' 16:00', tz='America/New_York').tz_convert('UTC')
        m = (ts >= since) & (ts <= t_in)
        if not m.any():
            has.append(False); best.append('none'); continue
        gs = [grade(titles[k]) for k in np.where(m)[0]]
        has.append(True)
        best.append('RED' if 'RED' in gs else min(gs, key=lambda g: order[g]))
    return np.array(has, dtype=bool), np.array(best)


def has_news(tr):
    return news_info(tr)[0]


def news_ready():
    return os.path.isdir(os.path.join(DATA, 'news')) and len(os.listdir(os.path.join(DATA, 'news'))) > 0


def stats(tr, fee='IBKR Lite'):
    if tr.empty:
        return dict(signals=0)
    lg = portfolio(tr, fee=fee)
    half = tr.day < tr.day.sort_values().iloc[len(tr) // 2]
    s = tr.R.sort_values()
    return dict(signals=len(tr), win=round((tr.R > 0).mean() * 100), avgR=round(tr.R.mean(), 3),
                avgR_1st_half=round(tr[half].R.mean(), 3), avgR_2nd_half=round(tr[~half].R.mean(), 3),
                avgR_no_top5=round(s.iloc[:-5].mean(), 3) if len(s) > 10 else None,
                taken=len(lg), pnl_usd=round(lg.pnl.sum()) if len(lg) else 0, end_usd=round(lg.equity.iat[-1]) if len(lg) else 1480,
                fees_usd=round(lg.fees.sum()) if len(lg) else 0)


def load_cands():
    cands = pd.read_csv(os.path.join(DATA, 'candidates.csv'))
    fp = os.path.join(DATA, 'floats.json')
    fl = json.load(open(fp)) if os.path.exists(fp) else {}
    have = cands[[os.path.exists(os.path.join(DATA, 'min', f'{r.ticker}_{r.date}.json')) for r in cands.itertuples()]]
    print(f'{len(have)} of {len(cands)} stock-days downloaded, {have.date.min()} to {have.date.max()}', flush=True)
    return have, fl


def test(a):
    os.makedirs(OUT, exist_ok=True)
    have, fl = load_cands()
    fr = frames(have, fl, P)
    base = run(have, fl, fr)
    base.to_csv(os.path.join(OUT, 'trades_base.csv'), index=False)
    lines = [f'# Day-trading backtest ({have.date.min()} to {have.date.max()}, {len(have)} gapper stock-days)', '']
    lines += ['## Base rules by broker (US$1,480 start, 2% risk)', '', '| Broker | Signals | Win % | Avg R | Taken | P&L US$ | End US$ | Fees US$ |', '|---|---|---|---|---|---|---|---|']
    for fee in FEES:
        s = stats(base, fee)
        lines.append(f"| {fee} | {s.get('signals')} | {s.get('win')} | {s.get('avgR')} | {s.get('taken')} | {s.get('pnl_usd')} | {s.get('end_usd')} | {s.get('fees_usd')} |")
    variants = [('Base: 1-min, 1st+2nd pullback', {}), ('First pullback only', dict(per_stock=1)),
                ('Pre-market only (7:00-9:30)', dict(last_entry='09:30')), ('After the open only (9:30-10:30)', dict(start='09:30', last_entry='10:30')),
                ('Target 1.5R', dict(R=1.5)), ('Target 3R', dict(R=3.0)), ('No time stop', dict(time_bars=999)),
                ('Slippage 0.5%', dict(slip=0.005)), ('No slippage', dict(slip=0.0)), ('Up 20%+', dict(gain=0.20)),
                ('No top-3 rule', dict(need_top=False)), ('No float rule', dict(need_float=False)), ('No MACD rule', dict(need_macd=False)),
                ('Pullback 1-3 bars', dict(pb_max=3)), ('Retrace at most 33%', dict(retrace=0.33)),
                ('9 EMA as support', dict(ema9=True)), ('Above VWAP only', dict(vwap=True)),
                ('Gain 10-50% only', dict(gain_max=0.5)), ('Gain 30%+', dict(gain=0.30)), ('Gain 50%+', dict(gain=0.50)),
                ('5-minute bars (last test)', dict(bar='5min', pb_max=4, time_bars=2))]
    lines += ['', '## Variations (IBKR Lite fees)', '', '| Test | Signals | Win % | Avg R | 1st half | 2nd half | Without best 5 | Taken | P&L US$ | End US$ |', '|---|---|---|---|---|---|---|---|---|---|']
    for name, kw in variants:
        s = stats(base if not kw else (run(have, fl, **kw) if 'bar' in kw else run(have, fl, fr, **kw)))
        lines.append(f"| {name} | {s.get('signals')} | {s.get('win')} | {s.get('avgR')} | {s.get('avgR_1st_half')} | {s.get('avgR_2nd_half')} | {s.get('avgR_no_top5')} | {s.get('taken')} | {s.get('pnl_usd')} | {s.get('end_usd')} |")
        print(name, s, flush=True)
    if news_ready() and not base.empty:
        hn, gr = news_info(base)
        base['news'], base['news_grade'] = hn, gr
        for name, m in (('With news only', hn), ('News graded A', gr == 'A'), ('News graded A or B', np.isin(gr, ['A', 'B'])),
                        ('No red-flag news (any or none)', gr != 'RED')):
            s = stats(base[m])
            lines.append(f"| {name} | {s.get('signals')} | {s.get('win')} | {s.get('avgR')} | {s.get('avgR_1st_half')} | {s.get('avgR_2nd_half')} | {s.get('avgR_no_top5')} | {s.get('taken')} | {s.get('pnl_usd')} | {s.get('end_usd')} |")
        lines += ['', '## Base rules by news grade', '', 'A = value-changing (FDA, trial success, buyout, big contract, beat and raise). B = real but smaller. C = weak. RED = offering, warrants, reverse split, going concern.', '',
                  '| News grade | Signals | Win % | Avg R | 1st half | 2nd half |', '|---|---|---|---|---|---|']
        for g in ('A', 'B', 'C', 'RED', 'none'):
            x = base[base.news_grade == g]
            if len(x):
                h = x.day < base.day.sort_values().iloc[len(base) // 2]
                lines.append(f"| {g} | {len(x)} | {round((x.R > 0).mean() * 100)} | {round(x.R.mean(), 3)} | {round(x[h].R.mean(), 3) if h.any() else '-'} | {round(x[~h].R.mean(), 3) if (~h).any() else '-'} |")
        base.to_csv(os.path.join(OUT, 'trades_base.csv'), index=False)
    if not base.empty:
        base['month'] = base.day.str[:7]
        lines += ['', '## Base rules by month', '', '| Month | Signals | Win % | Avg R |', '|---|---|---|---|']
        for m, g in base.groupby('month'):
            lines.append(f'| {m} | {len(g)} | {round((g.R > 0).mean() * 100)} | {round(g.R.mean(), 2)} |')
        lines += ['', '## Base rules by exit', '', '| Exit | Trades | Avg R |', '|---|---|---|']
        for w, g in base.groupby('why'):
            lines.append(f'| {w} | {len(g)} | {round(g.R.mean(), 2)} |')
        lines += ['', f'Median stop distance: {base.stop_pct.median():.1f}% of entry.']
    open(os.path.join(OUT, 'summary.md'), 'w').write('\n'.join(lines))
    print('\n'.join(lines))
    print('\nWritten: research/out/summary.md and research/out/trades_base.csv')


GAINS = [(0.10, None), (0.20, None), (0.30, None), (0.50, None), (0.10, 0.50), (0.10, 1.00), (0.20, 1.00), (0.30, 1.50)]
SESSIONS = {'7:00-10:00': ('07:00', '10:00'), 'pre-market 7:00-9:30': ('07:00', '09:30'), 'after open 9:30-10:30': ('09:30', '10:30')}


def grid(a):
    """Every combination of: news (any / required / graded A or B / no red flag) x 9 EMA support (off / on) x gain range (8) x
    pullbacks (1st only / 1st+2nd) x session (3) = 384 tests. Ranked so that only results that held up in
    both halves of the period and had 30+ signals count as robust."""
    os.makedirs(OUT, exist_ok=True)
    have, fl = load_cands()
    fr = frames(have, fl, P)
    nr = news_ready()
    rows, n = [], 0
    for (g0, g1), ema, per, (sname, (st, le)) in itertools.product(GAINS, (False, True), (1, 2), SESSIONS.items()):
        kw = dict(gain=g0, gain_max=g1 if g1 else 1e9, ema9=ema, per_stock=per, start=st, last_entry=le)
        tr = run(have, fl, fr, **kw)
        if nr and len(tr):
            hn, gr = news_info(tr)
            opts = {'any': np.ones(len(tr), bool), 'required': hn, 'A or B': np.isin(gr, ['A', 'B']), 'no red flag': gr != 'RED'}
        else:
            opts = {'any': None}
        for news, m in opts.items():
            x = tr if m is None else tr[m]
            s = stats(x)
            rows.append(dict(gain=f"{int(g0 * 100)}%-{str(int(g1 * 100)) + '%' if g1 else 'any'}", ema9=ema, news=news,
                             pullbacks='1st only' if per == 1 else '1st+2nd', session=sname, **s))
        n += 1
        if n % 12 == 0:
            print(f'{n}/96 rule sets done', flush=True)
    r = pd.DataFrame(rows)
    r.to_csv(os.path.join(OUT, 'grid.csv'), index=False)
    ok = r[(r.signals >= 30) & (r.avgR_1st_half > 0) & (r.avgR_2nd_half > 0)].copy()
    cols = ['gain', 'news', 'ema9', 'pullbacks', 'session', 'signals', 'win', 'avgR', 'avgR_1st_half', 'avgR_2nd_half', 'avgR_no_top5', 'taken', 'pnl_usd', 'end_usd']
    def table(df):
        out = ['| ' + ' | '.join(cols) + ' |', '|' + '---|' * len(cols)]
        for x in df[cols].itertuples(index=False):
            out.append('| ' + ' | '.join(str(v) for v in x) + ' |')
        return out
    lines = [f'# Every combination ({len(r)} tests, IBKR Lite fees, US$1,480 start)', '',
             f'Robust = 30+ signals and positive average R in both halves of the period: {len(ok)} of {len(r)} tests.', '',
             '## Top 20 robust by P&L', ''] + table(ok.sort_values('pnl_usd', ascending=False).head(20))
    lines += ['', '## Top 20 robust by average R', ''] + table(ok.sort_values('avgR', ascending=False).head(20))
    lines += ['', '## Top 20 overall by P&L (may be luck)', ''] + table(r.sort_values('pnl_usd', ascending=False).head(20))
    for col in ('gain', 'news', 'ema9', 'pullbacks', 'session'):
        m = r[r.signals >= 10].groupby(col).agg(tests=('avgR', 'size'), median_avgR=('avgR', 'median'), median_pnl=('pnl_usd', 'median'))
        lines += ['', f'## Effect of {col} (median across all tests with 10+ signals)', '', '| ' + col + ' | tests | median avg R | median P&L US$ |', '|---|---|---|---|']
        for k, x in m.iterrows():
            lines.append(f'| {k} | {x.tests} | {round(x.median_avgR, 3)} | {round(x.median_pnl)} |')
    if not nr:
        lines += ['', 'News not tested: run `python research/day_backtest.py news` first.']
    open(os.path.join(OUT, 'grid.md'), 'w').write('\n'.join(lines))
    print('\n'.join(lines[:30]))
    print('\nWritten: research/out/grid.md and research/out/grid.csv')


def support(a):
    """Which support works best for the pullback, on the best rules (10-50%, first pullback, after the open)?
    support line x how deep the pullback is x how you enter."""
    os.makedirs(OUT, exist_ok=True)
    have, fl = load_cands()
    fr = frames(have, fl, P)
    SUP = {'none': 'None (price action only)', 'ema9': '9 EMA held', 'ema20': '20 EMA held', 'vwap': 'VWAP held', 'ema9_or_vwap': '9 EMA or VWAP held'}
    RET = {'any': (0, 0.5), '0-25%': (0, 0.25), '25-38%': (0.25, 0.382), '38-50%': (0.382, 0.5), 'up to 62%': (0, 0.618)}
    ENT = {'pb_high': 'Break of last pullback candle', 'confirm': 'After a green confirmation candle', 'hod': 'Break of the high of day'}
    rows = []
    for (sk, sn), (rk, (r0, r1)), (ek, en) in itertools.product(SUP.items(), RET.items(), ENT.items()):
        kw = dict(BEST, support=sk, retr_min=r0, retr_max=r1, retrace=max(r1, 0.5), entry=ek)
        s = stats(run(have, fl, fr, **kw))
        rows.append(dict(support=sn, pullback_depth=rk, entry=en, **s))
    r = pd.DataFrame(rows)
    r.to_csv(os.path.join(OUT, 'support.csv'), index=False)
    cols = ['support', 'pullback_depth', 'entry', 'signals', 'win', 'avgR', 'avgR_1st_half', 'avgR_2nd_half', 'avgR_no_top5', 'pnl_usd', 'end_usd']
    def table(df):
        out = ['| ' + ' | '.join(cols) + ' |', '|' + '---|' * len(cols)]
        out += ['| ' + ' | '.join(str(v) for v in x) + ' |' for x in df[cols].itertuples(index=False)]
        return out
    ok = r[(r.signals >= 30) & (r.avgR_1st_half > 0) & (r.avgR_2nd_half > 0)]
    lines = [f'# Pullback support test ({len(r)} tests on the best rules: up 10-50%, first pullback, 9:30-10:30 ET)', '',
             f'Robust = 30+ signals and positive in both halves: {len(ok)} of {len(r)}.', '', '## Top 15 robust by average R', ''] + table(ok.sort_values('avgR', ascending=False).head(15))
    lines += ['', '## Top 15 robust by P&L', ''] + table(ok.sort_values('pnl_usd', ascending=False).head(15))
    for col in ('support', 'pullback_depth', 'entry'):
        m = r[r.signals >= 10].groupby(col).agg(tests=('avgR', 'size'), median_avgR=('avgR', 'median'), median_signals=('signals', 'median'))
        lines += ['', f'## Effect of {col}', '', f'| {col} | tests | median avg R | median signals |', '|---|---|---|---|']
        lines += [f'| {k} | {x.tests} | {round(x.median_avgR, 3)} | {int(x.median_signals)} |' for k, x in m.iterrows()]
    open(os.path.join(OUT, 'support.md'), 'w').write('\n'.join(lines))
    print('\n'.join(lines)); print('\nWritten: research/out/support.md')


BEST = dict(gain=0.10, gain_max=0.50, per_stock=1, start='09:30', last_entry='10:30')


def final(a):
    """Stress-test the best rule set from the grid: slippage, brokers, risk sizes, drawdown, months, entry times.
    Use --from/--to to test a period the grid never saw (e.g. 2025 after `download --years 2`)."""
    os.makedirs(OUT, exist_ok=True)
    have, fl = load_cands()
    if a.date_from:
        have = have[have.date >= a.date_from]
    if a.date_to:
        have = have[have.date <= a.date_to]
    print(f'testing {have.date.min()} to {have.date.max()}: {len(have)} stock-days', flush=True)
    fr = frames(have, fl, P)
    def dd_streak(lg):
        if lg.empty:
            return 0, 0
        eq = np.r_[1480.0, lg.equity.values]
        dd = (eq / np.maximum.accumulate(eq) - 1).min() * 100
        st = mx = 0
        for v in lg.pnl.values:
            st = st + 1 if v < 0 else 0; mx = max(mx, st)
        return round(dd, 1), mx
    lines = [f'# Best rules, stress test ({have.date.min()} to {have.date.max()}, {len(have)} gapper stock-days)', '',
             'Rules: up 10-50%, price $2-20, float under 20M, RVOL 5x+, top 3 gainer, first pullback only, entries 9:30-10:30 ET '
             '(10:30-11:30pm Singapore in winter), MACD above signal, buy 2c over the pullback high, stop under the pullback low, 2R target, 3-minute time stop.', '',
             '## Slippage and broker', '', '| Slippage each way | Broker | Signals | Win % | Avg R | 1st half | 2nd half | Without best 5 | Taken | P&L US$ | End US$ | Worst drawdown % | Longest losing streak |',
             '|---|---|---|---|---|---|---|---|---|---|---|---|---|']
    keep = None
    for slip, cap in ((0.0, False), (0.002, False), (0.005, False), (0.01, False), (0.002, True), (0.005, True)):
        tr = run(have, fl, fr, slip=slip, cap_target=cap, **BEST)
        if slip == 0.002 and not cap:
            keep = tr
        for fee in ('IBKR Lite', 'IBKR Pro'):
            s = stats(tr, fee); lg = portfolio(tr, fee=fee); dd, ms = dd_streak(lg)
            lines.append(f"| {slip * 100:.1f}%{' + winners capped at 2R' if cap else ''} | {fee} | {s.get('signals')} | {s.get('win')} | {s.get('avgR')} | {s.get('avgR_1st_half')} | {s.get('avgR_2nd_half')} | {s.get('avgR_no_top5')} | {s.get('taken')} | {s.get('pnl_usd')} | {s.get('end_usd')} | {dd} | {ms} |")
    tr = keep
    if tr is None or tr.empty:
        open(os.path.join(OUT, 'final.md'), 'w').write('\n'.join(lines + ['', 'No signals.'])); return
    lines += ['', '## Risk per trade (0.2% slippage, IBKR Lite)', '', '| Risk | End US$ | Worst drawdown % |', '|---|---|---|']
    for rp in (0.01, 0.02, 0.03):
        lg = portfolio(tr, risk_pct=rp); dd, _ = dd_streak(lg)
        lines.append(f'| {rp * 100:.0f}% | {round(lg.equity.iat[-1])} | {dd} |')
    lg = portfolio(tr)
    lg['month'] = lg.day.str[:7]
    lines += ['', '## By month (2% risk, IBKR Lite, 0.2% slippage)', '', '| Month | Trades | Win % | Avg R | P&L US$ |', '|---|---|---|---|---|']
    for m, g in lg.groupby('month'):
        lines.append(f'| {m} | {len(g)} | {round((g.R > 0).mean() * 100)} | {round(g.R.mean(), 2)} | {round(g.pnl.sum())} |')
    t = pd.to_datetime(tr.t_in).dt.strftime('%H:%M')
    buckets = pd.cut(t.map(lambda s: int(s[:2]) * 60 + int(s[3:])), [570, 575, 585, 600, 615, 631],
                     right=False, labels=['9:30-9:35', '9:35-9:45', '9:45-10:00', '10:00-10:15', '10:15-10:30'])
    lines += ['', '## By entry time (New York)', '', '| Entry | Signals | Win % | Avg R |', '|---|---|---|---|']
    for b, g in tr.groupby(buckets, observed=True):
        lines.append(f'| {b} | {len(g)} | {round((g.R > 0).mean() * 100)} | {round(g.R.mean(), 3)} |')
    pb = pd.cut(tr.entry, [0, 5, 10, 20.01], labels=['$2-5', '$5-10', '$10-20'])
    gb = pd.cut(tr.gain_at_setup, [0, 0.2, 0.3, 0.5001], labels=['10-20%', '20-30%', '30-50%'])
    for name, key in (('price', pb), ('gain at setup', gb)):
        lines += ['', f'## By {name}', '', f'| {name} | Signals | Win % | Avg R |', '|---|---|---|---|']
        for b, g in tr.groupby(key, observed=True):
            lines.append(f'| {b} | {len(g)} | {round((g.R > 0).mean() * 100)} | {round(g.R.mean(), 3)} |')
    lines += ['', '## By exit', '', '| Exit | Trades | Avg R |', '|---|---|---|']
    for w, g in tr.groupby('why'):
        lines.append(f'| {w} | {len(g)} | {round(g.R.mean(), 2)} |')
    lines += ['', f'Median stop distance: {tr.stop_pct.median():.1f}% of entry. Median shares at 2% risk: {int(lg.shares.median())}.']
    tr.to_csv(os.path.join(OUT, 'trades_final.csv'), index=False)
    open(os.path.join(OUT, 'final.md'), 'w').write('\n'.join(lines))
    print('\n'.join(lines))
    print('\nWritten: research/out/final.md and research/out/trades_final.csv')


# ---------------------------------------------------------------- Steven Dux ideas
_DAILY = {}


def _daily_groups(tickers):
    """Daily bars per ticker (dates as Timestamps), loaded once."""
    need = [t for t in tickers if t not in _DAILY]
    if need:
        if '_all' not in _DAILY:
            _DAILY['_all'] = load_daily()
        d = _DAILY['_all']
        d = d[d.ticker.isin(need)].copy()
        d['dt'] = pd.to_datetime(d.date)
        for t, g in d.groupby('ticker'):
            _DAILY[t] = g.reset_index(drop=True)
        for t in need:
            _DAILY.setdefault(t, None)
    return _DAILY


def dux_context(tr):
    """Per trade, from daily bars known before the trade day:
    overhead = a heavy-volume day (2x+ its 50-day average) in the past year traded between entry and the 2R target;
    run_day  = 1 if yesterday was not up 20%+, 2 if yesterday was but the day before was not, 3 for day 3 or later;
    spikes   = failed spikes in the past year (high 30%+ over the previous close, close no more than 10% up)."""
    if tr.empty:
        return tr
    g = _daily_groups(sorted(tr.ticker.unique()))
    over, run, spk = [], [], []
    for x in tr.itertuples():
        d = g.get(x.ticker)
        day = pd.Timestamp(x.day)
        if d is None:
            over.append(None); run.append(None); spk.append(None); continue
        pr = d[(d.dt < day) & (d.dt >= day - pd.Timedelta(days=365))]
        if pr.empty:
            over.append(None); run.append(None); spk.append(None); continue
        tgt = x.entry + 2 * x.risk_ps
        heavy = (pr.v >= 2 * pr.av50).fillna(False)
        over.append(bool((heavy & (pr.h > x.entry) & (pr.l < tgt)).any()))
        r = (pr.c / pr.pc - 1).values
        r1 = r[-1] if len(r) else 0
        r2 = r[-2] if len(r) > 1 else 0
        run.append(1 if not r1 >= 0.2 else (2 if not r2 >= 0.2 else 3))
        spk.append(int(((pr.h >= 1.3 * pr.pc) & (pr.c <= 1.1 * pr.pc)).sum()))
    tr = tr.copy()
    tr['overhead'], tr['run_day'], tr['spikes'] = over, run, spk
    return tr


def sectors(tickers):
    """Sector and industry from Yahoo (today's classification), cached in data/sectors.json."""
    f = os.path.join(DATA, 'sectors.json')
    sc = json.load(open(f)) if os.path.exists(f) else {}
    todo = [t for t in tickers if t not in sc]
    if todo:
        try:
            import yfinance as yf
        except ImportError:
            print('pip install yfinance to test sectors; skipping'); return sc
        print(f'looking up sectors for {len(todo)} tickers (one-off, a few minutes)', flush=True)
        for n, t in enumerate(todo):
            try:
                i = yf.Ticker(t).get_info()
                sc[t] = [i.get('sector'), i.get('industry')]
            except Exception:
                sc[t] = [None, None]
            if n % 50 == 0:
                json.dump(sc, open(f, 'w'))
        json.dump(sc, open(f, 'w'))
    return sc


def drop_after_losses(tr, n):
    """Dux's ticker rule: after n losing trades in a ticker (on any days), stop trading it."""
    if tr.empty:
        return tr
    tr = tr.sort_values('t_in')
    losses, keep = {}, []
    for x in tr.itertuples():
        c = losses.get(x.ticker, 0)
        keep.append(c < n)
        if c < n and x.R < 0:
            losses[x.ticker] = c + 1
    return tr[np.array(keep)]


def _dd(lg, start=1480.0):
    if lg.empty:
        return 0.0
    eq = np.r_[start, lg.equity.values]
    return round((eq / np.maximum.accumulate(eq) - 1).min() * 100, 1)


def _part(tr):
    if tr.empty:
        return dict(n=0, win=None, avgR=None, pnl=0, dd=0.0)
    lg = portfolio(tr)
    return dict(n=len(tr), win=round((tr.R > 0).mean() * 100), avgR=round(tr.R.mean(), 3),
                pnl=round(lg.pnl.sum()) if len(lg) else 0, dd=_dd(lg))


def dux(a):
    """Steven Dux's ideas applied to the day-trading rules, one change at a time, then the best combinations.
    Every change is chosen on the older half of the data (train) and judged on the newer half (test)."""
    os.makedirs(OUT, exist_ok=True)
    have, fl = load_cands()
    if a.date_from:
        have = have[have.date >= a.date_from]
    if a.date_to:
        have = have[have.date <= a.date_to]
    dates = sorted(have.date.unique())
    split = a.split or dates[len(dates) // 2]
    print(f'train: {dates[0]} to before {split}; test: {split} to {dates[-1]}', flush=True)
    fr = frames(have, fl, dict(P, flat='16:00'))
    base_kw = dict(BEST, flat='11:00')
    sc = {}
    runs = {}

    def get(kw):
        key = tuple(sorted(kw.items()))
        if key not in runs:
            tr = run(have, fl, fr, **kw)
            if not tr.empty:
                tr = dux_context(tr)
                if 'sector' not in tr:
                    tr['sector'] = [tuple(sc.get(t, [None, None])) for t in tr.ticker]
            runs[key] = tr
        return runs[key]

    base = get(base_kw)
    if not base.empty and not a.no_sectors:
        sc.update(sectors(sorted(base.ticker.unique())))
        base['sector'] = [tuple(sc.get(t, [None, None])) for t in base.ticker]

    def is_bio_energy(s):
        sec, ind = s if isinstance(s, tuple) else (None, None)
        return sec == 'Energy' or (ind or '').startswith('Biotechnology') or 'Drug Manufacturers' in (ind or '')

    # family -> [(name, engine changes, filter)]
    V = {
        'timing': [('Wait 15 min: 9:45-10:30', dict(start='09:45'), None),
                   ('Start 10:00: 10:00-10:30', dict(start='10:00'), None),
                   ('Dux window: 10:15-11:00', dict(start='10:15', last_entry='11:00', flat='11:30'), None),
                   ('Longer: 9:30-11:00', dict(last_entry='11:00', flat='11:30'), None)],
        'price': [('Price $3+', dict(pmin=3.0), None), ('Price $5+', dict(pmin=5.0), None)],
        'float': [('Float 1M+', dict(fmin=1e6), None), ('Float 3M+', dict(fmin=3e6), None),
                  ('Float under 10M', dict(max_float=10e6), None), ('Float up to 50M', dict(max_float=50e6), None)],
        'rotations': [('Rotations 5 or less', dict(rot_max=5), None), ('Rotations 15 or less', dict(rot_max=15), None),
                      ('Rotations 1+', dict(rot_min=1), None), ('Rotations 1-5', dict(rot_min=1, rot_max=5), None)],
        'overhead': [('No heavy-volume zone overhead', {}, lambda t: t[t.overhead == False])],
        'run day': [('Day 1 of the run only', {}, lambda t: t[t.run_day == 1]),
                    ('Day 2 of the run only', {}, lambda t: t[t.run_day == 2]),
                    ('Skip day 3+ of a run', {}, lambda t: t[t.run_day != 3])],
        'failed spikes': [('Skip 3+ failed spikes in a year', {}, lambda t: t[t.spikes.fillna(0) < 3]),
                          ('Skip any failed spike in a year', {}, lambda t: t[t.spikes.fillna(0) == 0])],
        'ticker strikes': [('Drop a ticker after 3 losses', {}, lambda t: drop_after_losses(t, 3)),
                           ('Drop a ticker after 2 losses', {}, lambda t: drop_after_losses(t, 2))],
        'exit': [('Half at 1R, rest at 2R', dict(partial=(1.0, 2.0)), None), ('Half at 1R, rest at 3R', dict(partial=(1.0, 3.0)), None),
                 ('Target 1.5R', dict(R=1.5), None), ('Target 3R', dict(R=3.0), None)],
    }
    if sc:
        V['sector'] = [('Skip biotech, drugs and energy', {}, lambda t: t[~t.sector.map(is_bio_energy)])]

    def evaluate(kw, filters):
        tr = get(dict(base_kw, **kw))
        for f in filters:
            if not tr.empty:
                tr = f(tr)
        return tr

    def row(name, fam, tr):
        tn, ts = tr[tr.day < split] if len(tr) else tr, tr[tr.day >= split] if len(tr) else tr
        A, B, C = _part(tr), _part(tn), _part(ts)
        return dict(test=name, family=fam, trades=A['n'], win=A['win'], avgR=A['avgR'], pnl=A['pnl'], dd=A['dd'],
                    train_n=B['n'], train_avgR=B['avgR'], test_n=C['n'], test_avgR=C['avgR'], test_pnl=C['pnl'], test_dd=C['dd'])

    rows = [row('Current rules (baseline)', 'baseline', base)]
    b = rows[0]
    print('baseline', b, flush=True)
    best = {}
    for fam, vs in V.items():
        for name, kw, f in vs:
            r = row(name, fam, evaluate(kw, [f] if f else []))
            rows.append(r)
            print(name, r, flush=True)
            ok = (r['train_n'] >= max(20, 0.3 * (b['train_n'] or 0)) and r['train_avgR'] is not None
                  and b['train_avgR'] is not None and r['train_avgR'] > b['train_avgR'] + 0.02)
            if ok and (fam not in best or r['train_avgR'] > best[fam][3]):
                best[fam] = (name, kw, f, r['train_avgR'])
    aft = row('Second window: 15:00-15:30 (separate setup)', 'afternoon',
              evaluate(dict(start='15:00', last_entry='15:30', flat='15:55'), []))
    rows.append(aft)
    single = pd.DataFrame(rows)

    # every combination of the best change from each family that helped on train
    fams = list(best)
    combos = []
    for k in range(1, len(fams) + 1):
        for sub in itertools.combinations(fams, k):
            kw, fs, names = {}, [], []
            for fam in sub:
                name, kw1, f, _ = best[fam]
                kw.update(kw1); names.append(name)
                if f:
                    fs.append(f)
            r = row(' + '.join(names), f'{k} change' + ('s' if k > 1 else ''), evaluate(kw, fs))
            combos.append(r)
    cb = pd.DataFrame(combos)
    single.to_csv(os.path.join(OUT, 'dux_single.csv'), index=False)
    if len(cb):
        cb.to_csv(os.path.join(OUT, 'dux_combos.csv'), index=False)

    cols = ['test', 'trades', 'win', 'avgR', 'train_n', 'train_avgR', 'test_n', 'test_avgR', 'test_pnl', 'test_dd', 'pnl', 'dd']
    hdr = ['Test', 'Trades', 'Win %', 'Avg R', 'Train trades', 'Train avg R', 'Test trades', 'Test avg R', 'Test P&L US$', 'Test drawdown %', 'All P&L US$', 'All drawdown %']

    def table(df):
        out = ['| ' + ' | '.join(hdr) + ' |', '|' + '---|' * len(hdr)]
        for x in df[cols].itertuples(index=False):
            out.append('| ' + ' | '.join('-' if (v is None or (isinstance(v, float) and np.isnan(v))) else str(v) for v in x) + ' |')
        return out

    L = [f'# Steven Dux ideas on the day-trading rules ({dates[0]} to {dates[-1]}, {len(have)} gapper stock-days)', '',
         'Baseline: up 10-50%, price $2-20, float under 20M, RVOL 5x+, top 3 gainer, first pullback only, entries 9:30-10:30 ET, '
         'MACD above signal, buy 2c over the pullback high, stop under the pullback low, 2R target, 3-minute time stop. '
         'US$1,480 start, 2% risk, IBKR Lite, 0.2% slippage.', '',
         f'Train = before {split} (choose rules here). Test = {split} onwards (judge them here). '
         'A change counts as helping only if it beats the baseline on train by 0.02R+ and keeps 30%+ of the trades. '
         'Treat any line with fewer than 100 trades as unproven.', '']
    for fam in ['baseline'] + list(V) + ['afternoon']:
        part = single[single.family == fam]
        if fam != 'baseline':
            part = pd.concat([single[single.family == 'baseline'], part])
        L += [f'## {fam.capitalize()}', ''] + table(part) + ['']
    if len(cb):
        top = cb[cb.train_n >= max(20, 0.3 * (b['train_n'] or 0))].sort_values('train_avgR', ascending=False).head(15)
        L += ['## Best combinations, ranked on train only', '',
              f'{len(cb)} combinations of the changes that helped on train: ' + ', '.join(best[f][0] for f in fams) + '.', ''] + table(pd.concat([single.iloc[[0]], top])) + ['']
        pick = top.iloc[0] if len(top) else None
        if pick is not None:
            better = pick.test_avgR is not None and b['test_avgR'] is not None and pick.test_avgR > b['test_avgR'] and pick.test_n >= 30
            L += ['## Verdict', '',
                  f"Best on train: {pick.test}. On test it made {pick.test_avgR}R a trade over {pick.test_n} trades, "
                  f"against {b['test_avgR']}R over {b['test_n']} for the current rules.",
                  ('It held up on data it was not chosen on.' if better else 'It did not beat the current rules on the test half, so keep the current rules.'),
                  ('' if (pick.test_n or 0) >= 100 else 'Fewer than 100 test trades: treat the result as unproven.')]
    else:
        L += ['## Verdict', '', 'No single Dux change beat the current rules on the train half, so there was nothing to combine. Keep the current rules.']

    # how the baseline trades split by each Dux measure (no tuning, just a look)
    if not base.empty:
        bb = base.copy()
        bb['rotations'] = pd.cut(bb.rot, [0, 1, 3, 5, 15, 1e9], labels=['under 1', '1-3', '3-5', '5-15', 'over 15'])
        bb['float band'] = pd.cut(bb.float, [0, 1e6, 3e6, 10e6, 20e6], labels=['under 1M', '1-3M', '3-10M', '10-20M'])
        bb['price band'] = pd.cut(bb.entry, [0, 3, 5, 10, 20.01], labels=['$2-3', '$3-5', '$5-10', '$10-20'])
        bb['season'] = np.where(bb.day.str[5:7].isin(['11', '12', '01', '02']), 'Nov-Feb', 'Mar-Oct')
        bb['overhead zone'] = bb.overhead.map({True: 'yes', False: 'no'})
        bb['failed spikes'] = pd.cut(bb.spikes, [-1, 0, 2, 1e9], labels=['0', '1-2', '3+'])
        for col in ['rotations', 'float band', 'price band', 'run_day', 'overhead zone', 'failed spikes', 'season']:
            L += ['', f'## Baseline trades by {col}', '', f'| {col} | Trades | Win % | Avg R |', '|---|---|---|---|']
            for k, g in bb.groupby(col, observed=True):
                L.append(f'| {k} | {len(g)} | {round((g.R > 0).mean() * 100)} | {round(g.R.mean(), 3)} |')
    L += ['', 'Notes: floats and sectors are today\'s figures applied to past dates. The overhead and failed-spike checks only see as far back as the daily files go '
          '(the first months of the period have a shorter look-back). Eight families and dozens of combinations will throw up some lucky winners, '
          'which is why only the test half counts.']
    open(os.path.join(OUT, 'dux.md'), 'w').write('\n'.join(L))
    print('\n'.join(L))
    print('\nWritten: research/out/dux.md, dux_single.csv and dux_combos.csv')


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    d = sub.add_parser('download')
    d.add_argument('--years', type=float, default=1.0)
    d.add_argument('--per-day', type=int, default=0, help='0 = every gapper (no hindsight, default); N = only the top N by day high (biased)')
    d.add_argument('--min-vol', type=float, default=0.25, help='full-day volume at least this x the 50-day average')
    d.add_argument('--per-min', type=float, default=5, help='requests a minute (5 on the free plan)')
    nw = sub.add_parser('news')
    nw.add_argument('--per-min', type=float, default=5)
    sub.add_parser('test')
    sub.add_parser('grid')
    sub.add_parser('support')
    fi = sub.add_parser('final')
    fi.add_argument('--from', dest='date_from', help='first date, e.g. 2025-01-01')
    fi.add_argument('--to', dest='date_to', help='last date, e.g. 2025-12-24')
    dx = sub.add_parser('dux')
    dx.add_argument('--from', dest='date_from', help='first date, e.g. 2025-01-01')
    dx.add_argument('--to', dest='date_to', help='last date')
    dx.add_argument('--split', help='first date of the test half (default: the middle date)')
    dx.add_argument('--no-sectors', action='store_true', help='skip the Yahoo sector lookup')
    a = ap.parse_args()
    {'download': download, 'news': news_dl, 'test': test, 'grid': grid, 'final': final, 'support': support, 'dux': dux}[a.cmd](a)
