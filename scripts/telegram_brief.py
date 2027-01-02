"""Two Telegram messages for the yx Screener.

  python scripts/telegram_brief.py            pre-market brief, run by scripts/day_scans.sh an hour before the US open
  weekly(...)                                 Saturday report, called by telegram_bot.py

The repository and its logs are public, so nothing here prints the stocks you follow.
"""
import datetime as dt, html, json, os, subprocess, sys, tempfile, urllib.request, uuid
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import telegram_bot as B
from telegram_bot import ET_, SGT, UTC, esc

DATA = os.path.join(B.ROOT, 'docs', 'data')
SITE = os.environ.get('SITE_URL', 'https://yixiantan05.github.io/screener/')
load = lambda f: json.load(open(os.path.join(DATA, f)))
link = lambda t, u: f'<a href="{html.escape(u)}">{esc(t)}</a>'
trading = lambda d: d.weekday() < 5 and str(d) not in B.HOLIDAYS


def last_session(d):
    """The last trading day before d."""
    d -= dt.timedelta(days=1)
    while not trading(d):
        d -= dt.timedelta(days=1)
    return d


def premarket(sym):
    """Latest price including pre-market, and its change from the last regular close. None if it hasn't traded since."""
    r = json.loads(B.get(f'https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=5d&interval=5m&includePrePost=true'))['chart']['result'][0]
    m, q = r['meta'], r['indicators']['quote'][0].get('close') or []
    last = next(((t, c) for t, c in zip(reversed(r.get('timestamp') or []), reversed(q)) if c), None)
    if not last or last[0] < m['regularMarketTime']:
        return None
    return last[1], (last[1] / m['regularMarketPrice'] - 1) * 100


def last_day(sym, day):
    """The index's % change on that trading day, or None if it can't be found."""
    try:
        r = json.loads(B.get(f'https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=1mo&interval=1d'))['chart']['result'][0]
        rows = [(str(dt.datetime.fromtimestamp(t, ET_).date()), c) for t, c in zip(r['timestamp'], r['indicators']['quote'][0]['close']) if c]
        i = [d for d, _ in rows].index(day)
        return (rows[i][1] / rows[i - 1][1] - 1) * 100 if i else None
    except Exception as e:
        print('Index day change:', type(e).__name__)
        return None


def headlines(now):
    items = []
    for name, url in B.FEEDS:
        try:
            items += B.feed(name, B.get(url))
        except Exception as e:
            print(f'{name}: failed ({type(e).__name__})')
    items = [i for i in items if dt.timedelta(hours=-1) <= now - i['time'] <= dt.timedelta(hours=18)]
    return pick(items), bool(items)


def pick(items):
    """The big stories first, then others that at least 3 outlets ran and that are about markets or policy."""
    big, more = [], []
    for g in B.groups(items):
        ok = [i for i in g['items'] if not B.JUNK.search(i['title'])]
        if not ok:
            continue
        n, t = len({i['source'].lower() for i in ok}), ' | '.join(i['title'] for i in ok)
        row = (n, ok[0], min(i['time'] for i in ok))
        if B.kind_of(g):
            big.append(row)
        elif n >= 3 and (B.INDEX.search(t) or B.POLICY.search(t) or B.MARKET.search(t)):
            more.append(row)
    key = lambda r: -r[0]
    return (sorted(big, key=key) + sorted(more, key=key))[:4]


def why_not(g):
    f, c = g.get('float'), g['change']
    out = [] if 2 <= g['price'] <= 20 else ['price']
    out += [] if 10 <= c <= 50 else ['up too much' if c > 50 else 'up too little']
    out += ['float unknown'] if not f else ['float'] if f >= 20e6 else []
    out += [] if g['pillars'].get('rvol') else ['volume']
    return out


def brief(now, mine, test=False):
    ny, s, parts = now.astimezone(ET_), load('swing.json'), []
    open_ = dt.datetime.combine(ny.date(), dt.time(9, 30), ET_)
    left = int((open_ - now).total_seconds() // 60)
    when = 'The US market opens in about 1 hour' if 50 <= left <= 70 else f'The US market opens in {left} minutes' if 0 < left < 180 else 'The US market is already open' if trading(ny.date()) and 0 >= left > -390 else 'Test message: the US market is not about to open'
    parts.append(f"<b>Pre-market brief · {now.astimezone(SGT):%a} {now.astimezone(SGT).day} {now.astimezone(SGT):%b}</b>\n{when}")

    on, _ = B.market_line(s)
    want = str(last_session(ny.date()))
    parts.append(f"<b>Market filter: {'ON' if on else 'OFF, no new swing trades'}</b>\n<b>IWM in an uptrend? {'Yes' if s.get('iwm_uptrend') else 'No'}</b>\nTrends are as of the {s['as_of']} close"
                 + ('' if s['as_of'] >= want else f'. The {want} scan has not finished, so this may be out of date'))

    ix = {x['ticker']: x for x in s['indexes']}
    for tk, name, fut in (('SPY', 'S&P 500', 'ES=F'), ('QQQ', 'Nasdaq 100', 'NQ=F'), ('IWM', 'Russell 2000', 'RTY=F')):
        x = ix[tk]
        gap = (x['close'] / x['sma50'] - 1) * 100
        t = f"<b>{esc(name)} ({tk}): {x['state'].lower()}</b>\n"
        day = last_day(tk, s['as_of'])
        t += f"Closed ${x['close']:.2f}" + (f', {day:+.1f}% on the day' if day is not None else '') + f"\n{x['r5']:+.1f}% in 5 days, {x['r20']:+.1f}% in 20 days\n"
        t += f"{abs(gap):.1f}% {'above' if gap > 0 else 'below'} its 50 SMA (${x['sma50']:.2f}), 9 EMA {'above' if x['ema9'] > x['ema21'] else 'below'} 21 EMA\n"
        try:
            p, ch, at = B.quote(fut)
            t += f'Futures now: {ch:+.1f}%' if now - at < dt.timedelta(hours=2) else 'Futures now: no live price'
        except Exception as e:
            print(f'{name} futures: {type(e).__name__}'); t += 'Futures now: no live price'
        parts.append(t)
    try:
        p, ch, at = B.quote('^VIX')
        parts.append(f"<b>VIX (fear gauge)</b>: {p:.1f}" + (f', {ch:+.0f}%' if abs(ch) >= .5 else '') + ('' if now - at < dt.timedelta(hours=2) else ' at the last close'))
    except Exception:
        pass

    sec = sorted(s['sectors'], key=lambda x: -(x['r20'] or 0))
    sl = lambda x: f"{esc(x['name'])} {x['r20']:+.1f}% ({x['state'].lower()})"
    parts.append('<b>Leading sectors, last 20 days</b>\n' + '\n'.join(f'{i}. {sl(x)}' for i, x in enumerate(sec[:3], 1)) + f'\nWeakest: {sl(sec[-1])}')

    ev = [(e, n) for e, n in B.EVENTS if now <= e <= now + dt.timedelta(hours=24)]
    # the 8:30am reports come out just as the brief is sent
    ev += [(e, n) for e, n in B.EVENTS if dt.timedelta(0) < now - e <= dt.timedelta(hours=1)]
    parts.append("<b>Tonight's big events</b>\n" + ('\n'.join(f'{B.when_sg(e)}: {n}' + (' (just released)' if e < now else '') for e, n in ev) or 'No Fed, CPI or jobs report'))

    news, up = headlines(now)
    parts.append('<b>Big news</b>\n' + ('\n'.join(f"• {link(i['title'], i['url'])}\n   {esc(i['source'])}, first reported {B.when_sg(t)}" for _, i, t in news) or ('Nothing big enough in the last 18 hours' if up else 'The news feeds did not load')))

    try:
        d = load('day.json')
        fresh = d['day'] == str(ny.date()) and d['session'] == 'pre-market'
        g = sorted((x for x in d['gappers'] if x['price'] >= 1), key=lambda x: -x['change'])
        if (fresh or test) and g:
            row = lambda x: f"<b>{esc(x['ticker'])}</b> ${x['price']:.2f}, {x['change']:+.0f}%" + (f", float {x['float'] / 1e6:.1f}M" if x.get('float') else '') + (', has news' if x.get('news') else ', no news found') + ('. Fits your rules' if not why_not(x) else f". Outside your rules: {', '.join(why_not(x))}")
            fit = [x for x in g if not why_not(x)]
            t = f"<b>Top 3 {'pre-market' if fresh else d['day']} gappers</b>\n" + '\n'.join(f'{i}. {row(x)}' for i, x in enumerate(g[:3], 1))
            extra = [x for x in fit if x not in g[:3]][:3]
            if extra:
                t += '\nAlso fit your rules: ' + ', '.join(f"{esc(x['ticker'])} {x['change']:+.0f}%" for x in extra)
            parts.append(t)
        else:
            parts.append('<b>Top pre-market gappers</b>\n' + ('None found' if fresh else "This morning's scan is not ready yet. Check the site"))
    except Exception as e:
        print('Gappers:', type(e).__name__)

    t = ''
    for x in s['TRIGGERED']:
        t += f"Triggered: {link(x['ticker'], SITE + '#/swing/chart/' + x['ticker'])}, closed ${x['close']:.2f}, stop near ${x['stop']:.2f}\n"
    for x in s['WAITING']:
        t += f"Waiting: {link(x['ticker'], SITE + '#/swing/chart/' + x['ticker'])}, needs a close above ${x['trigger_above']:.2f}" + ('' if x.get('adx_ok', True) else ' (ADX outside 30–50)') + '\n'
    parts.append('<b>Swing setups</b>\n' + (t.strip() or 'None') + ('' if on or not t else "\nThe market filter is off, so these can't trigger"))

    if mine:
        rows, quiet, bad = [], [], 0
        for tk in mine:
            try:
                q, n = premarket(tk), list(B.stock_news(tk, now, 24))[:2]
            except Exception:
                bad += 1; continue
            if n or (q and abs(q[1]) >= 2):
                rows.append((-abs(q[1]) if q else 0, f"<b>{esc(tk)}</b> " + (f'${q[0]:,.2f}, {q[1]:+.1f}%' if q else 'no pre-market trades') + ''.join(f"\n   {x['kind']}: {link(x['title'], x['url'])}, {B.when_sg(x['time'])}" for x in n)))
            else:
                quiet.append(f'{esc(tk)}' + (f' {q[1]:+.1f}%' if q else ''))
        t = '\n'.join(r for _, r in sorted(rows, key=lambda r: r[0])) + (('\n' if rows else '') + 'Quiet: ' + ', '.join(quiet) if quiet else '') + (f'\n{bad} could not be checked' if bad else '')
        parts.append('<b>Your stocks before the open</b>\n' + t)

    # Telegram allows 4,096 characters a message, so sections are packed whole into as many as needed
    msgs = ['']
    for p in parts:
        if len(msgs[-1]) + len(p) > 3800 and msgs[-1]:
            msgs.append('')
        msgs[-1] += ('\n\n' if msgs[-1] else '') + p
    return msgs


# ---------- Saturday report ----------
def counted(rows):
    """The trades the site counts: one at a time, 3 a day, stop after 2 losses. Same rule as apply_limits in live/day_live.py."""
    out, day, n, losses, busy = [], None, 0, 0, ''
    for t in sorted(rows, key=lambda t: (t['day'], t['t_in'], t['rank'] or 99)):
        if t['day'] != day:
            day, n, losses, busy = t['day'], 0, 0, ''
        if t['watched'] and t['t_in'] > busy and n < 3 and losses < 2:
            n += 1; losses += t['R'] < 0; busy = '9999' if t['open'] else t['t_out']
            if not t['open']:
                out.append(t)
    return out


def results():
    """Finished trades as (week's Monday, R). These are the trades the rules took on the site, not trades placed by hand."""
    mon = lambda d: (lambda x: x - dt.timedelta(days=x.weekday()))(dt.date.fromisoformat(d[:10]))
    sw = [(mon(t['exits'][-1]['date']), t['result_R']) for t in load('history.json')['trades'] if t.get('status') == 'closed' and t.get('result_R') is not None and t.get('exits')]
    lg = load('day_results/log.json')
    return sw, [(mon(t['day']), t['R']) for t in counted(lg['trades']['base'])], max(lg['days'])


def stat(rows):
    r = [x for _, x in rows]
    return f"{len(r)} trades, {sum(x > 0 for x in r) / len(r) * 100:.0f}% wins, average {sum(r) / len(r):+.2f}R, total {sum(r):+.1f}R" if r else 'No finished trades'


def chart(sw, day, path):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    plt.rcParams.update({'font.size': 12, 'text.color': '#e6e9ec', 'axes.labelcolor': '#aab2ba', 'xtick.color': '#aab2ba', 'ytick.color': '#aab2ba'})
    f, ax = plt.subplots(2, 2, figsize=(10, 7.4), dpi=130, facecolor='#101214')
    for c, (name, rows) in enumerate((('Swing', sw), ('Day trading', day))):
        weeks = sorted({w for w, _ in rows})[-6:]
        by = [[r for w, r in rows if w == k] for k in weeks]
        lab = [f'{k.day} {k:%b}\n{len(b)} trade{"s" if len(b) != 1 else ""}' for k, b in zip(weeks, by)]
        for r, (title, v, fmt) in enumerate((('win rate', [sum(x > 0 for x in b) / len(b) * 100 for b in by], '{:.0f}%'), ('average R', [sum(b) / len(b) for b in by], '{:+.2f}'))):
            a = ax[r][c]; a.set_facecolor('#101214'); a.set_title(f'{name}: {title} by week', loc='left', fontsize=13, fontweight='bold', color='#e6e9ec', pad=12)
            [a.spines[x].set_visible(False) for x in a.spines]; a.tick_params(length=0); a.set_yticks([])
            if not by:
                a.set_xticks([]); a.text(.5, .5, 'No finished trades yet', ha='center', va='center', transform=a.transAxes, color='#aab2ba'); continue
            a.bar(range(len(v)), v, width=.62, color=['#5b8def'] * len(v) if r == 0 else ['#3fb950' if x >= 0 else '#f85149' for x in v])
            span = 100 if r == 0 else max(max(map(abs, v)), .5)
            for i, x in enumerate(v):
                a.text(i, x + span * (.03 if x >= 0 else -.03), fmt.format(x), ha='center', va='bottom' if x >= 0 else 'top', color='#e6e9ec', fontweight='bold')
            a.set_ylim(*((0, 112) if r == 0 else (min(0, min(v)) - span * .22 * (min(v) < 0), max(0, max(v)) + span * .2)))
            a.axhline(0, color='#4a525a', lw=1); a.set_xlim(-.7, max(len(v), 4) - .3); a.set_xticks(range(len(v)), lab, fontsize=10)
    f.tight_layout(h_pad=2.5, w_pad=2.5); f.savefig(path, facecolor=f.get_facecolor()); plt.close(f)


def send_photo(path, caption):
    b = uuid.uuid4().hex
    body = b''.join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in dict(chat_id=os.environ['TELEGRAM_CHAT_ID'].strip(), caption=caption, parse_mode='HTML').items())
    body += f'--{b}\r\nContent-Disposition: form-data; name="photo"; filename="week.png"\r\nContent-Type: image/png\r\n\r\n'.encode() + open(path, 'rb').read() + f'\r\n--{b}--\r\n'.encode()
    try:
        urllib.request.urlopen(urllib.request.Request(f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN'].strip()}/sendPhoto", data=body, headers={'Content-Type': f'multipart/form-data; boundary={b}'}), timeout=60).read()
        return True
    except Exception as e:
        print('The chart was not sent:', type(e).__name__)
        return False


def weekly_due(now, seen):
    """Saturday from 10am SGT, once Friday's day-trading results are in, or at 6pm whatever happens."""
    sg = now.astimezone(SGT); key = f'report|{sg:%G-%V}'
    if sg.weekday() != 5 or sg.hour < 10 or key in seen:
        return None
    return key if sg.hour >= 18 or results()[2] >= str(last_session(sg.date())) else None


def weekly(now):
    sw, day, last = results()
    sg = now.astimezone(SGT).date(); mon = sg - dt.timedelta(days=sg.weekday())
    wk = lambda r: [x for x in r if x[0] == mon]
    h = load('history.json')['summary']
    text = (f"<b>Weekly report · {mon.day} {mon:%b} to {(mon + dt.timedelta(days=4)).day} {mon + dt.timedelta(days=4):%b}</b>\nWhat your screener's rules made on paper, not trades you placed\n\n"
            f"<b>Swing</b>\nThis week: {stat(wk(sw))}\nSo far: {stat(sw)}" + (f"\nStill open: {h.get('open', 0)}" if h.get('open') else '')
            + f"\n\n<b>Day trading</b>\nThis week: {stat(wk(day))}\nSo far: {stat(day)}" + ('' if last >= str(last_session(sg)) else f"\nThe latest results are missing. The last day included is {last}"))
    path = os.path.join(tempfile.mkdtemp(), 'week.png')
    try:
        try:
            import matplotlib  # noqa: F401
        except ImportError:
            subprocess.run([sys.executable, '-m', 'pip', 'install', '-q', '--break-system-packages', 'matplotlib'], check=True, timeout=240)
        chart(sw, day, path)
        if send_photo(path, text):
            return True
    except Exception as e:
        print('No chart:', type(e).__name__)
    return B.send(text, [('Open screener', SITE)])       # the numbers still arrive without the chart


def main():
    test = '--test' in sys.argv
    if not os.environ.get('TELEGRAM_TOKEN', '').strip() or not os.environ.get('TELEGRAM_CHAT_ID', '').strip():
        print('TELEGRAM_TOKEN or TELEGRAM_CHAT_ID is not set, so no brief was sent.'); return 1
    now = dt.datetime.now(UTC)
    if not test and not trading(now.astimezone(ET_).date()):
        print('No US trading today, so no brief.'); return 0
    try:
        msgs = brief(now, B.my_stocks(read_only=True), test)
    except Exception as e:      # the message could name one of your stocks
        tb = e.__traceback__
        while tb.tb_next:
            tb = tb.tb_next
        print(f'Brief failed: {type(e).__name__} at line {tb.tb_lineno}'); return 1
    ok = all([B.send(m, [('Open Market', SITE + '#/swing/market'), ('Open gappers', SITE + '#/day/gappers')] if i == len(msgs) - 1 else None) for i, m in enumerate(msgs)])
    print('Brief sent.' if ok else 'The brief was not fully sent.')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
