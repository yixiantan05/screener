"""
Hybrid A backtest on 5-minute bars: Martin Luk's pullback to the 21 EMA, with Ross Cameron-style relative
volume and an early-session entry, then held like Luk (trail with the daily 9 or 21 EMA).

Data: Massive (formerly Polygon.io). Uses the whole-market daily files already in research/data/daily/
(from day_backtest.py) and downloads 5-minute bars only for the stock-days in research/hybrid_candidates.csv
(stocks that touched their 21 EMA in the first two hours with heavy volume, Jan 2025 to Dec 2026, picked from
hourly data). The download is resumable: stop and restart any time.

    python research/hybrid_backtest.py download --per-min 5 --min-liq 100     # longs, $100M+ names first (~19 h)
    python research/hybrid_backtest.py download --side short --core           # shorts, core market-down days (~18 h)
    python research/hybrid_backtest.py test                                   # longs  -> research/out/hybrid.md
    python research/hybrid_backtest.py test-short                             # shorts -> research/out/shorts.md
    Both tests use whatever is downloaded so far. Send the .md files back to Claude.

Shorts (from research/short_candidates.csv, Jan 2025 to Dec 2026, days when QQQ or IWM was in a downtrend):
- S1 gap-down fade: opens 4%+ below the previous close, bounces, then breaks the previous bar's low -> short.
- S2 bounce into the 50 EMA: the day before closed below the 50 EMA, today trades up to within 1% of it,
  then breaks the previous bar's low -> short.
- Stop 1c above the day's high before the entry bar (an entry bar that reaches it counts as a full stop).
- Filters tested: QQQ and/or IWM downtrend, the stock's own downtrend (close < 50 EMA < 150 EMA, 50 falling),
  QQQ not more than 3% below its 21 EMA ("not stretched"), stop cap, relative volume, entry by 11:30.
- Exits: cover at the close, 2R target (else at the close), or cover on a daily close above the 9 / 21 EMA.

Rules (Hybrid A, as found on hourly bars):
- Day before: close above the 21 EMA, 20-day average dollar volume >= $20M (also tested $50M, $100M).
- Market (option): QQQ close > 21 EMA > 50 EMA the day before.
- Today: price touches the 21 EMA (within 1% above it, or below) -> after that bar, the first bar that trades
  above the previous bar's high is the entry, bought 1c above that high (or at the open if it gaps over).
- Timeframes for that trigger: 5, 15 and 60 minutes. Entry only up to 11:30 New York time (option: any time).
- Relative volume at entry: volume so far today / (20-day average volume x minutes elapsed / 390) >= 2
  (also 0, 1.5, 3).
- Stop: 1c under the day's low before the entry bar. Skipped if wider than the stop cap (2, 3 or 5%).
  If the entry bar itself trades down to the stop, it counts as a full stop.
- Exit: daily close below the 9 EMA (or 21 EMA) -> sell at that close; stop hit -> sell at the stop
  (or the open if it gaps below); 20 trading days max. 'eod' = sell at the entry day's close (day trade).
- Costs: 0.05% slippage each way.
"""
import argparse, json, os, sys, time, glob, itertools
import numpy as np, pandas as pd

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, 'data')
OUT = os.path.join(ROOT, 'out')
API = 'https://api.polygon.io'
M5 = os.path.join(DATA, 'm5')
SLIP = 0.0005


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
                print(f'skipped (not in plan): {path}', flush=True)
                return {}
            r.raise_for_status()
            return r.json()
        raise RuntimeError('too many retries: ' + path)


def candidates(side='long'):
    if side == 'short':
        c = pd.read_csv(os.path.join(ROOT, 'short_candidates.csv'))
        return c.sort_values(['priority', 'dv20m'], ascending=[True, False]).reset_index(drop=True)
    c = pd.read_csv(os.path.join(ROOT, 'hybrid_candidates.csv'))
    return c.sort_values('dv20m', ascending=False).reset_index(drop=True)   # most liquid first


def download(a):
    key = os.environ.get('MASSIVE_KEY') or os.environ.get('POLYGON_KEY')
    if not key:
        sys.exit('MASSIVE_KEY is not set in this Codespace.')
    os.makedirs(M5, exist_ok=True)
    c = candidates(a.side)
    if a.min_liq:
        c = c[c.dv20m >= a.min_liq]
    if a.side == 'short' and a.core:
        c = c[c.priority == 0]
    c = c.drop_duplicates(['ticker', 'date'])
    todo = [r for r in c.itertuples() if not os.path.exists(os.path.join(M5, f'{r.ticker}_{r.date}.json'))]
    print(f'{len(c)} stock-days in the list, {len(todo)} still to download. '
          f'At {a.per_min} requests a minute that is about {len(todo) / a.per_min / 60:.1f} hours.', flush=True)
    cl = Client(key, a.per_min)
    for n, r in enumerate(todo):
        j = cl.get(f'/v2/aggs/ticker/{r.ticker}/range/5/minute/{r.date}/{r.date}', adjusted='true', sort='asc', limit=50000)
        json.dump(j.get('results') or [], open(os.path.join(M5, f'{r.ticker}_{r.date}.json'), 'w'))
        if n % 50 == 0:
            print(f'5-minute bars {n + 1}/{len(todo)}  ({r.ticker} {r.date}, ${r.dv20m}M a day)', flush=True)
    print('download complete')


# ---------------------------------------------------------------- daily data

def load_daily():
    files = sorted(glob.glob(os.path.join(DATA, 'daily', '*.json')))
    rows = []
    for f in files:
        day = os.path.basename(f)[:-5]
        for x in json.load(open(f)):
            rows.append((x['T'], day, x['o'], x['h'], x['l'], x['c'], x['v']))
    d = pd.DataFrame(rows, columns=['ticker', 'date', 'o', 'h', 'l', 'c', 'v'])
    d['date'] = pd.to_datetime(d.date)
    return d.sort_values(['ticker', 'date'])


def daily_tables(tickers):
    d = load_daily()
    out = {}
    for t, g in d[d.ticker.isin(set(tickers) | {'QQQ'})].groupby('ticker'):
        g = g.set_index('date')
        g['e9'] = g.c.ewm(span=9, adjust=False).mean()
        g['e21'] = g.c.ewm(span=21, adjust=False).mean()
        g['e50'] = g.c.ewm(span=50, adjust=False).mean()
        g['v20'] = g.v.rolling(20).mean().shift(1)
        g['dv20'] = (g.c * g.v).rolling(20).mean().shift(1)
        out[t] = g
    return out


# ---------------------------------------------------------------- backtest

def bars5(t, day):
    f = os.path.join(M5, f'{t}_{day}.json')
    if not os.path.exists(f):
        return None
    j = json.load(open(f))
    if not j:
        return None
    b = pd.DataFrame(j)
    b.index = pd.to_datetime(b.t, unit='ms', utc=True).dt.tz_convert('America/New_York')
    b = b.between_time('09:30', '15:55')
    return b.rename(columns=dict(o='open', h='high', l='low', c='close', v='volume'))[['open', 'high', 'low', 'close', 'volume']]


def resample(b, tf):
    if tf == 5:
        return b
    r = b.resample(f'{tf}min', origin='start_day', offset='30min')
    x = pd.DataFrame(dict(open=r.open.first(), high=r.high.max(), low=r.low.min(), close=r.close.last(), volume=r.volume.sum()))
    return x.dropna()


def one(t, day, D, tf, tol=0.01):
    """Entry for one stock-day on timeframe tf. Returns dict or None."""
    g = D.get(t)
    if g is None:
        return None
    ts = pd.Timestamp(day)
    if ts not in g.index:
        return None
    i = g.index.get_loc(ts)
    if i < 30:
        return None
    p = g.iloc[i - 1]
    S = p.e21
    if not (p.c > S):
        return None
    b5 = bars5(t, day)
    if b5 is None or len(b5) < 6:
        return None
    b = resample(b5, tf)
    touch = None
    for k in range(len(b)):
        if b.low.iat[k] <= S * (1 + tol):
            touch = k
            break
    if touch is None:
        return None
    for j in range(touch + 1, len(b)):
        trig = b.high.iat[j - 1]
        if b.high.iat[j] > trig:
            entry = max(b.open.iat[j], trig + 0.01)
            stop = b.low.iloc[:j].min() - 0.01
            stp = (entry - stop) / entry
            if stp <= 0.002:
                return None
            t_entry = b.index[j]
            mins = (t_entry - t_entry.normalize() - pd.Timedelta(hours=9, minutes=30)).total_seconds() / 60 + tf
            cumv = b5.volume[b5.index < t_entry + pd.Timedelta(minutes=tf)].sum()
            rvol = cumv / (p.v20 * min(mins, 390) / 390) if p.v20 > 0 else np.nan
            entry_bar_hits_stop = b.low.iat[j] <= stop
            # rest of the entry day on 5-minute bars, after the entry bar
            after = b5[b5.index >= t_entry + pd.Timedelta(minutes=tf)]
            return dict(ticker=t, date=day, tf=tf, time=t_entry.strftime('%H:%M'), entry=entry, stop=stop, stop_pct=stp,
                        rvol=rvol, dv20=p.dv20, qqq=qqq_ok(D, i_date=ts), entry_bar_stop=bool(entry_bar_hits_stop),
                        _after=after, _i=i)
    return None


def qqq_ok(D, i_date):
    q = D.get('QQQ')
    if q is None or i_date not in q.index:
        return np.nan
    k = q.index.get_loc(i_date)
    x = q.iloc[k - 1]
    return bool(x.c > x.e21 > x.e50)


def manage(e, g, mode, maxhold=20):
    entry, stop = e['entry'], e['stop']
    risk = entry - stop
    if e['entry_bar_stop']:
        return -1.0, 0
    for r in e['_after'].itertuples():
        if r.low <= stop:
            return (min(r.open, stop) - entry) / risk, 0
    i = e['_i']
    close0 = g.c.iat[i]
    if mode == 'eod':
        return (close0 - entry) / risk, 0
    ema = g['e9'] if mode == 'e9' else g['e21']
    if close0 < ema.iat[i]:
        return (close0 - entry) / risk, 0
    for k in range(i + 1, min(i + 1 + maxhold, len(g))):
        if g.l.iat[k] <= stop:
            return (min(g.o.iat[k], stop) - entry) / risk, k - i
        if g.c.iat[k] < ema.iat[k] or k - i >= maxhold:
            return (g.c.iat[k] - entry) / risk, k - i
    return (g.c.iat[min(i + maxhold, len(g) - 1)] - entry) / risk, -1


def portfolio(t, risk=0.01, cap=0.25, max_day=3):
    t = t.sort_values(['date', 'time'])
    eq, open_, curve = 1.0, [], []
    days = sorted(t.date.unique())
    allday = pd.bdate_range(days[0], pd.Timestamp(days[-1]) + pd.Timedelta(days=40))
    pos = {d.strftime('%Y-%m-%d'): n for n, d in enumerate(allday)}
    by = dict(tuple(t.groupby('date')))
    for n, d in enumerate(allday):
        ds = d.strftime('%Y-%m-%d')
        keep = []
        for x in open_:
            if x[0] <= n:
                eq += x[3]
            else:
                keep.append(x)
        open_ = keep
        for r in (list(by[ds].itertuples())[:max_day] if ds in by else []):
            if any(o[1] == r.ticker for o in open_):
                continue
            val = min(risk * eq / r.stop_pct, cap * eq)
            if sum(o[2] for o in open_) + val > eq:
                continue
            pnl = val * r.stop_pct * r.R
            if r.days <= 0:
                eq += pnl
            else:
                open_.append((n + r.days, r.ticker, val, pnl))
        curve.append(eq)
    for x in open_:
        eq += x[3]
    s = pd.Series(curve)
    yrs = max((pd.Timestamp(days[-1]) - pd.Timestamp(days[0])).days / 365.25, 0.1)
    return round((eq ** (1 / yrs) - 1) * 100, 1), round((s / s.cummax() - 1).min() * 100, 1)


def test(a):
    os.makedirs(OUT, exist_ok=True)
    c = candidates()
    have = [r for r in c.itertuples() if os.path.exists(os.path.join(M5, f'{r.ticker}_{r.date}.json'))]
    print(f'{len(have)} of {len(c)} stock-days downloaded', flush=True)
    D = daily_tables({r.ticker for r in have})
    if 'QQQ' not in D:
        print('warning: QQQ is not in the daily files, so the market filter cannot be tested', flush=True)
    rows = []
    for n, r in enumerate(have):
        for tf in (5, 15, 60):
            e = one(r.ticker, r.date, D, tf)
            if not e:
                continue
            g = D[r.ticker]
            base = {k: v for k, v in e.items() if not k.startswith('_')}
            for mode in ('eod', 'e9', 'e21'):
                R, days = manage(e, g, mode)
                R -= 2 * SLIP / e['stop_pct']
                rows.append(dict(base, exit=mode, R=R, days=days))
        if n % 500 == 0:
            print(f'tested {n}/{len(have)}', flush=True)
    T = pd.DataFrame(rows)
    T.to_csv(os.path.join(OUT, 'hybrid_trades.csv'), index=False)
    T['year'] = T.date.str[:4]
    T['early'] = T.time <= '11:30'
    grid = []
    for tf, rv, early, cap, liq, mkt, ex in itertools.product((5, 15, 60), (0, 1.5, 2, 3), (True, False), (0.02, 0.03, 0.05),
                                                              (20e6, 50e6, 100e6), (True, False), ('eod', 'e9', 'e21')):
        m = (T.tf == tf) & (T.exit == ex) & (T.rvol >= rv) & (T.stop_pct <= cap) & (T.dv20 >= liq)
        if early:
            m &= T.early
        if mkt:
            m &= (T.qqq == True)
        x = T[m]
        if len(x) < 20:
            continue
        yrs = {y: round(x[x.year == y].R.mean(), 3) for y in ('2025', '2026')}
        cagr, dd = portfolio(x, risk=0.01)
        grid.append(dict(tf=tf, rvol=rv, early=early, cap=cap, liq=int(liq / 1e6), qqq=mkt, exit=ex, n=len(x),
                         win=round((x.R > 0).mean() * 100), avgR=round(x.R.mean(), 3), R2025=yrs['2025'], R2026=yrs['2026'],
                         cagr_1pct=cagr, maxdd=dd))
    G = pd.DataFrame(grid)
    G.to_csv(os.path.join(OUT, 'hybrid_grid.csv'), index=False)
    hyb = G[(G.rvol == 2) & G.early & (G.cap == 0.05) & (G.exit == 'e9')].sort_values(['qqq', 'liq', 'tf'])
    rob = G[(G.R2025 > 0) & (G.R2026 > 0)].sort_values('avgR', ascending=False).head(25)
    day = G[G.exit == 'eod'].sort_values('avgR', ascending=False).head(10)
    with open(os.path.join(OUT, 'hybrid.md'), 'w') as f:
        f.write(f'# Hybrid A on 5-minute data\n\n{len(have)} of {len(c)} candidate stock-days downloaded; '
                f'{T[T.exit == "e9"].shape[0]} entries across the three timeframes.\n\n')
        f.write('## Hybrid A as found on hourly bars (RVOL 2x, by 11:30, stop cap 5%, 9 EMA exit), with and without the QQQ filter\n\n')
        f.write(hyb.to_markdown(index=False) + '\n\n')
        f.write('## Best 25 combinations that made money in both 2025 and 2026\n\n' + rob.to_markdown(index=False) + '\n\n')
        f.write('## Best 10 pure day-trade versions (sell by the close)\n\n' + day.to_markdown(index=False) + '\n\n')
        f.write(f'## All {len(G)} combinations: median avg R by setting\n\n')
        for k in ('tf', 'rvol', 'early', 'cap', 'liq', 'qqq', 'exit'):
            f.write(f'- {k}: ' + ', '.join(f'{i} -> {v:+.3f}' for i, v in G.groupby(k).avgR.median().items()) + '\n')
    print(open(os.path.join(OUT, 'hybrid.md')).read())


# ---------------------------------------------------------------- shorts

def one_short(r, D, tf, tol=0.01):
    g = D.get(r.ticker)
    if g is None:
        return None
    ts = pd.Timestamp(r.date)
    if ts not in g.index:
        return None
    i = g.index.get_loc(ts)
    if i < 25:
        return None
    p = g.iloc[i - 1]
    b5 = bars5(r.ticker, r.date)
    if b5 is None or len(b5) < 6:
        return None
    b = resample(b5, tf)
    touch = None
    for k in range(len(b)):
        if r.kind == 'gapdown':
            if k >= 1 and b.high.iat[k] > b.low.iloc[:k].min():
                touch = k
                break
        elif b.high.iat[k] >= r.level * (1 - tol):
            touch = k
            break
    if touch is None:
        return None
    for j in range(touch + 1, len(b)):
        trig = b.low.iat[j - 1]
        if b.low.iat[j] < trig:
            entry = min(b.open.iat[j], trig - 0.01)
            stop = b.high.iloc[:j].max() + 0.01
            stp = (stop - entry) / entry
            if stp <= 0.002:
                return None
            t_entry = b.index[j]
            mins = (t_entry - t_entry.normalize() - pd.Timedelta(hours=9, minutes=30)).total_seconds() / 60 + tf
            cumv = b5.volume[b5.index < t_entry + pd.Timedelta(minutes=tf)].sum()
            rvol = cumv / (p.v20 * min(mins, 390) / 390) if p.v20 > 0 else np.nan
            return dict(ticker=r.ticker, date=r.date, kind=r.kind, tf=tf, time=t_entry.strftime('%H:%M'), entry=entry, stop=stop,
                        stop_pct=stp, rvol=rvol, dv20=r.dv20m * 1e6, lag=bool(r.lag), qqq_down=bool(r.qqq_down),
                        iwm_down=bool(r.iwm_down), qqq_ext=r.qqq_ext, entry_bar_stop=bool(b.high.iat[j] >= stop),
                        _after=b5[b5.index >= t_entry + pd.Timedelta(minutes=tf)], _i=i)
    return None


def manage_short(e, g, mode, maxhold=20):
    entry, stop = e['entry'], e['stop']
    risk = stop - entry
    if e['entry_bar_stop']:
        return -1.0, 0
    for r in e['_after'].itertuples():
        if r.high >= stop:
            return (entry - max(r.open, stop)) / risk, 0
        if mode == 'tgt2' and r.low <= entry - 2 * risk:
            return 2.0, 0
    i = e['_i']
    close0 = g.c.iat[i]
    if mode in ('eod', 'tgt2'):
        return (entry - close0) / risk, 0
    ema = g['e9'] if mode == 'e9' else g['e21']
    if close0 > ema.iat[i]:
        return (entry - close0) / risk, 0
    for k in range(i + 1, min(i + 1 + maxhold, len(g))):
        if g.h.iat[k] >= stop:
            return (entry - max(g.o.iat[k], stop)) / risk, k - i
        if g.c.iat[k] > ema.iat[k] or k - i >= maxhold:
            return (entry - g.c.iat[k]) / risk, k - i
    return (entry - g.c.iat[min(i + maxhold, len(g) - 1)]) / risk, -1


def test_short(a):
    os.makedirs(OUT, exist_ok=True)
    c = candidates('short')
    have = [r for r in c.itertuples() if os.path.exists(os.path.join(M5, f'{r.ticker}_{r.date}.json'))]
    print(f'{len(have)} of {len(c)} short stock-days downloaded', flush=True)
    D = daily_tables({r.ticker for r in have})
    rows = []
    for n, r in enumerate(have):
        for tf in (5, 15, 60):
            e = one_short(r, D, tf)
            if not e:
                continue
            base = {k: v for k, v in e.items() if not k.startswith('_')}
            for mode in ('eod', 'tgt2', 'e9', 'e21'):
                R, days = manage_short(e, D[r.ticker], mode)
                rows.append(dict(base, exit=mode, R=R - 2 * SLIP / e['stop_pct'], days=days))
        if n % 500 == 0:
            print(f'tested {n}/{len(have)}', flush=True)
    T = pd.DataFrame(rows)
    T.to_csv(os.path.join(OUT, 'short_trades.csv'), index=False)
    T['year'] = T.date.str[:4]
    T['early'] = T.time <= '11:30'
    grid = []
    for kind, tf, mkt, lag, ns, cap, rv, early, ex in itertools.product(
            ('gapdown', 'bounce_50'), (5, 15, 60), ('both', 'QQQ', 'IWM'), (True, False), (True, False),
            (0.02, 0.03, 0.05), (0, 1.5, 2), (True, False), ('eod', 'tgt2', 'e9', 'e21')):
        m = (T.kind == kind) & (T.tf == tf) & (T.exit == ex) & (T.stop_pct <= cap) & (T.rvol >= rv)
        m &= (T.qqq_down & T.iwm_down) if mkt == 'both' else (T.qqq_down if mkt == 'QQQ' else T.iwm_down)
        if lag:
            m &= T.lag
        if ns:
            m &= T.qqq_ext >= -3
        if early:
            m &= T.early
        x = T[m]
        if len(x) < 20:
            continue
        cagr, dd = portfolio(x, risk=0.01)
        grid.append(dict(kind=kind, tf=tf, mkt=mkt, stock_down=lag, not_stretched=ns, cap=cap, rvol=rv, early=early, exit=ex,
                         n=len(x), win=round((x.R > 0).mean() * 100), avgR=round(x.R.mean(), 3),
                         R2025=round(x[x.year == '2025'].R.mean(), 3), R2026=round(x[x.year == '2026'].R.mean(), 3),
                         cagr_1pct=cagr, maxdd=dd))
    G = pd.DataFrame(grid)
    G.to_csv(os.path.join(OUT, 'short_grid.csv'), index=False)
    s1 = G[(G.kind == 'gapdown') & (G.mkt == 'both') & G.stock_down & G.not_stretched & (G.cap == 0.02) & (G.rvol == 0)
           & ~G.early & G.exit.isin(['tgt2', 'eod'])].sort_values(['exit', 'tf'])
    s2 = G[(G.kind == 'bounce_50') & (G.mkt == 'both') & ~G.stock_down & G.not_stretched & (G.cap == 0.02) & (G.rvol == 1.5)
           & ~G.early & (G.exit == 'e9')].sort_values('tf')
    rob = G[(G.R2025 > 0) & (G.R2026 > 0)].sort_values('avgR', ascending=False).head(25)
    with open(os.path.join(OUT, 'shorts.md'), 'w') as f:
        f.write(f'# Shorts on 5-minute data\n\n{len(have)} of {len(c)} short stock-days downloaded.\n\n')
        f.write('## S1 gap-down fade as found on hourly bars (QQQ+IWM down, stock down, not stretched, 2% cap)\n\n'
                + s1.to_markdown(index=False) + '\n\n')
        f.write('## S2 bounce into the 50 EMA as found on hourly bars (QQQ+IWM down, not stretched, RVOL 1.5x, 9 EMA)\n\n'
                + s2.to_markdown(index=False) + '\n\n')
        f.write('## Best 25 combinations that made money in both 2025 and 2026\n\n' + rob.to_markdown(index=False) + '\n\n')
        f.write(f'## All {len(G)} combinations: median avg R by setting\n\n')
        for k in ('kind', 'tf', 'mkt', 'stock_down', 'not_stretched', 'cap', 'rvol', 'early', 'exit'):
            f.write(f'- {k}: ' + ', '.join(f'{i} -> {v:+.3f}' for i, v in G.groupby(k).avgR.median().items()) + '\n')
    print(open(os.path.join(OUT, 'shorts.md')).read())


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest='cmd', required=True)
    d = sp.add_parser('download')
    d.add_argument('--per-min', type=int, default=5)
    d.add_argument('--min-liq', type=float, default=0, help='only stock-days with at least this many $M a day')
    d.add_argument('--side', choices=['long', 'short'], default='long')
    d.add_argument('--core', action='store_true', help='shorts: only days when both QQQ and IWM were in a downtrend')
    sp.add_parser('test')
    sp.add_parser('test-short')
    a = ap.parse_args()
    {'download': download, 'test': test, 'test-short': test_short}[a.cmd](a)
