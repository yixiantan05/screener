"""
Pre-market day-trading scan in the style of Ross Cameron's small-cap momentum scanners.
Runs a few times before the US open (see .github/workflows/day.yml).

5 pillars: price $2–$20, up 10%+, relative volume 5×+, news today, float under 20M shares.

Relative volume = today's volume so far ÷ the average volume by the same time of day over the last 4 days
(5-minute bars including pre-market).

Writes docs/data/day.json.
"""
import argparse, io, json, os, sys, time, datetime as dt, urllib.request
import numpy as np, pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_swing import fetch_news
from summarise import why_it_matters

P = dict(min_price=2.0, max_price=20.0, min_change=10.0, min_rvol=5.0, max_float=20e6)
UA = {'User-Agent': 'Mozilla/5.0'}


def us_symbols(root):
    """All Nasdaq, NYSE and NYSE American stocks (no ETFs or test issues). Falls back to universe.csv."""
    out = set()
    try:
        for url, col in (('https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt', 'Symbol'),
                         ('https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt', 'ACT Symbol')):
            txt = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60).read().decode()
            d = pd.read_csv(io.StringIO(txt), sep='|')
            d = d[(d['ETF'] == 'N') & (d['Test Issue'] == 'N')]
            out |= {str(x) for x in d[col] if isinstance(x, str) and x.isalpha() and len(x) <= 5}
    except Exception as e:
        print('symbol list failed, using universe.csv:', e)
    if len(out) < 1000:
        try:
            from universe import us_stocks
            out = set(us_stocks(min_price=1, max_price=25, min_dollar_vol=0).Ticker)
        except Exception as e:
            print('GitHub symbol list failed too:', e)
    if len(out) < 1000:
        out = set(pd.read_csv(os.path.join(root, 'universe.csv'))['Ticker'].astype(str))
    return sorted(out)


def batches(xs, n):
    for i in range(0, len(xs), n):
        yield xs[i:i + n]


def session_now():
    """The time the scan is for: now on a trading day, otherwise the end of the last US session
    (weekends and holidays), so the page always shows the latest real trading day."""
    import yfinance as yf
    now = pd.Timestamp.now(tz='America/New_York')
    x = yf.download('SPY', period='5d', interval='5m', prepost=True, progress=False, auto_adjust=False).dropna()
    if x.empty:
        return now
    last = x.index[-1].tz_convert('America/New_York')
    return now if last.date() == now.date() else last.normalize() + pd.Timedelta(hours=20)


def daily_filter(tickers, now):
    """Previous close and average volume; keep stocks that closed between $1 and $25."""
    import yfinance as yf
    keep = {}
    for ch in batches(tickers, 400):
        d = yf.download(ch, period='1mo', interval='1d', progress=False, auto_adjust=False, group_by='ticker', threads=True, prepost=False)
        for t in ch:
            try:
                x = d[t].dropna()
            except Exception:
                continue
            if len(x) < 10:
                continue
            today = now.date()
            x = x[x.index.date < today]  # completed days only
            if len(x) and 1 <= x.Close.iat[-1] <= 25:
                keep[t] = dict(prev_close=float(x.Close.iat[-1]), avg_vol=float(x.Volume.tail(20).mean()))
    return keep


def intraday(tickers, base, now):
    import yfinance as yf
    rows = []
    for ch in batches(tickers, 200):
        d = yf.download(ch, period='5d', interval='5m', prepost=True, progress=False, auto_adjust=False, group_by='ticker', threads=True)
        for t in ch:
            try:
                x = d[t].dropna(subset=['Close'])
            except Exception:
                continue
            if x.empty:
                continue
            x = x.tz_convert('America/New_York')
            today = x[x.index.date == now.date()]
            if today.empty:
                continue
            pc = base[t]['prev_close']
            price = float(today.Close.iat[-1])
            chg = (price / pc - 1) * 100
            if not (P['min_price'] <= price <= P['max_price'] and chg >= P['min_change']):
                continue
            vol = float(today.Volume.sum())
            cut = now.time()
            past = x[(x.index.date < now.date()) & (x.index.time <= cut)]
            pv = past.groupby(past.index.date).Volume.sum().tail(4)
            rvol = vol / pv.mean() if len(pv) and pv.mean() > 0 else None
            hi = float(today.High.max())
            opened = today[today.index.time >= dt.time(9, 30)]
            gap = (float(opened.Open.iat[0]) / pc - 1) * 100 if len(opened) else chg
            rows.append(dict(ticker=t, price=round(price, 2), change=round(chg, 1), gap=round(gap, 1), volume=int(vol),
                             rvol=None if rvol is None else round(float(rvol), 1), high=round(hi, 2),
                             pct_of_high=round(price / hi * 100, 1), last_bar=today.index[-1].strftime('%H:%M')))
    return rows


def add_float(rows):
    import yfinance as yf
    for r in rows:
        try:
            i = yf.Ticker(r['ticker']).info
            r['float'] = i.get('floatShares')
            r['name'] = i.get('shortName') or ''
        except Exception:
            r['float'] = None
        time.sleep(0.2)


def halts():
    try:
        import xml.etree.ElementTree as ET
        raw = urllib.request.urlopen(urllib.request.Request('https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts', headers=UA), timeout=30).read()
        root = ET.fromstring(raw)
        ns = {'ndaq': 'http://www.nasdaqtrader.com/'}
        out = []
        for it in root.iter('item'):
            g = lambda k: (it.findtext('ndaq:' + k, default='', namespaces=ns) or '').strip()
            out.append(dict(ticker=g('IssueSymbol'), time=g('HaltTime'), reason=g('ReasonCode'),
                            resume=g('ResumptionTradeTime') or g('ResumptionQuoteTime')))
        return out[:30]
    except Exception as e:
        print('halts failed', e)
        return []


def main():
    ap = argparse.ArgumentParser()
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap.add_argument('--out', default=os.path.join(root, 'docs', 'data'))
    ap.add_argument('--symbols', help='comma-separated tickers to scan instead of the whole market (for testing)')
    a = ap.parse_args()
    syms = a.symbols.split(',') if a.symbols else us_symbols(root)
    print('symbols', len(syms))
    asof = session_now()
    print('scan for', asof)
    base = daily_filter(syms, asof)
    print('priced $1–25:', len(base))
    rows = intraday(sorted(base), base, asof)
    rows.sort(key=lambda r: -r['change'])
    rows = rows[:40]
    add_float(rows)
    news = fetch_news({r['ticker']: 'Top gapper' for r in rows[:15]}, max_per=3, days=max(2, (pd.Timestamp.now(tz='America/New_York') - asof).days + 2))
    has_news = {n['ticker'] for n in news if asof - pd.Timedelta(hours=28) < pd.Timestamp(n['time']) <= asof}
    for r in rows:
        r['news'] = r['ticker'] in has_news
        r['pillars'] = dict(price=True, change=True, rvol=bool(r['rvol'] and r['rvol'] >= P['min_rvol']), news=r['news'],
                            float=bool(r.get('float') and r['float'] < P['max_float']))
        r['score'] = sum(r['pillars'].values())
    why_it_matters(news, mode='day', limit=20)
    now = pd.Timestamp.now(tz='America/New_York')
    t = asof.time()
    session = 'pre-market' if t < dt.time(9, 30) else 'market open' if t < dt.time(16, 0) else 'after the close'
    out = dict(built=now.isoformat(timespec='minutes'), day=asof.strftime('%Y-%m-%d'), session=session,
               rules=P, gappers=rows, momentum=sorted([r for r in rows if r['pct_of_high'] >= 97], key=lambda r: -r['pct_of_high']),
               news=news, halts=halts())
    if not rows and not a.symbols and len(base) < 500:
        sys.exit('too few prices came back: keeping the last scan')
    os.makedirs(a.out, exist_ok=True)
    json.dump(out, open(os.path.join(a.out, 'day.json'), 'w'), indent=1)
    print(f'{len(rows)} gappers, {sum(r["score"] == 5 for r in rows)} with all 5 pillars')


if __name__ == '__main__':
    main()
