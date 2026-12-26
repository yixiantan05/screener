"""
Day-trading backtest of yx's adjusted Ross Cameron method on 1-minute bars with real pre-market volume.

Data: Massive (formerly Polygon.io). The free Basic plan works but is limited to 5 requests a minute,
so the download is slow; it saves every file and can be stopped and restarted any time.

    export MASSIVE_KEY=your_key_here
    python research/day_backtest.py download --years 1 --per-day 6     # step 1: data (resumable)
    python research/day_backtest.py test                                # step 2: backtest -> research/out/

Send research/out/summary.md and research/out/trades_base.csv back to Claude.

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
    cands = gappers(a.per_day)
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


def gappers(per_day):
    """Each day's biggest movers that could qualify: prev close $1.50-20, high 10%+ above prev close,
    full-day volume 3x+ average. Keep the top `per_day` by high-of-day gain."""
    d = load_daily()
    d = d[d.pc.between(1.5, 20) & (d.h >= d.pc * 1.10) & (d.v >= 3 * d.av50)].copy()
    d['hi_gain'] = d.h / d.pc - 1
    d = d.sort_values(['date', 'hi_gain'], ascending=[True, False]).groupby('date').head(per_day)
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
    out = {}
    for r in cands.itertuples():
        x = load_minutes(r, p['bar'])
        if x is None:
            continue
        d = x.between_time('04:00', p['flat']).copy()
        if len(d) < 10:
            continue
        d['gain'] = d.Close / r.pc - 1
        d['cumvol'] = d.Volume.cumsum()
        f = fl.get(r.ticker)
        float_ok = (f is not None and f < p['max_float']) if p['need_float'] else True
        d['qual'] = (d.gain >= p['gain']) & d.Close.between(p['pmin'], p['pmax']) & (d.cumvol >= p['rvol_frac'] * r.av50) & float_ok
        out.setdefault(r.date, {})[r.ticker] = d
    for day, fr in out.items():
        g = pd.DataFrame({t: d.gain.where(d.qual) for t, d in fr.items()}).sort_index().ffill()
        q = pd.DataFrame({t: d.qual for t, d in fr.items()}).sort_index().ffill().fillna(False).astype(bool)
        rk = g.where(q).rank(axis=1, ascending=False, method='min')
        for t, d in fr.items():
            d['rank'] = rk[t].reindex(d.index)
            d['top'] = d['rank'] <= p['top']
    return out


def trades_for(t, d, p):
    o, h, l, cl, v = d.Open.values, d.High.values, d.Low.values, d.Close.values, d.Volume.values
    tm = d.index.strftime('%H:%M').values
    macd_ok = (d.macd > d.sig).values
    qual, top = d['qual'].values, d['top'].values
    out = []
    hod, hod_i, low_before, run_low, pb_n, pb_low, n_tr, need_new = -1, -1, 1e9, 1e9, 0, 1e9, 0, False
    i, N = 0, len(d)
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
        if armed:
            trig, j = h[i] + p['tick'], i + 1
            if h[j] >= trig:
                entry = max(o[j], trig) * (1 + p['slip'])
                stop = pb_low - 0.01
                risk = entry - stop
                if risk > 0:
                    target, res, k, why = entry + p['R'] * risk, None, j, ''
                    if l[j] <= stop:
                        res, why = stop * (1 - p['slip']), 'stop (fill bar)'
                    else:
                        k = j + 1
                        while k < N:
                            if l[k] <= stop:
                                res, why = min(o[k], stop) * (1 - p['slip']), 'stop'; break
                            if h[k] >= target:
                                res, why = max(o[k], target), 'target'; break
                            if k - j >= p['time_bars'] and cl[k] <= entry:
                                res, why = cl[k], 'time stop'; break
                            k += 1
                        if res is None:
                            k, res, why = N - 1, cl[N - 1], '11:00 close'
                    out.append(dict(ticker=t, day=str(d.index[j].date()), t_in=d.index[j], t_out=d.index[min(k, N - 1)],
                                    entry=round(entry, 4), stop=round(stop, 4), exit=round(res, 4), R=(res - entry) / risk,
                                    risk_ps=risk, stop_pct=risk / entry * 100, why=why, gain_at_setup=float(d.gain.iat[i]),
                                    rank=float(d['rank'].iat[i]), pre_market=tm[j] < '09:30'))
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


def run(cands, fl, **kw):
    p = dict(P); p.update(kw)
    fr = frames(cands, fl, p)
    tr = [x for day, f in fr.items() for t, d in f.items() for x in trades_for(t, d, p)]
    return pd.DataFrame(tr)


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


def test(a):
    os.makedirs(OUT, exist_ok=True)
    cands = pd.read_csv(os.path.join(DATA, 'candidates.csv'))
    fp = os.path.join(DATA, 'floats.json')
    fl = json.load(open(fp)) if os.path.exists(fp) else {}
    have = cands[[os.path.exists(os.path.join(DATA, 'min', f'{r.ticker}_{r.date}.json')) for r in cands.itertuples()]]
    print(f'{len(have)} of {len(cands)} stock-days downloaded, {have.date.min()} to {have.date.max()}')
    base = run(have, fl)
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
                ('5-minute bars (last test)', dict(bar='5min', pb_max=4, time_bars=2))]
    lines += ['', '## Variations (IBKR Lite fees)', '', '| Test | Signals | Win % | Avg R | 1st half | 2nd half | Without best 5 | Taken | P&L US$ | End US$ |', '|---|---|---|---|---|---|---|---|---|---|']
    for name, kw in variants:
        s = stats(base if not kw else run(have, fl, **kw))
        lines.append(f"| {name} | {s.get('signals')} | {s.get('win')} | {s.get('avgR')} | {s.get('avgR_1st_half')} | {s.get('avgR_2nd_half')} | {s.get('avgR_no_top5')} | {s.get('taken')} | {s.get('pnl_usd')} | {s.get('end_usd')} |")
        print(name, s, flush=True)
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


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    d = sub.add_parser('download')
    d.add_argument('--years', type=float, default=1.0)
    d.add_argument('--per-day', type=int, default=6, help='top gappers per day to download (by high-of-day gain)')
    d.add_argument('--per-min', type=float, default=5, help='requests a minute (5 on the free plan)')
    sub.add_parser('test')
    a = ap.parse_args()
    download(a) if a.cmd == 'download' else test(a)
