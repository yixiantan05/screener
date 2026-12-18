"""
Builds the swing screener data for the website. Runs after the US close (see .github/workflows/swing.yml).

    python scripts/build_swing.py                       # live: downloads from Yahoo Finance
    python scripts/build_swing.py --local data_dir      # test with CSV files, no news

Writes into docs/data/:
    swing.json        market filter, index trends, sectors, Triggered / Waiting / Forming lists
    charts/<T>.json   candles, moving averages, markers and levels for every listed stock
    news.json         recent news for listed stocks and the market, with summaries
"""
import argparse, glob, json, os, re, sys, time, datetime as dt
import numpy as np, pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import screener as s
from summarise import why_it_matters

INDEXES = {'QQQ': 'Nasdaq 100', 'SPY': 'S&P 500', 'IWM': 'Russell 2000'}
SECTORS = {'XLK': 'Technology', 'XLV': 'Health Care', 'XLF': 'Financials', 'XLI': 'Industrials',
           'XLY': 'Consumer Discretionary', 'XLE': 'Energy', 'XLB': 'Materials', 'XLRE': 'Real Estate',
           'XLC': 'Communication', 'XLP': 'Consumer Staples', 'XLU': 'Utilities'}


def r2(v):
    return None if v is None or pd.isna(v) else round(float(v), 2)


def trend(d):
    d = s.indicators(d.copy())
    x = d.iloc[-1]
    up = x.close > x.sma50 and x.ema9 > x.ema21
    down = x.close < x.sma50 and x.ema9 < x.ema21
    ret = lambda n: r2((x.close / d.close.iat[-1 - n] - 1) * 100) if len(d) > n else None
    return dict(close=r2(x.close), sma50=r2(x.sma50), ema9=r2(x.ema9), ema21=r2(x.ema21), adx=round(float(x.adx), 1),
                state='Uptrend' if up else 'Downtrend' if down else 'Mixed',
                r5=ret(5), r20=ret(20), r60=ret(60))


def stop_for(d, b, entry):
    """Stop under the pullback swing low (swing high within 15 bars before the bounce), at least 12% below entry."""
    lo = max(0, b - 15)
    hi_idx = int(np.argmax(d.high.iloc[lo:b + 1].values)) + lo
    swing_low = float(d.low.iloc[hi_idx:b + 1].min())
    return min(swing_low * 0.995, entry * (1 - s.RULES['min_stop']))


def chart_json(tk, d, info, kind, name, market_up):
    d = s.indicators(d.copy()).reset_index(drop=True)
    x = d.iloc[-1]
    n = len(d) - 1
    t = d.tail(130)
    day = lambda v: str(pd.Timestamp(v).date())
    out = dict(ticker=tk, name=name, kind=kind, close=r2(x.close),
               candles=[dict(time=day(r.date), open=r2(r.open), high=r2(r.high), low=r2(r.low), close=r2(r.close),
                             volume=int(r.volume)) for r in t.itertuples()],
               lines={k: [dict(time=day(r.date), value=r2(getattr(r, k))) for r in t.itertuples() if not pd.isna(getattr(r, k))]
                      for k in ('ema9', 'ema21', 'sma50')},
               markers=[dict(time=day(r.date), kind='surge') for r in t.itertuples() if r.surge])
    adx_ok = s.RULES['adx_min'] <= x.adx <= s.RULES['adx_max']
    checks = [['Price $2–$20', f'{x.close:.2f}', 'ok'],
              ['US$1M+ traded a day', f'${d.dvol20.iat[n - 1] / 1e6:.1f}M', 'ok'],
              ['Above 50 SMA, 9 EMA > 21 EMA', '', 'ok'],
              ['Surge in last 10 days (3×, +10–25%)', '', 'ok']]
    if kind in ('waiting', 'triggered'):
        b = int(d.index[d.date.dt.strftime('%Y-%m-%d') == info['bounce_date']][0])
        out['markers'].append(dict(time=info['bounce_date'], kind='bounce'))
        entry = info.get('trigger_above') or info['close']
        stop = info.get('stop') or stop_for(d, b, entry)
        out['levels'] = dict(entry=r2(entry), stop=r2(stop), target=r2(entry + 3 * (entry - stop)))
        checks.append(['Bounce candle off 9/21 EMA', pd.Timestamp(info['bounce_date']).strftime('%-d %b'), 'ok'])
        checks.append(['ADX 30–50', f'{x.adx:.1f}', 'ok' if adx_ok else 'no'])
        if kind == 'waiting':
            checks.append([f'Close > {entry:.2f} on 1.5× volume', 'waiting', 'wait'])
        else:
            checks.append(['Closed above bounce high on 1.5× volume', f"{info['trig_vol_x']}×", 'ok'])
    else:
        out['ema_now'] = dict(ema9=r2(x.ema9), ema21=r2(x.ema21))
        checks.append(['Pullback to 9 or 21 EMA', f"{info['pct_above_ema9']}% above 9 EMA", 'wait'])
        checks.append(['ADX 30–50', f'{x.adx:.1f}', 'ok' if adx_ok else 'no'])
    checks.append(['CVD positive', 'check on chart', 'info'])
    checks.append(['QQQ uptrend', 'yes' if market_up else 'no', 'ok' if market_up else 'no'])
    out['checks'] = checks
    return out


def clean(text):
    return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', text or '')).strip()


def fetch_news(tags, max_per=3, days=7):
    """tags: {ticker: tag}. Uses Yahoo Finance news, which usually includes a short summary."""
    import yfinance as yf
    cutoff = time.time() - days * 86400
    items, seen = [], set()
    for tk, tag in tags.items():
        try:
            raw = yf.Ticker(tk).news or []
        except Exception as e:
            print('news failed', tk, e)
            continue
        k = 0
        for it in raw:
            c = it.get('content', it)
            title = clean(c.get('title'))
            url = ((c.get('canonicalUrl') or {}).get('url') or (c.get('clickThroughUrl') or {}).get('url') or it.get('link'))
            if not title or not url or url in seen:
                continue
            ts = c.get('pubDate') or c.get('displayTime') or it.get('providerPublishTime')
            try:
                ts = pd.Timestamp(ts, unit='s', tz='UTC') if isinstance(ts, (int, float)) else pd.Timestamp(ts)
                if ts.tzinfo is None:
                    ts = ts.tz_localize('UTC')
            except Exception:
                ts = pd.Timestamp.now(tz='UTC')
            if ts.timestamp() < cutoff:
                continue
            seen.add(url)
            items.append(dict(ticker=tk, tag=tag, title=title, url=url,
                              source=(c.get('provider') or {}).get('displayName') or it.get('publisher') or '',
                              time=ts.isoformat(), summary=clean(c.get('summary') or c.get('description'))[:600]))
            k += 1
            if k >= max_per:
                break
        time.sleep(0.3)
    items.sort(key=lambda i: i['time'], reverse=True)
    return items


def main():
    ap = argparse.ArgumentParser()
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap.add_argument('--universe', default=os.path.join(root, 'universe.csv'))
    ap.add_argument('--local', help='folder of CSVs instead of downloading (no news)')
    ap.add_argument('--out', default=os.path.join(root, 'docs', 'data'))
    a = ap.parse_args()
    u = pd.read_csv(a.universe)
    u['Ticker'] = u['Ticker'].astype(str).str.replace('.', '-', regex=False).str.replace(' ', '-', regex=False)
    u = u[~u.Ticker.isin(['nan', '-'])]
    names = dict(zip(u.Ticker, u.get('Name', u.Ticker).astype(str).str.title()))
    sectors = dict(zip(u.Ticker, u.get('Sector', pd.Series([''] * len(u))).astype(str)))
    tickers = sorted(set(u.Ticker))
    extra = list(INDEXES) + list(SECTORS)
    if a.local:
        prices = {t: s.load_local(a.local, t) for t in tickers + extra}
        prices = {t: d for t, d in prices.items() if d is not None}
    else:
        prices = s.download(tickers + extra)
    mkt = {t: prices.pop(t) for t in extra if t in prices}
    up, m = s.market_up(mkt[s.RULES['market']])
    last = m.date.iat[-1]
    res = {'TRIGGERED': [], 'WAITING': [], 'FORMING': []}
    data = {}
    for t, d in prices.items():
        if d['date'].iat[-1] != last:
            continue
        hit = s.check(t, d.copy())
        if hit:
            hit[1]['name'] = names.get(t, t)
            hit[1]['sector'] = sectors.get(t, '')
            res[hit[0]].append(hit[1])
            data[t] = d
    if not up:
        res['TRIGGERED'] = []
    res['WAITING'].sort(key=lambda x: (not x['adx_ok'], x['trigger_above'] / x['close']))
    res['FORMING'] = sorted(res['FORMING'], key=lambda x: -x['surge_gain_pct'])[:25]

    os.makedirs(os.path.join(a.out, 'charts'), exist_ok=True)
    for f in glob.glob(os.path.join(a.out, 'charts', '*.json')):
        os.remove(f)
    for kind, lst in (('triggered', res['TRIGGERED']), ('waiting', res['WAITING']), ('forming', res['FORMING'])):
        for info in lst:
            cj = chart_json(info['ticker'], data[info['ticker']], info, kind, info['name'], up)
            json.dump(cj, open(os.path.join(a.out, 'charts', info['ticker'] + '.json'), 'w'), separators=(',', ':'))

    idx = [dict(ticker=t, name=n, **trend(mkt[t])) for t, n in INDEXES.items() if t in mkt]
    sec = sorted([dict(ticker=t, name=n, **trend(mkt[t])) for t, n in SECTORS.items() if t in mkt], key=lambda r: -(r['r20'] or 0))
    out = dict(as_of=str(last.date()), built=dt.datetime.now(dt.timezone.utc).isoformat(timespec='minutes'),
               market=s.RULES['market'], market_uptrend=up, scanned=len(prices), indexes=idx, sectors=sec, **res)
    json.dump(out, open(os.path.join(a.out, 'swing.json'), 'w'), indent=1)
    print(f"{out['as_of']}: QQQ up={up} | triggered {len(res['TRIGGERED'])}, waiting {len(res['WAITING'])}, forming {len(res['FORMING'])}")

    if not a.local:
        tags = {x['ticker']: 'Triggered' for x in res['TRIGGERED']}
        tags.update({x['ticker']: 'Waiting' for x in res['WAITING']})
        tags.update({x['ticker']: 'Forming' for x in res['FORMING'][:12]})
        tags.update({'QQQ': 'Market', 'SPY': 'Market'})
        news = fetch_news(tags)
        why_it_matters(news, mode='swing')
        os.makedirs(a.out, exist_ok=True)
        json.dump(dict(built=out['built'], items=news), open(os.path.join(a.out, 'news.json'), 'w'), indent=1)
        print(f'news: {len(news)} items')

    lines = [f'Swing screener {out["as_of"]}', f"QQQ uptrend: {'YES' if up else 'NO - no new longs'}", '']
    for k in res:
        lines.append(f'{k} ({len(res[k])}): ' + ', '.join(x['ticker'] for x in res[k]))
    site = os.environ.get('SITE_URL')
    if site:
        lines.append('\n' + site)
    s.telegram('\n'.join(lines))


if __name__ == '__main__':
    main()
