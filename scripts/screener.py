"""
yx swing screener: checks every stock in a universe file against the 26 Dec 2026 swing rules.

Run after the US close:
    python screener.py                    # downloads prices from Yahoo Finance
    python screener.py --local data_dir   # uses CSV files instead (for testing)

Outputs:
    results.json  - all three lists, for your GitHub Pages scanner
    results.md    - the same, readable
    Telegram message, if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID are set

Lists:
    TRIGGERED  - every rule passed today, CVD included: buy at tomorrow's open
    WAITING    - bounce candle or tight flag in the last 3 days: needs a close above its high on 1.5x volume
Setups: Bounce (dip to the 9/21 EMA after a surge) and Flag (3-10 tight days after a surge, range within 15%).
A trigger candle that is a marubozu (green, body 80%+ of the range) adds 1% risk.
    FORMING    - recent volume surge, in an uptrend, not yet at the 9/21 EMA
"""
import argparse, json, os, sys, datetime as dt
import numpy as np, pandas as pd

RULES = dict(cvd_mode='EMA', cvd_period=21, require_cvd=True,
             min_price=2.0, max_price=50.0, min_dollar_vol=1_000_000, min_share_vol=200_000,
             surge_window=6, surge_vol_x=3.0, surge_min=0.10, surge_max=0.25,
             adx_min=30, adx_max=50, trig_vol_x=1.5, min_stop=0.12, max_stop=0.20,
             risk_a=4.0, risk_b=2.0, a_adx_max=40, marubozu_body=0.80, marubozu_bonus=1.0,
             flag_min=3, flag_max=10, flag_range=0.15, flag_over_surge=0.03, max_hold=20, add_at_R=1.0, max_open=10, max_week=5, require_iwm=True,
             market='QQQ', idle='QQQ', idle_sma=200)


def grade(adx, r=RULES):
    """A setup = ADX 30-40 (risk 4%); B setup = ADX 40-50 (risk 2%); outside 30-50 = no grade (None)."""
    if r['adx_min'] <= adx <= r['a_adx_max']:
        return 'A'
    if r['a_adx_max'] < adx <= r['adx_max']:
        return 'B'
    return None


def flag_at(d, i, r=RULES):
    """Tight flag ending on bar i: 3-10 days after the latest surge, whole range within 15% of the close,
    every close above the 21 EMA, flag high no more than 3% above the surge day's high, uptrend on bar i."""
    if i < 25 or not (d.close.iat[i] > d.sma50.iat[i] and d.ema9.iat[i] > d.ema21.iat[i]):
        return None
    surges = [k for k in range(max(1, i - 20), i + 1) if d.surge.iat[k]]
    if not surges:
        return None
    ls = surges[-1]
    k = i - ls
    if not (r['flag_min'] <= k <= r['flag_max']):
        return None
    w = d.iloc[ls + 1: i + 1]
    hh, ll = float(w.high.max()), float(w.low.min())
    rng = (hh - ll) / float(d.close.iat[i])
    if rng > r['flag_range'] or (w.close < w.ema21).any() or hh > float(d.high.iat[ls]) * (1 + r['flag_over_surge']):
        return None
    return dict(surge_idx=ls, flag_high=hh, flag_low=ll, flag_days=k, flag_range_pct=round(rng * 100, 1))


def is_marubozu(x, r=RULES):
    rg = float(x.high - x.low)
    return bool(rg > 0 and x.close > x.open and (x.close - x.open) >= r['marubozu_body'] * rg)


def risk_for(g, maru=False, r=RULES):
    base = {'A': r['risk_a'], 'B': r['risk_b']}.get(g)
    return None if base is None else base + (r['marubozu_bonus'] if maru else 0.0)


def stop_price(swing_low, entry, r=RULES):
    """Lower of (swing low x 0.995) and 12% below entry, but never more than 20% below entry."""
    return max(min(swing_low * 0.995, entry * (1 - r['min_stop'])), entry * (1 - r['max_stop']))


def indicators(d):
    c, h, l, v = d.close, d.high, d.low, d.volume
    d['ema9'] = c.ewm(span=9, adjust=False).mean()
    d['ema21'] = c.ewm(span=21, adjust=False).mean()
    d['sma50'] = c.rolling(50).mean()
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / 14, adjust=False).mean()
    up, dn = h.diff(), -l.diff()
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=d.index)
    mdm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=d.index)
    pdi = 100 * pdm.ewm(alpha=1 / 14, adjust=False).mean() / atr
    mdi = 100 * mdm.ewm(alpha=1 / 14, adjust=False).mean() / atr
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    d['adx'] = dx.ewm(alpha=1 / 14, adjust=False).mean()
    d['vol20'] = v.rolling(20).mean()
    d['vol50'] = v.rolling(50).mean()
    d['dvol20'] = (c * v).rolling(20).mean()
    d['ret'] = c / c.shift() - 1
    r = RULES
    # CVD, same formula as the TradingFinder "CVD Divergence Oscillator": volume split by where the close sits in the day's range
    rng = (h - l).replace(0, np.nan)
    delta = (v * ((c - l) - (h - c)) / rng).fillna(0)
    d['cvd'] = delta.ewm(span=r['cvd_period'], adjust=False).mean() if r['cvd_mode'] == 'EMA' else delta.rolling(r['cvd_period']).sum()
    d['surge'] = (v >= r['surge_vol_x'] * d.vol50) & d.ret.between(r['surge_min'], r['surge_max'])
    d['bounce'] = (((l <= d.ema9 * 1.01) & (c > d.ema9)) | ((l <= d.ema21 * 1.01) & (c > d.ema21))) \
        & (c > d.sma50) & (d.ema9 > d.ema21)
    return d


def market_up(d):
    d = indicators(d.copy())
    x = d.iloc[-1]
    return bool(x.close > x.sma50 and x.ema9 > x.ema21), d


def check(tk, d, r=RULES):
    """Return (list_name, info) or None, judged on the last bar."""
    if len(d) < 80:
        return None
    d = indicators(d)
    n = len(d) - 1
    x = d.iloc[n]
    if not (r['min_price'] <= x.close <= r['max_price']):
        return None
    if not (d.dvol20.iat[n - 1] >= r['min_dollar_vol']):
        return None
    if not (d.vol20.iat[n - 1] >= r['min_share_vol']):
        return None
    if not (x.close > x.sma50 and x.ema9 > x.ema21):
        return None
    info = dict(ticker=tk, close=round(float(x.close), 2), adx=round(float(x.adx), 1),
                cvd=round(float(x.cvd), 0) if not pd.isna(x.cvd) else None, cvd_ok=bool(x.cvd > 0))
    # TRIGGERED: a bounce 1-3 bars ago, today closes above its high on 1.5x volume
    for back in (1, 2, 3):
        b = n - back
        if not d.bounce.iat[b]:
            continue
        surge_ok = d.surge.iloc[max(0, b - r['surge_window']): b + 1].any()
        if not surge_ok:
            continue
        if x.close > d.high.iat[b] and x.volume >= r['trig_vol_x'] * x.vol20 and r['adx_min'] <= x.adx <= r['adx_max'] \
                and (x.cvd > 0 or not r['require_cvd']):
            hi_idx = int(np.argmax(d.high.iloc[max(0, b - 15): b + 1].values)) + max(0, b - 15)
            swing_low = float(d.low.iloc[hi_idx: b + 1].min())
            stop = stop_price(swing_low, float(x.close), r)
            risk_ps = float(x.close) - stop
            info.update(bounce_date=str(d.date.iat[b].date()), bounce_high=round(float(d.high.iat[b]), 2),
                        swing_low=round(swing_low, 4), stop=round(stop, 2), stop_pct=round(risk_ps / float(x.close) * 100, 1),
                        target_3R=round(float(x.close) + 3 * risk_ps, 2),
                        add_at=round(float(x.close) + r['add_at_R'] * risk_ps, 2),
                        grade=grade(float(x.adx), r), marubozu=is_marubozu(x, r), setup='Bounce',
                        risk_pct=risk_for(grade(float(x.adx), r), is_marubozu(x, r), r),
                        trig_vol_x=round(float(x.volume / x.vol20), 1),
                        note='Est. from today\'s close: recalc the stop from your actual fill (12–20% below entry, or the swing low in between).')
            return 'TRIGGERED', info
    # TRIGGERED (flag): a tight flag ended 1-3 bars ago and today closes above its high on 1.5x volume
    for back in (1, 2, 3):
        f = flag_at(d, n - back, r)
        if not f:
            continue
        if x.close > f['flag_high'] and x.volume >= r['trig_vol_x'] * x.vol20 and r['adx_min'] <= x.adx <= r['adx_max'] \
                and (x.cvd > 0 or not r['require_cvd']):
            stop = stop_price(f['flag_low'], float(x.close), r)
            risk_ps = float(x.close) - stop
            g, mz = grade(float(x.adx), r), is_marubozu(x, r)
            info.update(setup='Flag', bounce_date=str(d.date.iat[n - back].date()), bounce_high=round(f['flag_high'], 2),
                        surge_date=str(d.date.iat[f['surge_idx']].date()), flag_days=f['flag_days'], flag_range_pct=f['flag_range_pct'],
                        swing_low=round(f['flag_low'], 4), stop=round(stop, 2), stop_pct=round(risk_ps / float(x.close) * 100, 1),
                        target_3R=round(float(x.close) + 3 * risk_ps, 2), add_at=round(float(x.close) + r['add_at_R'] * risk_ps, 2),
                        grade=g, marubozu=mz, risk_pct=risk_for(g, mz, r), trig_vol_x=round(float(x.volume / x.vol20), 1),
                        note='Est. from today\'s close: recalc the stop from your actual fill (12–20% below entry, or the flag low in between).')
            return 'TRIGGERED', info
    # WAITING: bounce in the last 0-2 bars (could still trigger), with a recent surge
    for back in (0, 1, 2):
        b = n - back
        if d.bounce.iat[b] and d.surge.iloc[max(0, b - r['surge_window']): b + 1].any():
            entry = float(d.high.iat[b])
            hi_idx = int(np.argmax(d.high.iloc[max(0, b - 15): b + 1].values)) + max(0, b - 15)
            swing_low = float(d.low.iloc[hi_idx: b + 1].min())
            stop = stop_price(swing_low, entry, r)
            info.update(stop=round(stop, 2), stop_pct=round((entry - stop) / entry * 100, 1),
                        target_3R=round(entry + 3 * (entry - stop), 2), swing_low=round(swing_low, 4),
                        add_at=round(entry + r['add_at_R'] * (entry - stop), 2),
                        grade=grade(float(x.adx), r), risk_pct=risk_for(grade(float(x.adx), r), False, r), setup='Bounce')
            info.update(bounce_date=str(d.date.iat[b].date()), trigger_above=round(float(d.high.iat[b]), 2),
                        need_volume=int(r['trig_vol_x'] * x.vol20),
                        adx_ok=bool(r['adx_min'] <= x.adx <= r['adx_max']))
            return 'WAITING', info
    # WAITING (flag): a tight flag ending in the last 0-2 bars, not yet closed above its high on volume
    for back in (0, 1, 2):
        f = flag_at(d, n - back, r)
        if not f:
            continue
        entry = f['flag_high']
        stop = stop_price(f['flag_low'], entry, r)
        g = grade(float(x.adx), r)
        info.update(setup='Flag', bounce_date=str(d.date.iat[n - back].date()), trigger_above=round(entry, 2),
                    surge_date=str(d.date.iat[f['surge_idx']].date()), flag_days=f['flag_days'], flag_range_pct=f['flag_range_pct'],
                    stop=round(stop, 2), stop_pct=round((entry - stop) / entry * 100, 1), swing_low=round(f['flag_low'], 4),
                    target_3R=round(entry + 3 * (entry - stop), 2), add_at=round(entry + r['add_at_R'] * (entry - stop), 2),
                    grade=g, risk_pct=risk_for(g, False, r), need_volume=int(r['trig_vol_x'] * x.vol20),
                    adx_ok=bool(r['adx_min'] <= x.adx <= r['adx_max']))
        return 'WAITING', info
    # FORMING: surge in the last 6 days, uptrend, not yet back at the EMAs
    if d.surge.iloc[n - r['surge_window']: n + 1].any():
        sidx = int(np.where(d.surge.iloc[n - r['surge_window']: n + 1].values)[0][-1]) + n - r['surge_window']
        e9, e21, c = float(x.ema9), float(x.ema21), float(x.close)
        status = 'above' if c > e9 * 1.01 else ('between' if c > e21 else 'below')
        failed = [str(d.date.iat[i].date()) for i in range(sidx, n - 2) if d.bounce.iat[i]]
        info.update(surge_date=str(d.date.iat[sidx].date()), surge_gain_pct=round(float(d.ret.iat[sidx]) * 100, 1),
                    pct_above_ema9=round((c / e9 - 1) * 100, 1), ema9=round(e9, 2), ema21=round(e21, 2),
                    status=status, failed_bounce=failed[-1] if failed else None)
        return 'FORMING', info
    return None


def load_local(folder, tk):
    p = os.path.join(folder, f'{tk}.csv')
    if not os.path.exists(p):
        return None
    d = pd.read_csv(p)
    d.columns = [c.lower() for c in d.columns]
    d['date'] = pd.to_datetime(d['date'], utc=True).dt.tz_localize(None)
    return d.sort_values('date').reset_index(drop=True)


def download(tickers):
    import yfinance as yf
    out = {}
    for i in range(0, len(tickers), 150):
        ch = tickers[i:i + 150]
        data = yf.download(ch, period='1y', interval='1d', progress=False, auto_adjust=True, group_by='ticker', threads=True)
        for t in ch:
            try:
                x = data[t].dropna()
            except Exception:
                continue
            if len(x) < 80:
                continue
            x = x.reset_index().rename(columns=str.lower)
            out[t] = x[['date', 'open', 'high', 'low', 'close', 'volume']]
    return out


def telegram(text):
    tok, chat = os.environ.get('TELEGRAM_TOKEN'), os.environ.get('TELEGRAM_CHAT_ID')
    if not tok or not chat:
        return
    import urllib.request, urllib.parse
    data = urllib.parse.urlencode({'chat_id': chat, 'text': text[:4000]}).encode()
    urllib.request.urlopen(f'https://api.telegram.org/bot{tok}/sendMessage', data=data, timeout=30)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--universe', default='universe.csv', help='CSV with a Ticker column (e.g. the iShares IWM holdings)')
    ap.add_argument('--local', help='folder of CSVs instead of downloading')
    ap.add_argument('--out', default='.')
    a = ap.parse_args()
    u = pd.read_csv(a.universe)
    tickers = sorted({str(t).replace('.', '-').replace(' ', '-') for t in u['Ticker'] if str(t) not in ('nan', '-')})
    if a.local:
        prices = {t: load_local(a.local, t) for t in tickers}
        prices = {t: d for t, d in prices.items() if d is not None}
        mkt = load_local(a.local, RULES['market'])
    else:
        prices = download(tickers + [RULES['market']])
        mkt = prices.pop(RULES['market'], None)
    up, m = market_up(mkt)
    asof = str(m.date.iat[-1].date())
    res = {'TRIGGERED': [], 'WAITING': [], 'FORMING': []}
    for t, d in prices.items():
        if d['date'].iat[-1] != m.date.iat[-1]:
            continue  # stale data
        hit = check(t, d.copy())
        if hit:
            res[hit[0]].append(hit[1])
    if not up:
        res['TRIGGERED'] = []  # market rule: no new longs
    res['FORMING'] = sorted(res['FORMING'], key=lambda x: -x['surge_gain_pct'])[:25]
    out = dict(as_of=asof, market=RULES['market'], market_uptrend=up, scanned=len(prices), **res)
    json.dump(out, open(os.path.join(a.out, 'results.json'), 'w'), indent=1)
    lines = [f'Swing screener {asof}', f"QQQ uptrend: {'YES' if up else 'NO - no new longs'}", f'Scanned {len(prices)} stocks', '']
    lines.append(f"TRIGGERED ({len(res['TRIGGERED'])}) - every rule passed, buy at tomorrow's open:")
    for x in res['TRIGGERED']:
        lines.append(f"  {x['ticker']} [{x.get('setup', '')} · {x.get('grade') or 'no'} grade, {x.get('risk_pct') or '-'}% risk{' · marubozu' if x.get('marubozu') else ''}] close {x['close']} | stop ~{x['stop']} (-{x['stop_pct']}%) | add at {x.get('add_at')} | 3R {x['target_3R']} | ADX {x['adx']} | vol {x['trig_vol_x']}x")
    lines.append('')
    lines.append(f"WAITING ({len(res['WAITING'])}) - need a close above the bounce high on 1.5x volume:")
    for x in res['WAITING']:
        lines.append(f"  {x['ticker']} [{x.get('setup', 'Bounce')}] close {x['close']} | trigger > {x['trigger_above']} | vol > {x['need_volume']:,} | ADX {x['adx']}{'' if x['adx_ok'] else ' (outside 30-50)'}")
    lines.append('')
    lines.append(f"FORMING ({len(res['FORMING'])}) - recent surge, wait for a pullback to the 9/21 EMA:")
    for x in res['FORMING']:
        lines.append(f"  {x['ticker']} close {x['close']} | surge +{x['surge_gain_pct']}% on {x['surge_date']} | {x['pct_above_ema9']}% above 9 EMA")
    text = '\n'.join(lines)
    open(os.path.join(a.out, 'results.md'), 'w').write(text)
    print(text)
    telegram(text)


if __name__ == '__main__':
    main()
