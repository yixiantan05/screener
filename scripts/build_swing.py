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
from universe import load_universe, industries, eligible, is_core
import universe as U
from zoneinfo import ZoneInfo
import history as H

INDEXES = {'QQQ': 'Nasdaq 100', 'SPY': 'S&P 500', 'IWM': 'Russell 2000'}
GICS_TO_ETF = {'Information Technology': 'XLK', 'Health Care': 'XLV', 'Financials': 'XLF', 'Industrials': 'XLI',
               'Consumer Discretionary': 'XLY', 'Energy': 'XLE', 'Materials': 'XLB', 'Real Estate': 'XLRE',
               'Communication': 'XLC', 'Consumer Staples': 'XLP', 'Utilities': 'XLU'}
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
    """Stop under the pullback swing low (swing high within 15 bars before the bounce), 12–20% below entry."""
    lo = max(0, b - 15)
    hi_idx = int(np.argmax(d.high.iloc[lo:b + 1].values)) + lo
    swing_low = float(d.low.iloc[hi_idx:b + 1].min())
    return s.stop_price(swing_low, entry)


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
    checks = [[f"Price ${s.RULES['min_price']:g}–${s.RULES['max_price']:g}", f'{x.close:.2f}', 'ok'],
              ['US$1M+ traded a day', f'${d.dvol20.iat[n - 1] / 1e6:.1f}M', 'ok'],
              ['200k+ shares a day', f'{d.vol20.iat[n - 1] / 1e3:,.0f}k', 'ok'],
              ['Market cap $100M–10B', f"{'$' + format(info['mcap'] / 1e9, '.2f') + 'B' if info.get('mcap') else 'Russell 2000 member'}", 'ok'],
              ['Strong backtest sector (tech, industrials, energy; health care in the Russell 2000)', info.get('nsector', '') or '–', 'ok' if info.get('core_sector') else 'no'],
              ['Above 50 SMA, 9 EMA > 21 EMA', '', 'ok']]
    if info.get('setup') == 'Flag':
        checks.append(['Surge 3–10 days before the breakout (3×, +10–25%)', pd.Timestamp(info['surge_date']).strftime('%-d %b'), 'ok'])
    else:
        checks.append(['Surge in last 6 days (3×, +10–25%)', '', 'ok'])
    if kind in ('waiting', 'triggered'):
        b = int(d.index[d.date.dt.strftime('%Y-%m-%d') == info['bounce_date']][0])
        out['markers'].append(dict(time=info['bounce_date'], kind='flag' if info.get('setup') == 'Flag' else 'bounce'))
        entry = info.get('trigger_above') or info['close']
        stop = info.get('stop') or stop_for(d, b, entry)
        g = s.grade(float(x.adx))
        out['levels'] = dict(entry=r2(entry), stop=r2(stop), target=r2(entry + 3 * (entry - stop)),
                             add_at=r2(entry + s.RULES['add_at_R'] * (entry - stop)))
        out['levels'].update(setup=info.get('setup', 'Bounce'), marubozu=bool(info.get('marubozu')))
        if g is not None:
            out['levels'].update(grade=g, risk_pct=s.risk_for(g, bool(info.get('marubozu'))))
        if info.get('setup') == 'Flag':
            checks.append([f"Tight flag: {info['flag_days']} days, range within 15%, closes above 21 EMA",
                           f"{info['flag_range_pct']}% range", 'ok'])
        else:
            checks.append(['Bounce candle off 9/21 EMA', pd.Timestamp(info['bounce_date']).strftime('%-d %b'), 'ok'])
        checks.append(['ADX 30–50', f'{x.adx:.1f}', 'ok' if adx_ok else 'no'])
        if kind == 'waiting':
            checks.append([f'Close > {entry:.2f} on 1.5× volume', 'waiting', 'wait'])
        else:
            checks.append([f"Closed above {'flag' if info.get('setup') == 'Flag' else 'bounce'} high on 1.5× volume", f"{info['trig_vol_x']}×", 'ok'])
            checks.append(['Marubozu trigger candle (+1% risk)', 'yes' if info.get('marubozu') else 'no', 'ok' if info.get('marubozu') else 'wait'])
    else:
        out['ema_now'] = dict(ema9=r2(x.ema9), ema21=r2(x.ema21))
        st = info.get('status', 'above')
        if st == 'above':
            checks.append(['Pullback to 9 or 21 EMA', f"{info['pct_above_ema9']}% above 9 EMA", 'wait'])
        elif st == 'between':
            checks.append(['Pullback to 9 or 21 EMA', f"between the EMAs: watch the 21 EMA ({info['ema21']:.2f})", 'wait'])
        else:
            checks.append(['Pullback to 9 or 21 EMA', f"below both: needs a close back above the 21 EMA ({info['ema21']:.2f})", 'no'])
        if info.get('failed_bounce'):
            checks.append(['Earlier bounce', f"{pd.Timestamp(info['failed_bounce']).strftime('%-d %b')} did not trigger", 'no'])
        checks.append(['ADX 30–50', f'{x.adx:.1f}', 'ok' if adx_ok else 'no'])
    if info.get('sector_etf'):
        checks.append([f"Sector ({info['sector_etf']}) in uptrend", 'yes' if info.get('sector_up') else 'no', 'ok' if info.get('sector_up') else 'no'])
    checks.append(['IWM uptrend (must)', 'yes' if info.get('iwm_up') else 'no', 'ok' if info.get('iwm_up') else 'no'])
    if info.get('earnings'):
        dd = info.get('earnings_days')
        checks.append(['No earnings within 7 trading days', f"{pd.Timestamp(info['earnings']).strftime('%-d %b')} (in {dd} days)", 'no' if dd is not None and dd <= 7 else 'ok'])
    cv = info.get('cvd')
    checks.append([f"CVD positive ({s.RULES['cvd_mode']} {s.RULES['cvd_period']})", '–' if cv is None else f"{cv:+,.0f}", 'ok' if info.get('cvd_ok') else 'no'])
    checks.append(['QQQ uptrend', 'yes' if market_up else 'no', 'ok' if market_up else 'no'])
    out['checks'] = checks
    return out


RULE_NAMES = ['Price $2–50', 'US$1M+ traded a day', '200k+ shares a day', 'Market cap $100M–10B',
              'Uptrend: above 50 SMA, 9 EMA > 21 EMA', 'Recent surge (3×, +10–25%)', 'Bounce or tight flag',
              'ADX 30–50', 'CVD positive', 'Trigger: close above the high on 1.5× volume', 'QQQ uptrend', 'IWM uptrend']


def rule_card(tk, d, up, iwm_up, mcap, hit, r2k_ok=True):
    """Every rule for one stock, pass (1) / fail (0) / waiting (2), plus the levels if you bought at the next open."""
    r = s.RULES
    d = s.indicators(d.copy()).reset_index(drop=True)
    n = len(d) - 1
    if n < 60:
        return None
    x = d.iloc[n]
    c = float(x.close)
    day = lambda i: pd.Timestamp(d.date.iat[i]).strftime('%-d %b')
    rows = [[int(r['min_price'] <= c <= r['max_price']), f'{c:.2f}'],
            [int(d.dvol20.iat[n - 1] >= r['min_dollar_vol']), f'${d.dvol20.iat[n - 1] / 1e9:.1f}B' if d.dvol20.iat[n - 1] >= 1e9 else f'${d.dvol20.iat[n - 1] / 1e6:.1f}M'],
            [int(d.vol20.iat[n - 1] >= r['min_share_vol']), f'{d.vol20.iat[n - 1] / 1e3:,.0f}k'],
            [int(100e6 <= mcap <= 10e9) if mcap is not None else int(r2k_ok), (f'${mcap / 1e12:.2f}T' if mcap >= 1e12 else f'${mcap / 1e9:.2f}B') if mcap else ('Russell 2000' if r2k_ok else 'unknown')],
            [int(c > x.sma50 and x.ema9 > x.ema21), f'{(c / x.sma50 - 1) * 100:+.1f}% vs 50 SMA']]
    pattern, level, low, pidx = None, None, None, None
    for back in (0, 1, 2):
        b = n - back
        if d.bounce.iat[b] and d.surge.iloc[max(0, b - r['surge_window']): b + 1].any():
            hi = int(np.argmax(d.high.iloc[max(0, b - 15): b + 1].values)) + max(0, b - 15)
            pattern, level, low, pidx = 'Bounce', float(d.high.iat[b]), float(d.low.iloc[hi: b + 1].min()), b
            break
        f = s.flag_at(d, b, r)
        if f:
            pattern, level, low, pidx = 'Flag', f['flag_high'], f['flag_low'], b
            fsurge = f['surge_idx']
            break
    if pattern == 'Flag':
        sv = [fsurge]
    elif pattern == 'Bounce':
        sv = [i for i in range(max(0, pidx - r['surge_window']), pidx + 1) if d.surge.iat[i]]
    else:
        sv = [i for i in range(max(0, n - r['surge_window']), n + 1) if d.surge.iat[i]]
    rows.append([int(bool(sv)), f'{day(sv[-1])} +{d.ret.iat[sv[-1]] * 100:.1f}%' if sv else f"none in {r['surge_window']} days"])
    if pattern == 'Bounce':
        rows.append([1, f'Bounce {day(pidx)}'])
    elif pattern == 'Flag':
        rows.append([1, f'Flag to {day(pidx)}'])
    else:
        rows.append([0, f'{(c / x.ema9 - 1) * 100:+.1f}% vs 9 EMA'])
    rows.append([int(r['adx_min'] <= x.adx <= r['adx_max']), f'{x.adx:.1f}'])
    rows.append([int(x.cvd > 0), '–' if pd.isna(x.cvd) else f'{x.cvd:+,.0f}'])
    trig = hit is not None and hit[0] == 'TRIGGERED'
    rows.append([1 if trig else (2 if pattern else 0), 'today' if trig else (f'needs close > {level:.2f}' if pattern else 'no pattern yet')])
    rows.append([int(bool(up)), 'yes' if up else 'no'])
    rows.append([int(bool(iwm_up)), 'yes' if iwm_up else 'no'])
    if low is None:   # no pattern: swing low since the highest high of the last 15 days
        hi = int(np.argmax(d.high.iloc[n - 15: n + 1].values)) + n - 15
        low = float(d.low.iloc[hi: n + 1].min())
    stop = s.stop_price(low, c, r)
    risk = c - stop
    g = s.grade(float(x.adx), r)
    mz = s.is_marubozu(x, r)
    return dict(n=None, d=str(d.date.iat[n].date()), c=r2(c), s=hit[0] if hit else None, p=pattern, lv=r2(level),
                pd=str(d.date.iat[pidx].date()) if pidx is not None else None,
                r=rows, e=r2(c), st=r2(stop), sp=round(risk / c * 100, 1), a=r2(c + r['add_at_R'] * risk),
                t3=r2(c + 3 * risk), g=g, mz=mz, rp=s.risk_for(g, mz and trig, r))


def check_json(tk, d, card):
    """Chart page data for the Check a stock tab: last 130 days, EMAs, markers, rule check and levels if bought now."""
    d = s.indicators(d.copy()).reset_index(drop=True)
    t = d.tail(130)
    day = lambda v: str(pd.Timestamp(v).date())
    marks = [dict(time=day(r.date), kind='surge') for r in t.itertuples() if r.surge]
    if card.get('pd'):
        marks.append(dict(time=card['pd'], kind='flag' if card['p'] == 'Flag' else 'bounce'))
    code = {1: 'ok', 0: 'no', 2: 'wait'}
    return dict(ticker=tk, name=card['n'], kind='check', close=card['c'], as_of=card['d'], state=card['s'], outside=bool(card.get('x')),
                score=sum(1 for x in card['r'] if x[0] == 1), total=len(card['r']),
                candles=[dict(time=day(r.date), open=r2(r.open), high=r2(r.high), low=r2(r.low), close=r2(r.close),
                              volume=int(r.volume)) for r in t.itertuples()],
                lines={k: [dict(time=day(r.date), value=r2(getattr(r, k))) for r in t.itertuples() if not pd.isna(getattr(r, k))]
                       for k in ('ema9', 'ema21', 'sma50')},
                markers=marks,
                checks=[[RULE_NAMES[i], x[1], code[x[0]]] for i, x in enumerate(card['r'])],
                levels=dict(entry=card['e'], stop=card['st'], target=card['t3'], add_at=card['a'], grade=card['g'],
                            risk_pct=card['rp'], setup=card['p'], marubozu=bool(card['mz'] and card['s'] == 'TRIGGERED'),
                            trigger=card['lv'], label='Entry now'))


def stock_stats(d):
    c = d.close
    if len(c) < 61:
        return None
    e9, e21, s50 = c.ewm(span=9, adjust=False).mean(), c.ewm(span=21, adjust=False).mean(), c.rolling(50).mean()
    x = c.iat[-1]
    return dict(close=float(x), r5=(x / c.iat[-6] - 1) * 100, r20=(x / c.iat[-21] - 1) * 100, r60=(x / c.iat[-61] - 1) * 100,
                up=bool(x > s50.iat[-1] and e9.iat[-1] > e21.iat[-1]))


def sub_sectors(prices, sectors, names, lists, min_stocks=4):
    """Per GICS sector: industries of the scanned stocks, with median returns, breadth and leaders."""
    try:
        ind = industries()
    except Exception as e:
        print('industry list failed:', e)
        return {}
    rows = []
    for t, d in prices.items():
        st = stock_stats(d)
        if st and sectors.get(t) in GICS_TO_ETF:
            rows.append(dict(ticker=t, sector=sectors[t], industry=ind.get(t, 'Other'), **st))
    df = pd.DataFrame(rows)
    out = {}
    for sec, g in df.groupby('sector'):
        small = g.industry.map(g.industry.value_counts()) < min_stocks
        g = g.assign(industry=g.industry.where(~small, 'Other'))
        subs = []
        for name, h in g.groupby('industry'):
            lead = h.sort_values('r20', ascending=False).head(3)
            subs.append(dict(name=name, n=len(h), r5=r2(h.r5.median()), r20=r2(h.r20.median()), r60=r2(h.r60.median()),
                             breadth=round(h.up.mean() * 100), state='Uptrend' if h.up.mean() >= 0.6 else 'Downtrend' if h.up.mean() <= 0.3 else 'Mixed',
                             leaders=[dict(ticker=r.ticker, name=names.get(r.ticker, ''), r20=r2(r.r20)) for r in lead.itertuples()],
                             on_lists=[dict(ticker=t, list=lists[t]) for t in h.ticker if t in lists]))
        subs.sort(key=lambda r: (r['name'] == 'Other', -(r['r20'] or 0)))
        out[GICS_TO_ETF[sec]] = dict(stocks=len(g), breadth=round(g.up.mean() * 100), r20=r2(g.r20.median()), subs=subs)
    return out


def earnings_dates(tickers):
    """{ticker: next earnings date 'YYYY-MM-DD'} from Yahoo's calendar; missing when Yahoo has none."""
    import yfinance as yf
    out = {}
    for t in tickers:
        try:
            ed = (yf.Ticker(t).calendar or {}).get('Earnings Date') or []
            ed = [pd.Timestamp(x) for x in ed if pd.Timestamp(x) >= pd.Timestamp.now().normalize() - pd.Timedelta(days=1)]
            if ed:
                out[t] = str(min(ed).date())
        except Exception as e:
            print('earnings failed', t, e)
        time.sleep(0.2)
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
    ap.add_argument('--scope', default='us', choices=['r2k', 'us'],
                    help='us = all US stocks, every sector (default), r2k = the Russell 2000 list in universe.csv only. '
                         'Either way only stocks with a market cap of $100M–10B are scanned. Sectors that did well in the '
                         'backtest are marked with a badge, not filtered')
    ap.add_argument('--local', help='folder of CSVs instead of downloading (no news)')
    ap.add_argument('--out', default=os.path.join(root, 'docs', 'data'))
    a = ap.parse_args()
    u = load_universe(root, 'r2k' if a.local else a.scope)
    u = u[~u.Ticker.isin(['nan', '-'])]
    n0 = len(u)
    u_all = u.copy()
    u = eligible(u)
    print(f'universe: {n0} stocks, {len(u)} pass the market-cap rule')
    mcaps = dict(zip(u.Ticker, pd.to_numeric(u.get('MarketCap'), errors='coerce'))) if 'MarketCap' in u else {}
    nsec = dict(zip(u.Ticker, u.NSector))
    inr2k = dict(zip(u.Ticker, u.InR2K)) if 'InR2K' in u else {}
    names = dict(zip(u.Ticker, u.Name.astype(str)))
    NASDAQ_TO_GICS = {'Technology': 'Information Technology', 'Finance': 'Financials', 'Basic Materials': 'Materials',
                      'Telecommunications': 'Communication'}
    sectors = {t: (x if x in GICS_TO_ETF else NASDAQ_TO_GICS.get(x, x)) for t, x in zip(u.Ticker, u.Sector.fillna('').astype(str))}
    tickers = sorted(set(u.Ticker))
    hist_path = os.path.join(a.out, 'history.json')
    hist = H.load(hist_path)
    tickers = sorted(set(tickers) | {t['ticker'] for t in hist['trades'] if t['status'] != 'closed'})
    extra = list(INDEXES) + list(SECTORS)
    if a.local:
        prices = {t: s.load_local(a.local, t) for t in tickers + extra}
        prices = {t: d for t, d in prices.items() if d is not None}
    else:
        prices = s.download(tickers + extra)
        # A run during US market hours would see an unfinished day: drop today's bar and use the last close
        ny = dt.datetime.now(ZoneInfo('America/New_York'))
        today = pd.Timestamp(ny.date())
        if ny.weekday() < 5 and ny.time() < dt.time(16, 15):
            prices = {t: d[d.date < today].reset_index(drop=True) for t, d in prices.items()}
            print('US market still open: using the previous close')
    mkt = {t: prices.pop(t) for t in extra if t in prices}
    data_all = prices
    up, m = s.market_up(mkt[s.RULES['market']])
    last = m.date.iat[-1]
    res = {'TRIGGERED': [], 'WAITING': [], 'FORMING': []}
    data = {}
    hits = {}
    for t, d in prices.items():
        if d['date'].iat[-1] != last:
            continue
        hit = s.check(t, d.copy())
        hits[t] = hit
        if hit:
            hit[1]['name'] = names.get(t, t)
            hit[1]['sector'] = sectors.get(t, '')
            hit[1]['nsector'] = nsec.get(t, '')
            hit[1]['core_sector'] = is_core(nsec.get(t, ''), inr2k.get(t, False))
            mc = mcaps.get(t)
            hit[1]['mcap'] = None if mc is None or pd.isna(mc) else float(mc)
            res[hit[0]].append(hit[1])
            data[t] = d
    iwm_up = 'IWM' in mkt and trend(mkt['IWM'])['state'] == 'Uptrend'
    if not up or (s.RULES['require_iwm'] and not iwm_up):
        res['TRIGGERED'] = []  # market rule: QQQ and IWM must both be in uptrends
    res['WAITING'].sort(key=lambda x: (not x['adx_ok'], x['trigger_above'] / x['close']))
    order = {'above': 0, 'between': 1, 'below': 2}
    res['FORMING'] = sorted(res['FORMING'], key=lambda x: (order.get(x.get('status'), 0), x.get('failed_bounce') is not None, -x['surge_gain_pct']))[:25]

    sec_state = {etf: trend(mkt[etf])['state'] for etf in SECTORS if etf in mkt}
    listed = res['TRIGGERED'] + res['WAITING'] + res['FORMING']
    ed = {} if a.local else earnings_dates([x['ticker'] for x in listed])
    for x in listed:
        etf = GICS_TO_ETF.get(x.get('sector', ''))
        x['sector_etf'] = etf
        x['sector_up'] = (sec_state.get(etf) == 'Uptrend') if etf else None
        x['iwm_up'] = iwm_up
        if x['ticker'] in ed:
            x['earnings'] = ed[x['ticker']]
            x['earnings_days'] = int(np.busday_count(last.date(), pd.Timestamp(ed[x['ticker']]).date()))

    os.makedirs(os.path.join(a.out, 'charts'), exist_ok=True)
    for f in glob.glob(os.path.join(a.out, 'charts', '*.json')):
        os.remove(f)
    for kind, lst in (('triggered', res['TRIGGERED']), ('waiting', res['WAITING']), ('forming', res['FORMING'])):
        for info in lst:
            cj = chart_json(info['ticker'], data[info['ticker']], info, kind, info['name'], up)
            json.dump(cj, open(os.path.join(a.out, 'charts', info['ticker'] + '.json'), 'w'), separators=(',', ':'))

    lists = {x['ticker']: k.title() for k in res for x in res[k]}
    # Lookup data: every scanned stock's rule check, for the "Check a stock" page
    cards = {}
    for t, d in prices.items():
        if d['date'].iat[-1] != last:
            continue
        try:
            mc = mcaps.get(t)
            card = rule_card(t, d, up, iwm_up, None if mc is None or pd.isna(mc) else float(mc), hits.get(t))
        except Exception as e:
            card = None
        if card:
            card['n'] = names.get(t, t)
            cards[t] = card
    # Stocks outside the scan rules (price, market cap, volume): download them too, for the lookup page only.
    # They never go on Triggered, Waiting or Forming.
    xprices = {}
    extras = [t for t in U.ALL if t not in cards and t not in prices]
    if extras and not a.local:
        print(f'lookup: downloading {len(extras)} stocks outside the scan rules')
        try:
            xp = s.download(extras)
        except Exception as e:
            print('lookup download failed:', e)
            xp = {}
        if ny.weekday() < 5 and ny.time() < dt.time(16, 15):
            xp = {t: d[d.date < today].reset_index(drop=True) for t, d in xp.items()}
        for t, d in xp.items():
            if d is None or len(d) == 0 or d['date'].iat[-1] != last:
                continue
            try:
                mc = U.ALL[t][1]
                card = rule_card(t, d, up, iwm_up, None if pd.isna(mc) else float(mc), None, r2k_ok=False)
            except Exception:
                card = None
            if card:
                card['n'] = re.sub(r'\s+(Common Stock|Common Shares|Ordinary Shares?|Class [A-C] |American Depositary|Depositary).*$', '', U.ALL[t][3])
                card['x'] = 1   # outside the scan rules
                cards[t] = card
                xprices[t] = d
    # Per-stock chart files go to lookup/ (not committed): the workflow force-pushes them to the lookup-data branch
    look_dir = os.path.join(root, 'lookup')
    os.makedirs(look_dir, exist_ok=True)
    for f in glob.glob(os.path.join(look_dir, '*.json')):
        os.remove(f)
    for t, card in cards.items():
        try:
            json.dump(check_json(t, prices[t] if t in prices else xprices[t], card), open(os.path.join(look_dir, t + '.json'), 'w'), separators=(',', ':'))
        except Exception as e:
            print('lookup chart failed', t, e)
    outside = {}   # ticker -> [price, market cap $B] for US stocks the scan skips, so the lookup page can say why
    for t, (px, mc, dv, _) in U.ALL.items():
        if t not in cards:
            outside[t] = [None if pd.isna(px) else round(float(px), 2), None if pd.isna(mc) else round(float(mc) / 1e9, 2)]
    if 'MarketCap' in u_all:
        for t, mc in zip(u_all.Ticker, pd.to_numeric(u_all.MarketCap, errors='coerce')):
            if t not in cards and t not in outside and not pd.isna(mc):
                outside[t] = [None, round(float(mc) / 1e9, 2)]
    json.dump(dict(as_of=str(last.date()), stocks=sorted(cards), outside=outside),
              open(os.path.join(a.out, 'lookup.json'), 'w'), separators=(',', ':'))
    subs = sub_sectors(prices, sectors, names, lists)
    idx = [dict(ticker=t, name=n, **trend(mkt[t])) for t, n in INDEXES.items() if t in mkt]
    sec = sorted([dict(ticker=t, name=n, **trend(mkt[t]), small_caps=subs.get(t)) for t, n in SECTORS.items() if t in mkt], key=lambda r: -(r['r20'] or 0))
    out = dict(as_of=str(last.date()), built=dt.datetime.now(dt.timezone.utc).isoformat(timespec='minutes'),
               market=s.RULES['market'], market_uptrend=up, scanned=len(prices), indexes=idx, sectors=sec, **res)
    out['iwm_uptrend'] = iwm_up
    q = mkt[s.RULES['idle']].close
    sma = q.rolling(s.RULES['idle_sma']).mean().iat[-1]
    out['idle'] = dict(ticker=s.RULES['idle'], close=r2(q.iat[-1]), sma200=r2(sma),
                       hold=s.RULES['idle'] if not pd.isna(sma) and q.iat[-1] > sma else 'Cash')
    H.add_signals(hist, res['TRIGGERED'], out['as_of'], dict(iwm_up=iwm_up))
    for t in hist['trades']:
        if t['status'] != 'closed' and t['ticker'] in data_all:
            H.follow(t, s.indicators(data_all[t['ticker']].copy()))
    hist['summary'] = H.summary(hist)
    hist['built'] = out['built']
    json.dump(hist, open(hist_path, 'w'), indent=1)
    out['history'] = hist['summary']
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

    lines = [f'Swing screener {out["as_of"]}', f"QQQ uptrend: {'YES' if up else 'NO - no new longs'}",
             f"IWM uptrend: {'YES' if iwm_up else 'NO - no new longs'}", f"Idle money: {out['idle']['hold']}", '']
    for k in res:
        lines.append(f'{k} ({len(res[k])}): ' + ', '.join(x['ticker'] for x in res[k]))
    site = os.environ.get('SITE_URL')
    if site:
        lines.append('\n' + site)
    s.telegram('\n'.join(lines))


if __name__ == '__main__':
    main()
