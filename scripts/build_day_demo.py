"""
DEMO data for the day-trading page: a replay of the 3 most recent days in research/data, as of 10:30 ET.
Not live, and the day-trading rules are not proven yet.

    python scripts/build_day_demo.py            # writes docs/data/day_demo/

What it does, per day:
- Takes that day's gapper candidates from research/data/candidates.csv (the stocks the backtest downloaded
  1-minute bars for) and looks at each one using only bars up to 10:30 ET (the last bar used is 10:29).
- Lists every stock that passed all 5 pillars at some minute before 10:30:
  price $2-20, up 10%+ on the previous close, float under 20M, RVOL 5x+ (volume so far >= 25% of the
  50-day average daily volume), no red-flag news since the previous day's 4pm ET.
- Status: Setup = the first-pullback entry from the backtest's BEST rules filled by 10:29.
          Watching = passes all 5 pillars at 10:30, no setup yet.
          Failed = passed earlier, but not at 10:30 (and no setup).
- For setups, the trade plan (buy-stop 2c over the pullback candle high, stop 1c under the pullback low,
  2R target, shares at 2% risk of US$1,500) and the outcome that day, exits as in the backtest (no slippage).
- Per stock: 1/5/30/60-minute candles 4am-8pm ET, ~6 months of daily bars, 9/21/50 EMA, VWAP, 1-min MACD.

Times inside the files are New York wall-clock times written as if they were UTC, so the charts show ET.
"""
import glob, json, os, sys, datetime as dt
import numpy as np, pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'research'))
import day_backtest as bt   # noqa: E402

DATA = bt.DATA
OUT = os.path.join(ROOT, 'docs', 'data', 'day_demo')
SNAP = '10:30'                 # table is as of this time; only bars before it are used
ACCOUNT, RISK = 1500.0, 0.02
N_DAYS = 3
RULES = dict(bt.P, **bt.BEST, slip=0.0)          # BEST rules, no slippage so the plan and the outcome agree
RULES['last_entry'] = '10:29'                     # the fill bar must be before 10:30 too
NY = 'America/New_York'


def r4(v):
    return None if v is None or (isinstance(v, float) and not np.isfinite(v)) else round(float(v), 4)


def arr(s, nd=4):
    return [None if pd.isna(v) else round(float(v), nd) for v in s]


def fake_utc(idx):
    """New York wall-clock time as epoch seconds, so lightweight-charts shows ET."""
    return [int(pd.Timestamp(t.replace(tzinfo=None)).tz_localize('UTC').timestamp()) for t in idx]


# ------------------------------------------------------------------ inputs
def minute_bars(ticker, date):
    f = os.path.join(DATA, 'min', f'{ticker}_{date}.json')
    if not os.path.exists(f):
        return None
    j = json.load(open(f))
    if not j:
        return None
    x = pd.DataFrame(j)
    x.index = pd.to_datetime(x.t, unit='ms', utc=True).dt.tz_convert(NY)
    x = x.rename(columns={'o': 'Open', 'h': 'High', 'l': 'Low', 'c': 'Close', 'v': 'Volume'})[['Open', 'High', 'Low', 'Close', 'Volume']]
    return x.between_time('04:00', '19:59')


NEWS = {}


def news_for(ticker):
    if ticker not in NEWS:
        f = os.path.join(DATA, 'news', ticker + '.json')
        if not os.path.exists(f):
            NEWS[ticker] = None
        else:
            items = json.load(open(f))
            NEWS[ticker] = [(pd.Timestamp(i['time']).tz_convert('UTC') if pd.Timestamp(i['time']).tzinfo else pd.Timestamp(i['time']).tz_localize('UTC'),
                             i.get('title') or '') for i in items if i.get('time')]
    return NEWS[ticker]


def news_window(ticker, date, until):
    """Headlines between the previous trading day's 4pm ET and `until` (tz-aware), with grades.
    Returns (items, first_red_time) or (None, None) if no news was downloaded for this ticker."""
    items = news_for(ticker)
    if items is None:
        return None, None
    prev = pd.Timestamp(date) - pd.tseries.offsets.BDay(1)
    since = pd.Timestamp(prev.strftime('%Y-%m-%d') + ' 16:00', tz=NY).tz_convert('UTC')
    out = [(t, title, bt.grade(title)) for t, title in items if since <= t <= until.tz_convert('UTC')]
    out.sort(key=lambda z: z[0])
    reds = [t for t, _, g in out if g == 'RED']
    return out, (reds[0] if reds else None)


def best_grade(items):
    if items is None:
        return 'n/a'
    if not items:
        return 'none'
    gs = [g for _, _, g in items]
    if 'RED' in gs:
        return 'RED'
    return min(gs, key=lambda g: {'A': 0, 'B': 1, 'C': 2}[g])


def daily_history(tickers, date, n=130):
    files = sorted(glob.glob(os.path.join(DATA, 'daily', '*.json')))
    files = [f for f in files if os.path.basename(f)[:-5] <= date][-n:]
    rows = {t: [] for t in tickers}
    for f in files:
        d = os.path.basename(f)[:-5]
        for r in json.load(open(f)):
            t = r.get('T')
            if t in rows and 'c' in r:
                rows[t].append((d, r.get('o'), r.get('h'), r.get('l'), r['c'], r.get('v', 0)))
    return {t: pd.DataFrame(v, columns=['date', 'Open', 'High', 'Low', 'Close', 'Volume']) for t, v in rows.items()}


# ------------------------------------------------------------------ indicators
def add_lines(x, vwap_from=None):
    for n in (9, 21, 50):
        x[f'e{n}'] = x.Close.ewm(span=n, adjust=False).mean()
    if vwap_from is not None:
        x['vw'] = vwap_from.reindex(x.index, method='ffill') if vwap_from is not x else vwap_from
    return x


def vwap_1m(x):
    tp = (x.High + x.Low + x.Close) / 3
    return (tp * x.Volume).cumsum() / x.Volume.cumsum().replace(0, np.nan)


def resample(x, minutes):
    r = x.resample(f'{minutes}min', label='left', closed='left').agg(
        {'Open': 'first', 'High': 'max', 'Low': 'min', 'Close': 'last', 'Volume': 'sum'}).dropna(subset=['Open'])
    return r


def pack(x, intraday=True, macd=False):
    o = dict(t=fake_utc(x.index) if intraday else list(x.index), o=arr(x.Open), h=arr(x.High), l=arr(x.Low), c=arr(x.Close),
             v=[int(v) for v in x.Volume], e9=arr(x.e9), e21=arr(x.e21), e50=arr(x.e50))
    if intraday and 'vw' in x:
        o['vw'] = arr(x.vw)
    if macd:
        o['macd'], o['sig'], o['hist'] = arr(x.macd, 5), arr(x.sig, 5), arr(x.macd - x.sig, 5)
    return o


# ------------------------------------------------------------------ one day
def build_day(date, cands, fl):
    fr = bt.frames(cands, fl, RULES).get(date, {})
    if not fr:
        return None, {}
    snap = pd.Timestamp(f'{date} {SNAP}', tz=NY)
    rows, payload = [], {}
    for r in cands.itertuples():
        d = fr.get(r.ticker)
        if d is None:
            continue
        before = d[d.index < snap]
        if before.empty:
            continue
        f = fl.get(r.ticker)
        last = before.iloc[-1]
        items_now, red_t = news_window(r.ticker, date, snap)
        red_flag = lambda t: red_t is not None and red_t <= t.tz_convert('UTC')
        # the 5 pillars at every minute up to 10:29 (no 50% gain cap here: that is part of the setup rules only)
        f_ok = f is not None and f < RULES['max_float']
        ok_news = np.array([not red_flag(t) for t in before.index])
        all5 = ((before.gain >= 0.10) & before.Close.between(2, 20) & (before.cumvol >= RULES['rvol_frac'] * r.av50)).values & f_ok & ok_news
        if not all5.any():
            continue
        pil = dict(price=bool(2 <= last.Close <= 20), gain=bool(last.gain >= 0.10),
                   float=bool(f is not None and f < RULES['max_float']), rvol=bool(last.cumvol >= RULES['rvol_frac'] * r.av50),
                   news=not red_flag(snap))
        trades = [t for t in bt.trades_for(r.ticker, d, RULES) if t['t_in'] < snap]
        trades = [t for t in trades if not red_flag(t['t_in'])]
        status = 'Setup' if trades else ('Watching' if all(pil.values()) else 'Failed')
        open_bar = before[before.index.time >= dt.time(9, 30)]
        gap = (open_bar.Open.iat[0] / r.pc - 1) * 100 if len(open_bar) else None
        grade_now = best_grade(items_now)
        row = dict(ticker=r.ticker, price=r4(last.Close), gain=round(float(last.gain) * 100, 2), gap=None if gap is None else round(gap, 2),
                   volume=int(last.cumvol), rvol=round(float(last.cumvol / r.av50 * 20), 1) if r.av50 else None,
                   vol_pct_avg=round(float(last.cumvol / r.av50 * 100), 1) if r.av50 else None,
                   float=f, news=grade_now, pillars=pil, score=int(sum(pil.values())), status=status, prev_close=r4(r.pc))
        plan = outcome = None
        if trades:
            t = trades[0]
            j = d.index.get_loc(t['t_in']); i = j - 1
            trig = float(d.High.iat[i]) + RULES['tick']
            entry, stop = float(t['entry']), float(t['stop'])
            risk_ps = entry - stop
            sh = int(min(ACCOUNT * RISK / risk_ps, ACCOUNT / entry))
            plan = dict(signal_time=d.index[i].strftime('%H:%M'), entry_time=t['t_in'].strftime('%H:%M'), trigger=r4(trig),
                        entry=r4(entry), stop=r4(stop), target=r4(entry + RULES['R'] * risk_ps), risk_ps=r4(risk_ps),
                        pb_high=r4(d.High.iat[i]), pb_low=r4(stop + 0.01), shares=sh, risk_usd=round(sh * risk_ps, 2),
                        position_usd=round(sh * entry, 2))
            why = t['why']
            outcome = dict(result='hit target' if why == 'target' else 'stopped' if why.startswith('stop') else 'time stop' if why == 'time stop' else '11:00 close',
                           exit=r4(t['exit']), exit_time=t['t_out'].strftime('%H:%M'), R=round(float(t['R']), 2),
                           pnl_usd=round(sh * (float(t['exit']) - entry), 2))
            row.update(entry_time=plan['entry_time'], R=outcome['R'], result=outcome['result'])
        rows.append(row)
        payload[r.ticker] = dict(plan=plan, outcome=outcome, news_items=items_now)
    rows.sort(key=lambda x: -x['gain'])
    for k, x in enumerate(rows, 1):
        x['rank'] = k
    return rows, payload


def stock_file(date, row, extra, daily):
    x = minute_bars(row['ticker'], date)
    e12, e26 = x.Close.ewm(span=12, adjust=False).mean(), x.Close.ewm(span=26, adjust=False).mean()
    x['macd'] = e12 - e26
    x['sig'] = x.macd.ewm(span=9, adjust=False).mean()
    vw = vwap_1m(x)
    x = add_lines(x); x['vw'] = vw
    tfs = {'1': pack(x, macd=True)}
    for m in (5, 30, 60):
        y = add_lines(resample(x, m))
        # VWAP at the end of each bar, taken from the 1-minute VWAP
        ends = y.index + pd.Timedelta(minutes=m - 1)
        y['vw'] = vw.reindex(vw.index.union(ends)).ffill().reindex(ends).values
        tfs[str(m)] = pack(y)
    dd = daily.get(row['ticker'])
    if dd is not None and len(dd):
        dd = add_lines(dd.set_index('date'))
        tfs['D'] = pack(dd, intraday=False)
    off = int(x.index[0].utcoffset().total_seconds() // 3600)
    news = [dict(time=t.tz_convert(NY).strftime('%H:%M') if t.tz_convert(NY).strftime('%Y-%m-%d') == date else t.tz_convert(NY).strftime('%d %b %H:%M'),
                 title=title, grade=g) for t, title, g in (extra['news_items'] or [])]
    return dict(ticker=row['ticker'], date=date, et_utc_offset=off, row=row, plan=extra['plan'], outcome=extra['outcome'],
                news=news, news_downloaded=extra['news_items'] is not None, tf=tfs)


def main():
    cands, fl = bt.load_cands()
    os.makedirs(OUT, exist_ok=True)
    for f in glob.glob(os.path.join(OUT, '*.json')):
        os.remove(f)
    days, sizes = [], {}
    for date in sorted(cands.date.unique(), reverse=True):
        rows, payload = build_day(date, cands[cands.date == date], fl)
        if not rows:
            print(f'{date}: no stock passed the pillars, skipped')
            continue
        daily = daily_history([x['ticker'] for x in rows], date)
        for row in rows:
            doc = stock_file(date, row, payload[row['ticker']], daily)
            p = os.path.join(OUT, f"{date}_{row['ticker']}.json")
            json.dump(doc, open(p, 'w'), separators=(',', ':'))
            sizes[os.path.basename(p)] = os.path.getsize(p)
        off = int(pd.Timestamp(f'{date} 12:00', tz=NY).utcoffset().total_seconds() // 3600)
        days.append(dict(date=date, et_utc_offset=off, snapshot=SNAP, stocks=rows,
                         counts={k: sum(x['status'] == k for x in rows) for k in ('Setup', 'Watching', 'Failed')}))
        print(f"{date}: {len(rows)} stocks ({days[-1]['counts']})")
        if len(days) == N_DAYS:
            break
    idx = dict(built=dt.datetime.now(dt.timezone.utc).isoformat(timespec='minutes'), account_usd=ACCOUNT, risk_pct=RISK * 100,
               rules=dict(min_price=2, max_price=20, min_gain=10, max_gain_setup=RULES['gain_max'] * 100, max_float=RULES['max_float'],
                          rvol_frac=RULES['rvol_frac'], entries=f"{RULES['start']}-{RULES['last_entry']} ET", R=RULES['R'],
                          time_bars=RULES['time_bars'], flat=RULES['flat'], top=RULES['top']),
               days=days)
    p = os.path.join(OUT, 'index.json')
    json.dump(idx, open(p, 'w'), separators=(',', ':'))
    sizes['index.json'] = os.path.getsize(p)
    for k, v in sorted(sizes.items()):
        print(f'{v / 1024:8.1f} KB  {k}')
    total = sum(sizes.values())
    print(f'total {total / 1024:.1f} KB in {len(sizes)} files; largest {max(sizes.values()) / 1024:.1f} KB')
    if max(sizes.values()) > 1_000_000:
        sys.exit('a file is over 1 MB')


if __name__ == '__main__':
    main()
