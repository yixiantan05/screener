"""
Daily results for the day-trading page: after each US session, runs the day-trading rules over every US stock
and adds that day's setups and outcomes. Paper results only.

    python scripts/build_day_results.py              # every finished day that is missing (Yahoo keeps about a month)
    python scripts/build_day_results.py --days 2     # look back 2 trading days at most

Uses the same entry, exit and limit code as the live program (live/day_live.py, live/engine.py).
A day's list is every US stock that was up 10%+ at some point, so no stock is picked with later information,
and each minute is judged only on prices up to that minute.
Writes docs/data/day_results/: index.json (page), log.json (all trades, every rule version), <date>_<ticker>.json (charts).
"""
import argparse, glob, json, os, sys, time
import numpy as np, pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'live'))
import day_live as L   # noqa: E402
import engine as bt    # noqa: E402

OUT = os.path.join(ROOT, 'docs', 'data', 'day_results')
KEEP_CHARTS, KEEP_DAYS = 10, 30
END = '10:30'


def save(name, o):
    os.makedirs(OUT, exist_ok=True)
    json.dump(o, open(os.path.join(OUT, name), 'w'), separators=(',', ':'), default=lambda v: v.item() if hasattr(v, 'item') else str(v))


def finished_days(n):
    import yfinance as yf
    x = yf.Ticker('SPY').history(period='2mo', interval='1d')
    now = pd.Timestamp.now(tz=L.NY)
    d = [t.strftime('%Y-%m-%d') for t in x.index]
    d = [t for t in d if t < now.strftime('%Y-%m-%d') or now.hour >= 16]
    oldest = (now - pd.Timedelta(days=28)).strftime('%Y-%m-%d')
    return [t for t in d if t >= oldest][-n:]


def base_for(daily, day):
    """Previous close, 50-day average volume and the day's own range, for stocks that closed at $1-20 the day before."""
    out = {}
    for t, x in daily.items():
        k = x.index.searchsorted(pd.Timestamp(day))
        if k < 10 or k >= len(x) or x.index[k] != pd.Timestamp(day) or (x.index[k] - x.index[k - 1]).days > 7:
            continue
        pc = float(x.Close.iat[k - 1])
        if 1 <= pc <= 20:
            out[t] = dict(pc=pc, av50=float(x.Volume.iloc[max(0, k - 50):k].mean()), h=float(x.High.iat[k]), l=float(x.Low.iat[k]), v=float(x.Volume.iat[k]))
    return out


def one_day(day, daily, fl):
    base = base_for(daily, day)
    if len(base) < 300:
        raise RuntimeError(f'{day}: only {len(base)} stocks with prices')
    c = [t for t, b in base.items() if b['h'] >= 1.10 * b['pc'] and b['h'] >= 2 and b['l'] <= 20 and b['v'] >= 0.25 * b['av50']]
    nxt = (pd.Timestamp(day) + pd.Timedelta(days=1)).strftime('%Y-%m-%d')
    raw = L.grab(c, 60, None, start=day, end=nxt, interval='1m', prepost=True)
    if len(raw) < 0.6 * len(c):
        raise RuntimeError(f'{day}: 1-minute prices for only {len(raw)} of {len(c)} stocks')
    look_up_floats([t for t in raw if t not in fl], fl)
    end = pd.Timestamp(f'{day} 16:00', tz=L.NY)
    fr = {}
    for t, x in raw.items():
        d = L.frame(x, end, base[t], fl.get(t))
        if d is not None and len(d) >= 10:
            fr[t] = d
    trades = {}
    for v, (_, kw) in L.VARIANTS.items():
        P = dict(L.BASE, **kw)
        bt.apply({'d': fr}, P)
        trades[v] = [dict(day=day, ticker=t, t_in=f"{x['t_in']:%H:%M}", t_out=f"{x['t_out']:%H:%M}", entry=round(float(x['entry']), 4), stop=round(float(x['stop']), 4),
                          exit=round(float(x['exit']), 4), R=round(float(x['R']), 3), why=x['why'], rank=int(x['rank']), gain=round(float(x['gain_at_setup']) * 100, 1),
                          float=x['float'], watched=True, open=False) for t, d in fr.items() for x in bt.trades_for(t, d, P)]
    bt.apply({'d': fr}, L.BASE)
    rows = []
    for t, d in fr.items():
        w = d.between_time('09:30', '10:29')
        ok = w.qual & w.top
        if not ok.any():
            continue
        x, b = w.iloc[-1], base[t]
        opn = float(w.Open.iat[0])
        rows.append(dict(ticker=t, price=round(float(x.Close), 4), gain=round(float(x.gain) * 100, 1), gap=round((opn / b['pc'] - 1) * 100, 1), volume=int(x.cumvol),
                         rvol=round(float(x.cumvol / b['av50'] / L.BASE['rvol_frac'] * 5), 1) if b['av50'] else None, float=fl.get(t), prev_close=round(b['pc'], 4),
                         first=f'{ok[ok].index[0]:%H:%M}'))
    print(f"{day}: {len(c)} stocks up 10%+, {len(rows)} passed every check, {len(trades['base'])} setups", flush=True)
    return rows, trades, fr


def look_up_floats(tickers, fl):
    import yfinance as yf
    for t in tickers:
        for k in range(2):
            try:
                fl[t] = yf.Ticker(t).get_info().get('floatShares'); break
            except Exception:
                time.sleep(3)
        time.sleep(0.15)


def chart_file(day, row, d, daily):
    d = d.copy(); d.attrs = {}                            # pandas can't combine frames that carry arrays
    x = d.between_time('08:00', '11:00')
    five = d.resample('5min', label='left', closed='left').agg({'Open': 'first', 'High': 'max', 'Low': 'min', 'Close': 'last', 'Volume': 'sum', 'vwap': 'last'}).dropna(subset=['Open'])
    y = daily[row['ticker']]; y = y[y.index <= pd.Timestamp(day)].tail(110)
    f = lambda s: [None if v != v else round(float(v), 4) for v in s]
    e = lambda n: f(y.Close.ewm(span=n, adjust=False).mean())
    full = L.pack(d); k = len(d) - len(x)
    return dict(ticker=row['ticker'], date=day, et_utc_offset=int(d.index[-1].utcoffset().total_seconds() // 3600), tf={
        '1': {a: b[k:] for a, b in full.items()}, '5': L.pack(five, macd=False),
        'D': dict(t=[i.strftime('%Y-%m-%d') for i in y.index], o=f(y.Open), h=f(y.High), l=f(y.Low), c=f(y.Close), v=[int(v) for v in y.Volume], e9=e(9), e21=e(21), e50=e(50))})


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--days', type=int, default=20); a = ap.parse_args()
    lg = L.jload(os.path.join(OUT, 'log.json'), dict(days={}, trades={v: [] for v in L.VARIANTS}))
    for v in L.VARIANTS:
        lg['trades'].setdefault(v, [])
    todo = [d for d in finished_days(a.days) if d not in lg['days']]
    if not todo:
        print('nothing new'); return
    print('days to add:', ', '.join(todo), flush=True)
    syms = L.symbols()
    raw = L.grab(syms, 300, lambda i, n: print(f'daily prices {i}/{n}', flush=True) if i % 1500 == 0 else None, period='9mo', interval='1d')
    daily = {}
    for t, x in raw.items():
        x = x[x.Volume.notna()]; x.index = pd.DatetimeIndex(x.index).tz_localize(None).normalize(); daily[t] = x
    fl, done = {}, 0
    for day in todo:
        try:
            rows, tr, fr = one_day(day, daily, fl)
        except Exception as e:
            print('skipped:', e, flush=True); continue           # tried again on the next run
        lg['days'][day] = rows; done += 1
        for v in L.VARIANTS:
            lg['trades'][v] = [r for r in lg['trades'][v] if r['day'] != day] + tr[v]
        for r in rows:
            save(f"{day}_{r['ticker']}.json", chart_file(day, r, fr[r['ticker']], daily))
    if not done:
        sys.exit('no day could be added')
    save('log.json', lg)

    # page data: daily limits (one trade at a time, 3 a day, stop after 2 losses) applied over the whole history
    days = sorted(lg['days'])
    variants = []
    for v, (name, _) in L.VARIANTS.items():
        t = [dict(r) for r in lg['trades'][v]]; eq = L.apply_limits(t)
        variants.append(dict(name=name, **L.summary(t), account=round(eq, 2)))
        if v == 'base':
            base = t
    by = {}
    for r in base:
        by.setdefault((r['day'], r['ticker']), r)
    curve, eq, out = [], L.START_USD, []
    for day in days:
        eq += sum(r.get('pnl', 0) for r in base if r['day'] == day and r['counted'])
        curve.append([day, round(eq, 2)])
        off = int(pd.Timestamp(f'{day} 12:00', tz=L.NY).utcoffset().total_seconds() // 3600)
        rows = []
        for x in lg['days'][day]:
            r = by.get((day, x['ticker']))
            x = dict(x, status='No setup' if r is None else 'Trade' if r['counted'] else 'Skipped')
            if r is not None:
                ps = r['entry'] - r['stop']
                x.update(entry_time=r['t_in'], exit_time=r['t_out'], entry=r['entry'], stop=r['stop'], target=round(r['entry'] + L.BASE['R'] * ps, 4), exit=r['exit'], R=round(r['R'], 2),
                         result=L.RESULT.get(r['why'], r['why']), skip=r['skip'], shares=r.get('shares'), pnl=r.get('pnl'))
            rows.append(x)
        rows.sort(key=lambda x: ({'Trade': 0, 'Skipped': 1, 'No setup': 2}[x['status']], x.get('entry_time') or x['first']))
        for k, x in enumerate(rows, 1):
            x['rank'] = k
        out.append(dict(date=day, et_utc_offset=off, stocks=rows, counts={k: sum(x['status'] == k for x in rows) for k in ('Trade', 'Skipped', 'No setup')}))
    out = out[::-1][:KEEP_DAYS]
    charts = {d['date'] for d in out[:KEEP_CHARTS]}
    for f in glob.glob(os.path.join(OUT, '20??-??-??_*.json')):
        if os.path.basename(f)[:10] not in charts:
            os.remove(f)
    save('index.json', dict(built=pd.Timestamp.now(tz='UTC').isoformat(timespec='minutes'), start_usd=L.START_USD, charts=sorted(charts), first=days[0], n_days=len(days), variants=variants, curve=curve, days=out))
    print('base:', variants[0])


if __name__ == '__main__':
    main()
