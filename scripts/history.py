"""
Signal history: every Triggered signal the screener produces is saved and followed day by day with the
rulebook's exits, so the site keeps a live track record (docs/data/history.json).

Rules applied (same as the backtest):
- Entry at the next day's open after the signal.
- Stop = lower of (swing low x 0.995) and (fill x 0.88), but no lower than fill x 0.80, set from the actual fill.
- Add to winners: at fill + 1R, buy the same number of shares again and move the stop on everything to the fill.
- Sell half of everything at fill + 3R; then the stop on the rest moves to fill + 1R.
- A close below the 21 EMA, or 20 trading days held, sells the rest at the next open.
- Results are in R of the first lot's risk, so a trade with an add can make more than 3R.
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
                                   grade=x.get('grade'), risk_pct=x.get('risk_pct'), setup=x.get('setup', 'Bounce'), marubozu=x.get('marubozu'), iwm_up=extra.get('iwm_up'), sector=x.get('sector', ''), sector_up=x.get('sector_up'), cvd=x.get('cvd'),
                                   earnings_days=x.get('earnings_days'), status='pending', exits=[]))


def follow(t, d):
    """Rebuild one trade's path from its signal date with the daily bars in d (indicators already added)."""
    d = d[d.date > pd.Timestamp(t['signal_date'])].reset_index(drop=True)
    if d.empty:
        t['status'] = 'pending'
        return t
    fill = float(d.open.iat[0])
    sl = t.get('swing_low') or t.get('est_stop') or fill * 0.88
    stop0 = max(min(float(sl) * 0.995 if t.get('swing_low') else float(sl), fill * 0.88), fill * 0.80)
    stop, risk = stop0, fill - stop0
    target, add_lvl = fill + 3 * risk, fill + risk
    lots = [[1.0, fill]]                      # [quantity, price]; the first lot is 1 unit
    pnl, exits, half, added, exit_next = 0.0, [], False, None, None
    def sell(frac, px):
        nonlocal pnl
        for lot in lots:
            q = lot[0] * frac
            pnl += q * (px - lot[1]); lot[0] -= q
    for i in range(len(d)):
        r = d.iloc[i]
        day = str(r.date.date())
        if exit_next:
            sell(1.0, float(r.open)); exits.append(dict(date=day, reason=exit_next, price=round(float(r.open), 2), part=1.0))
            break
        if r.low <= stop:
            px = min(float(r.open), stop)
            sell(1.0, px); exits.append(dict(date=day, reason='Stop at +1R' if half else ('Stop at entry' if added else 'Stop'), price=round(px, 2), part=1.0))
            break
        if added is None and not half and r.high >= add_lvl:
            px = max(float(r.open), add_lvl)
            lots.append([1.0, px]); added = dict(date=day, price=round(px, 2)); stop = max(stop, fill)
        if not half and r.high >= target:
            px = max(float(r.open), target)
            sell(0.5, px); exits.append(dict(date=day, reason='Half at 3R', price=round(px, 2), part=0.5))
            half, stop = True, max(stop, fill + risk)
        if r.close < r.ema21:
            exit_next = 'Close below 21 EMA'
        elif i + 1 >= 20:
            exit_next = '20 days'
    held = sum(l[0] for l in lots)
    last = float(d.close.iat[-1])
    t.update(fill=round(fill, 2), fill_date=str(d.date.iat[0].date()), stop=round(stop0, 2), add_at=round(add_lvl, 2),
             added=added, target_3R=round(target, 2), exits=exits, days=len(d),
             status='closed' if held < 1e-9 else 'open', last_close=round(last, 2),
             result_R=round(pnl / risk, 2) if held < 1e-9 else None,
             open_R=round((pnl + sum(l[0] * (last - l[1]) for l in lots)) / risk, 2) if held > 1e-9 else None)
    return t


def summary(hist):
    closed = [t for t in hist['trades'] if t['status'] == 'closed' and t.get('result_R') is not None]
    rs = [t['result_R'] for t in closed]
    return dict(signals=len(hist['trades']), closed=len(closed), open=sum(t['status'] == 'open' for t in hist['trades']),
                pending=sum(t['status'] == 'pending' for t in hist['trades']),
                win_rate=round(sum(r > 0 for r in rs) / len(rs) * 100) if rs else None,
                avg_R=round(sum(rs) / len(rs), 2) if rs else None, total_R=round(sum(rs), 2) if rs else None)
