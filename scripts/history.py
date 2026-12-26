"""
Signal history: every Triggered signal the screener produces is saved and followed day by day with the
rulebook's exits, so the site keeps a live track record (docs/data/history.json).

Rules applied (same as the backtest):
- Entry at the next day's open after the signal.
- Stop = lower of (swing low x 0.995) and (fill x 0.88), but no lower than fill x 0.80, set from the actual fill.
- Sell half at fill + 3R; then the stop on the rest moves to fill + 1R.
- A close below the 21 EMA, or 30 trading days held, sells the rest at the next open.
- If a day's range touches both the stop and the target, the stop is assumed first (conservative).
"""
import json, os
import pandas as pd


def load(path):
    try:
        return json.load(open(path))
    except Exception:
        return {'trades': []}


def add_signals(hist, triggered, as_of, extra):
    have = {(t['ticker'], t['signal_date']) for t in hist['trades']}
    for x in triggered:
        key = (x['ticker'], as_of)
        if key in have:
            continue
        hist['trades'].append(dict(ticker=x['ticker'], name=x.get('name', ''), signal_date=as_of, signal_close=x['close'],
                                   swing_low=x.get('swing_low'), est_stop=x.get('stop'), adx=x.get('adx'),
                                   iwm_up=extra.get('iwm_up'), sector=x.get('sector', ''), sector_up=x.get('sector_up'), cvd=x.get('cvd'),
                                   earnings_days=x.get('earnings_days'), status='pending', exits=[]))


def _r(exits, fill, risk):
    if not exits:
        return None
    return round(sum(e['part'] * (e['price'] - fill) for e in exits) / risk, 2)


def follow(t, d):
    """Rebuild one trade's path from its signal date with the daily bars in d (indicators already added)."""
    d = d[d.date > pd.Timestamp(t['signal_date'])].reset_index(drop=True)
    if d.empty:
        t['status'] = 'pending'
        return t
    fill = float(d.open.iat[0])
    sl = t.get('swing_low') or t.get('est_stop') or fill * 0.88
    stop = max(min(float(sl) * 0.995 if t.get('swing_low') else float(sl), fill * 0.88), fill * 0.80)
    risk = fill - stop
    target = fill + 3 * risk
    exits, left, half, exit_next = [], 1.0, False, None
    for i in range(len(d)):
        r = d.iloc[i]
        day = str(r.date.date())
        if exit_next:
            exits.append(dict(date=day, reason=exit_next, price=round(float(r.open), 2), part=left)); left = 0
            break
        if r.low <= stop:
            px = min(float(r.open), stop)
            exits.append(dict(date=day, reason='Stop at +1R' if half else 'Stop', price=round(px, 2), part=left)); left = 0
            break
        if not half and r.high >= target:
            exits.append(dict(date=day, reason='Half at 3R', price=round(max(float(r.open), target), 2), part=0.5))
            left, half, stop = 0.5, True, fill + risk
        if r.close < r.ema21:
            exit_next = 'Close below 21 EMA'
        elif i + 1 >= 30:
            exit_next = '30 days'
    last = float(d.close.iat[-1])
    t.update(fill=round(fill, 2), fill_date=str(d.date.iat[0].date()), stop=round(stop if not half else fill - risk, 2),
             target_3R=round(target, 2), exits=exits, days=len(d),
             status='closed' if left == 0 else 'open', last_close=round(last, 2),
             result_R=_r(exits, fill, risk) if left == 0 else None,
             open_R=round((sum(e['part'] * (e['price'] - fill) for e in exits) + left * (last - fill)) / risk, 2) if left else None)
    return t


def summary(hist):
    closed = [t for t in hist['trades'] if t['status'] == 'closed' and t.get('result_R') is not None]
    rs = [t['result_R'] for t in closed]
    return dict(signals=len(hist['trades']), closed=len(closed), open=sum(t['status'] == 'open' for t in hist['trades']),
                pending=sum(t['status'] == 'pending' for t in hist['trades']),
                win_rate=round(sum(r > 0 for r in rs) / len(rs) * 100) if rs else None,
                avg_R=round(sum(rs) / len(rs), 2) if rs else None, total_R=round(sum(rs), 2) if rs else None)
