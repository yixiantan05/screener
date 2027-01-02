"""
Live day-trading scan and paper trades. Runs in your GitHub codespace and feeds the Live tab of the website.
NOT real orders: nothing here is connected to a broker.

    python3 live/day_live.py                      live session (start it 15-30 minutes before the US open)
    python3 live/day_live.py --replay             practise on the last finished trading day
    python3 live/day_live.py --replay 2026-12-31  practise on a given day (Yahoo keeps about the last month)

It prints a private link to your website with the Live tab working. Add /notes to that link for notes and rule tests.
Trades and notes stay in live/data in the codespace and are never committed.
Rules = the best version from the first backtest (engine.py, BEST). The entry and exit code is the backtest's own.
Prices: Yahoo Finance, free and unofficial. Pre-market volume is not available there, so volume counts from 9:30 ET.
"""
import argparse, re, io, json, os, sys, threading, time, traceback, urllib.request, warnings, datetime as dt
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
import numpy as np, pandas as pd
warnings.filterwarnings('ignore')
import logging; logging.getLogger('yfinance').setLevel(logging.CRITICAL)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import engine as bt   # noqa: E402

NY = 'America/New_York'
DATA = os.path.join(HERE, 'data')
DOCS = os.path.join(os.path.dirname(HERE), 'docs')
SITE = 'https://yixiantan05.github.io/screener/'                                  # newest scan data comes from here
LOOKUP = 'https://raw.githubusercontent.com/yixiantan05/screener/lookup-data/'
UA = {'User-Agent': 'Mozilla/5.0'}
START_USD, RISK, MAX_DAY, MAX_LOSSES = 1480.0, 0.02, 3, 2
BASE = dict(bt.P, **bt.BEST, cap_target=True)   # 0.2% slippage each way; winners never get more than the target price
VARIANTS = {                            # the same live data run through one change at a time
    'base': ('Current rules', {}),
    'wait': ('Wait until 9:45', dict(start='09:45')),
    'early': ('Stop entering at 10:00', dict(last_entry='10:00')),
    'gain30': ('Gain 10-30% only', dict(gain_max=0.30)),
    'price3': ('Price $3 and up', dict(pmin=3.0)),
    'float10': ('Float under 10M', dict(max_float=10e6)),
    'vwap': ('Only above VWAP', dict(vwap=True)),
    'half': ('Sell half at 1R, rest at 2R', dict(partial=(1.0, 2.0))),
}
MIN = pd.Timedelta(minutes=1)


def log(*a):
    print(dt.datetime.now().strftime('%H:%M:%S'), *a, flush=True)


def phone(a, now):
    """Sends a live setup to Telegram, if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID are set as Codespaces secrets."""
    tok, chat = os.environ.get('TELEGRAM_TOKEN', '').strip(), os.environ.get('TELEGRAM_CHAT_ID', '').strip()
    if not tok or not chat:
        return
    late = now >= now.normalize() + pd.Timedelta(hours=10)
    text = (f"PAPER SETUP: {a['ticker']}\nBuy above ${a['trigger']:.2f}\nStop ${a['stop']:.2f}\nSell at 2R ${a['target']:.2f}\n\n"
            + ('After 10:00 New York time: skip it.' if late else f"Found at {now:%H:%M} New York time. Check the live price first. If it has already run, skip it."))
    host = public_host(8787)
    data = dict(chat_id=chat, text=text)
    if host:
        data['reply_markup'] = json.dumps({'inline_keyboard': [[{'text': 'Open Live', 'url': f'https://{host}/#/day/live'}]]})
    try:
        urllib.request.urlopen(f'https://api.telegram.org/bot{tok}/sendMessage', data=urllib.parse.urlencode(data).encode(), timeout=15).read()
    except Exception as e:
        log('Telegram message not sent:', type(e).__name__)          # the full error could show the token


def jload(f, default):
    try:
        return json.load(open(f))
    except Exception:
        return default


def jsave(f, o):
    os.makedirs(os.path.dirname(f), exist_ok=True)
    tmp = f + '.tmp'
    json.dump(o, open(tmp, 'w'), indent=1, default=lambda v: v.item() if hasattr(v, 'item') else str(v))
    os.replace(tmp, f)


# ------------------------------------------------------------------ Yahoo data
def symbols():
    out = set()
    for url, col in (('https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt', 'Symbol'),
                     ('https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt', 'ACT Symbol')):
        try:
            txt = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60).read().decode()
            d = pd.read_csv(io.StringIO(txt), sep='|')
            d = d[(d['ETF'] == 'N') & (d['Test Issue'] == 'N')]
            nm = d['Security Name'].astype(str)
            d = d[~nm.str.contains(r'Warrant|Right|Unit\b|Units\b|Preferred|Notes due', case=False, regex=True)]
            out |= {x for x in d[col] if isinstance(x, str) and x.isalpha() and len(x) <= 5}
        except Exception as e:
            log('stock list failed:', e)
    # a price list (can be some days old) cuts the download to stocks that could be $1-20 today
    px = {}
    for ex in ('nasdaq', 'nyse', 'amex'):
        try:
            u = f'https://raw.githubusercontent.com/rreichel3/US-Stock-Symbols/main/{ex}/{ex}_full_tickers.json'
            for r in json.loads(urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=60).read()):
                t, v = str(r.get('symbol', '')).strip(), pd.to_numeric(str(r.get('lastsale', '')).replace('$', '').replace(',', ''), errors='coerce')
                bad = any(w in str(r.get('name', '')) for w in ('Warrant', 'Right', ' Unit', 'Preferred', 'Notes due'))
                if t.isalpha() and len(t) <= 5 and not bad:
                    px[t] = v
        except Exception as e:
            log('price list failed:', e)
    if len(out) < 1000:
        out = set(px)
    out = {t for t in out if not (px.get(t, 0) > 40)}       # unknown prices are kept
    return sorted(out)


def split(d, tickers):
    """yf.download result -> {ticker: frame}"""
    out = {}
    for t in tickers:
        try:
            x = d[t].dropna(subset=['Close'])
        except Exception:
            continue
        if len(x):
            out[t] = x
    return out


def grab(tickers, n=200, note=None, **kw):
    import yfinance as yf
    out = {}
    for i in range(0, len(tickers), n):
        ch = tickers[i:i + n]
        try:
            d = yf.download(ch, progress=False, auto_adjust=False, group_by='ticker', threads=True, **kw)
            out.update(split(d, ch))
        except Exception as e:
            log('download problem:', e)
        if note:
            note(min(i + n, len(tickers)), len(tickers))
    return out


def daily_base(day, note, finished=False):
    """{ticker: previous close, 50-day average volume} for the trading day `day`, cached per day."""
    f = os.path.join(DATA, 'base', f'{day}{"_done" if finished else ""}.json')
    b = jload(f, None)
    if b:
        return b
    syms = symbols()
    if len(syms) < 1000:
        raise RuntimeError('could not get the list of US stocks. Check the internet connection and start again.')
    d = grab(syms, 300, note, period='4mo', interval='1d')
    b = {}
    for t, x in d.items():
        own = x[x.index.strftime('%Y-%m-%d') == day]
        x = x[(x.index.strftime('%Y-%m-%d') < day) & (x.Volume.notna())]
        if len(x) < 10 or (pd.Timestamp(day) - x.index[-1].tz_localize(None)).days > 7:
            continue
        pc = float(x.Close.iat[-1])
        if 1.0 <= pc <= 20:
            b[t] = dict(pc=pc, av50=float(x.Volume.tail(50).mean()))
            if finished and len(own):
                b[t].update(h=float(own.High.iat[0]), l=float(own.Low.iat[0]), v=float(own.Volume.iat[0]))
    if len(b) < 300:
        raise RuntimeError('Yahoo returned too little data (it may be limiting requests). Wait 15 minutes and start again.')
    jsave(f, b)
    return b


RESULT = {'target': 'hit target', 'stop': 'stopped', 'stop (fill bar)': 'stopped', 'time stop': 'time stop', '11:00 close': '11:00 close'}


def pack(d, macd=True):
    """Bars and lines for the charts. Times are New York wall-clock times written as if they were UTC."""
    f = lambda s, n=4: [None if v != v else round(float(v), n) for v in s]
    o = dict(t=[int(x.tz_localize(None).tz_localize('UTC').timestamp()) for x in d.index], o=f(d.Open), h=f(d.High), l=f(d.Low), c=f(d.Close), v=[int(v) for v in d.Volume],
             e9=f(d.Close.ewm(span=9, adjust=False).mean()), e21=f(d.Close.ewm(span=21, adjust=False).mean()), e50=f(d.Close.ewm(span=50, adjust=False).mean()), vw=f(d.vwap))
    if macd:
        o.update(macd=f(d.macd, 5), sig=f(d.sig, 5), hist=f(d.macd - d.sig, 5))
    return o


class Live:
    name = 'live'

    def __init__(self):
        self.day = self.now().strftime('%Y-%m-%d')
        self.base, self.screen_ok, self.last_full = {}, None, 0.0

    def now(self):
        return pd.Timestamp.now(tz=NY)

    def prepare(self, note):
        self.base = daily_base(self.day, note)

    def discover(self):
        """Tickers up 8%+ right now, from Yahoo's screener (fast) or a scan of every stock (slow, backup)."""
        found, t = {}, self.now().strftime('%H:%M')
        if t >= '09:31':
            try:
                import yfinance as yf
                Q = yf.EquityQuery
                q = Q('and', [Q('eq', ['region', 'us']), Q('gt', ['percentchange', 8]), Q('btwn', ['intradayprice', 1.9, 21])])
                r = yf.screen(q, sortField='percentchange', sortAsc=False, size=200)
                for x in r.get('quotes', []):
                    ts = x.get('regularMarketTime') or 0
                    if x.get('symbol') in self.base and pd.Timestamp(ts, unit='s', tz='UTC').tz_convert(NY).strftime('%Y-%m-%d') == self.day:
                        found[x['symbol']] = x.get('regularMarketChangePercent', 0) / 100
                self.screen_ok = True
            except Exception as e:
                if self.screen_ok is not False:
                    log('fast screener not available, using full scans instead:', type(e).__name__)
                self.screen_ok = False
        gap = 1200 if self.screen_ok else 420
        if time.time() - self.last_full > gap:
            d = grab(sorted(self.base), 250, None, period='1d', interval='5m', prepost=True)
            for k, x in d.items():
                x = x.tz_convert(NY)
                x = x[x.index.strftime('%Y-%m-%d') == self.day]
                if len(x):
                    g = max(float(x.Close.iat[-1]), float(x.High.max()) * 0.97) / self.base[k]['pc'] - 1
                    if g >= 0.08:
                        found[k] = max(found.get(k, 0), g)
            self.last_full = time.time()
            log(f'full scan: {len(d)} stocks, {len(found)} up 8%+')
        return found

    def bars(self, tickers):
        return grab(tickers, 60, None, period='1d', interval='1m', prepost=True)

    def wait(self, fast):
        # once a minute, 6 seconds after the bar closes; every 12 seconds while a setup or trade is on
        n = self.now()
        left = 66 - n.second if n.second >= 6 else 6 - n.second
        time.sleep(max(1, min(left, 12) if fast else left))


class Replay(Live):
    name = 'replay'

    def __init__(self, day, speed):
        self.day, self.speed = day, speed
        self.clock = pd.Timestamp(f'{day} 09:29', tz=NY)
        self.base, self.all, self.screen_ok = {}, {}, True

    def now(self):
        return self.clock

    def prepare(self, note):
        self.base = daily_base(self.day, note, finished=True)
        nxt = (pd.Timestamp(self.day) + pd.Timedelta(days=1)).strftime('%Y-%m-%d')
        c = [t for t, b in self.base.items() if 'h' in b and b['h'] >= 1.10 * b['pc'] and b['l'] <= 20 and b['h'] >= 2 and b['v'] >= 0.25 * b['av50']]
        log(f'{self.day}: {len(c)} stocks were up 10%+ at some point')
        raw = grab(c, 60, None, start=self.day, end=nxt, interval='1m', prepost=True)
        self.all = {t: x.tz_convert(NY) for t, x in raw.items()}
        if not self.all:
            raise RuntimeError('no 1-minute prices for that day. Yahoo keeps about the last month (and nothing for holidays).')

    def discover(self):
        out = {}
        for t, x in self.all.items():
            x = x[x.index + MIN <= self.clock]
            if len(x):
                g = float(x.Close.iat[-1]) / self.base[t]['pc'] - 1
                if g >= 0.08:
                    out[t] = g
        return out

    def bars(self, tickers):
        return {t: self.all[t][self.all[t].index + MIN <= self.clock] for t in tickers if t in self.all}

    def wait(self, fast):
        time.sleep(60 / self.speed)
        self.clock += MIN


# ------------------------------------------------------------------ rules (the backtest's engine on the bars so far)
def frame(x, now, base, fl):
    """Finished 1-minute bars with everything the engine needs. Same formulas as engine.frames()."""
    x = x.tz_convert(NY)
    x = x[(x.index.second == 0) & (x.index + MIN <= now) & (x.index.strftime('%Y-%m-%d') == now.strftime('%Y-%m-%d'))]
    x = x[['Open', 'High', 'Low', 'Close', 'Volume']].astype(float)
    x = x[~x.index.duplicated()].between_time('04:00', '11:00')
    if len(x) < 2:
        return None
    x['macd'] = x.Close.ewm(span=12, adjust=False).mean() - x.Close.ewm(span=26, adjust=False).mean()
    x['sig'] = x.macd.ewm(span=9, adjust=False).mean()
    x['ema9'], x['ema20'] = x.Close.ewm(span=9, adjust=False).mean(), x.Close.ewm(span=20, adjust=False).mean()
    x['gain'], x['cumvol'] = x.Close / base['pc'] - 1, x.Volume.cumsum()
    x['vwap'] = ((x.High + x.Low + x.Close) / 3 * x.Volume).cumsum() / x.cumvol.replace(0, np.nan)
    x.attrs.update(float=fl, float_ok=fl is not None and fl < BASE['max_float'], rv_ok=(x.cumvol >= BASE['rvol_frac'] * base['av50']).values)
    return x


def engine_run(frames, p):
    """Trades so far, and the setups waiting for a breakout on the next bar."""
    bt.apply({'d': frames}, p)
    trades, armed = [], []
    for t, d in frames.items():
        last = d.index[-1]
        flat = last.strftime('%H:%M') >= p['flat']
        for x in bt.trades_for(t, d, p):
            x['open'] = x['why'] in ('11:00 close', 'flat close') and not flat
            x['setup_bar'] = d.index[d.index.get_loc(x['t_in']) - 1]
            trades.append(x)
        # one imaginary next bar that trades through any trigger: if the engine buys it, a setup is waiting now
        e = d.iloc[[-1]].copy(); e.index = [last + MIN]
        e['Open'] = e['Low'] = e['Close']; e['High'] = 1e9
        nx = d.copy(); nx.attrs = {}; e.attrs = {}
        nx = pd.concat([nx, e]); nx.attrs.update(d.attrs)
        for x in bt.trades_for(t, nx, p):
            if x['t_in'] == last + MIN:
                en = float(x['entry'])
                armed.append(dict(ticker=t, bar=last, trigger=en / (1 + p['slip']), entry=en, stop=float(x['stop']), target=en + p['R'] * (en - float(x['stop'])),
                                  gain=x['gain_at_setup'], rank=x['rank']))
    return trades, armed


def apply_limits(rows):
    """One position at a time, 3 trades a day, stop after 2 losses, 2% risk. Adds counted, shares, pnl; returns the account."""
    eq = START_USD
    for day in sorted({r['day'] for r in rows}):
        n = losses = 0; busy = ''
        for r in sorted((r for r in rows if r['day'] == day), key=lambda r: (r['t_in'], r['rank'] or 99)):
            r['counted'], r['skip'] = False, ''
            if not r['watched']:
                r['skip'] = 'found too late'
            elif r['t_in'] <= busy:
                r['skip'] = 'already in a trade'
            elif n >= MAX_DAY:
                r['skip'] = f'{MAX_DAY} trades done'
            elif losses >= MAX_LOSSES:
                r['skip'] = f'{MAX_LOSSES} losses: stopped for the day'
            else:
                ps = r['entry'] - r['stop']
                r['shares'] = int(min(eq * RISK / ps, eq / r['entry'])) if ps > 0 else 0
                r['counted'] = True; n += 1; busy = r['t_out'] if not r['open'] else '9999'
                if not r['open']:
                    r['pnl'] = round(r['shares'] * (r['exit'] - r['entry']), 2)
                    eq += r['pnl']; losses += r['R'] < 0
    return eq


def summary(rows):
    R = [r['R'] for r in rows if r['counted'] and not r['open']]
    if not R:
        return dict(n=0)
    eq = np.cumsum(R)
    return dict(n=len(R), win=round(100 * np.mean(np.array(R) > 0)), avg=round(float(np.mean(R)), 2), total=round(float(eq[-1]), 2),
                worst=round(float((eq - np.maximum.accumulate(np.r_[0, eq])[1:]).min()), 2))


class App:
    def __init__(self, src):
        self.src, self.lock = src, threading.RLock()
        self.dir = os.path.join(DATA, src.name)
        self.trades = jload(os.path.join(self.dir, 'trades.json'), {})      # variant -> id -> trade
        self.notes = jload(os.path.join(self.dir, 'notes.json'), {})
        if src.name == 'replay':
            # replaying the same day again replaces its earlier trades
            self.trades = {v: {k: r for k, r in d.items() if r['day'] != src.day} for v, d in self.trades.items()}
        self.floats = jload(os.path.join(DATA, 'floats.json'), {})
        self.seen, self.alerts, self.frames, self.news, self.armed, self.tick = {}, {}, {}, {}, [], {}
        self.msg, self.err, self.last, self.done = 'Starting', '', None, False
        self.hot = {}

    # ---- background: find new movers
    def finder(self):
        while not self.done:
            try:
                f = self.src.discover()
                for t in sorted(f, key=lambda t: -f[t]):
                    if t not in self.floats or t not in self.news:
                        self.lookup(t)
                    with self.lock:          # listed only once its float is known
                        self.hot.setdefault(t, f[t])
                        self.seen.setdefault(t, self.src.now())
            except Exception as e:
                log('search problem:', type(e).__name__, e)
            time.sleep(40)

    def lookup(self, t):
        import yfinance as yf
        y = yf.Ticker(t)
        if t not in self.floats:
            try:
                i = y.get_info()
                self.floats[t] = dict(float=i.get('floatShares'), name=i.get('shortName') or '', on=self.src.day)
                jsave(os.path.join(DATA, 'floats.json'), self.floats)
            except Exception:
                pass
        if self.src.name == 'live' and t not in self.news:
            try:
                out = []
                since = self.src.now() - pd.Timedelta(hours=30)
                for n in (y.news or [])[:10]:
                    c = n.get('content', n)
                    when = pd.Timestamp(c.get('pubDate'))
                    if when >= since:
                        out.append(dict(title=c.get('title', ''), time=when.tz_convert(NY).strftime('%d %b %H:%M'), grade=bt.grade(c.get('title', ''))))
                self.news[t] = out
            except Exception:
                self.news[t] = None

    # ---- one pass
    def watchlist(self):
        active = {a['ticker'] for a in self.armed} | {r['ticker'] for r in self.trades.get('base', {}).values() if r['day'] == self.src.day}
        rest = sorted((t for t in self.seen if t not in active), key=lambda t: -self.hot.get(t, 0))
        return list(active) + rest[:max(0, 40 - len(active))]

    def step(self):
        now = self.src.now()
        if self.src.name == 'replay':
            f = self.src.discover()
            for t in f:
                self.seen.setdefault(t, now)
            self.hot.update(f)
            for t in f:
                if t not in self.floats:
                    self.lookup(t)
        names = self.watchlist()
        raw = self.src.bars(names) if names else {}
        fr = {}
        for t, x in raw.items():
            d = frame(x, now, self.src.base[t], (self.floats.get(t) or {}).get('float'))
            if d is not None:
                fr[t] = d
                new = x.tz_convert(NY); new = new[new.index > d.index[-1]]          # the minute that is still forming
                self.tick[t] = (float(x.Close.iat[-1]), float(new.High.max()) if len(new) else 0.0)
                self.hot[t] = float(d.gain.iat[-1])
        with self.lock:
            self.frames, self.last = fr, now
            if fr:
                for v, (_, kw) in VARIANTS.items():
                    tr, ar = engine_run(fr, dict(BASE, **kw))
                    fresh = [a for a in ar if now - a['bar'] <= pd.Timedelta(minutes=4)]
                    for a in fresh:
                        k = (v, a['ticker'], f"{a['bar']:%H:%M}")
                        if k not in self.alerts:
                            self.alerts[k] = now.strftime('%H:%M:%S')
                            if v == 'base':
                                log(f"SETUP {a['ticker']}: buy above {a['trigger']:.2f}, stop {a['stop']:.2f}, target {a['target']:.2f}")
                                if self.src.name == 'live':
                                    threading.Thread(target=phone, args=(dict(a), now), daemon=True).start()
                    self.keep(v, tr)
                    if v == 'base':
                        self.armed = fresh
                bt.apply({'d': fr}, BASE)
            jsave(os.path.join(self.dir, 'trades.json'), self.trades)

    def keep(self, v, tr):
        box = self.trades.setdefault(v, {})
        for x in tr:
            k = f"{x['day']}_{x['ticker']}_{x['t_in']:%H%M}"
            old = box.get(k)
            # a trade only counts if its alert was on screen before the breakout bar closed
            alert = self.alerts.get((v, x['ticker'], f"{x['setup_bar']:%H:%M}"), '')
            watched = old['watched'] if old else bool(alert)
            if old and not old['open']:
                continue
            box[k] = dict(id=k, day=x['day'], ticker=x['ticker'], t_in=f"{x['t_in']:%H:%M}", t_out=f"{x['t_out']:%H:%M}", entry=float(x['entry']), stop=float(x['stop']),
                          exit=float(x['exit']), R=round(float(x['R']), 3), why=x['why'], open=bool(x['open']), rank=int(x['rank']), gain=round(float(x['gain_at_setup']) * 100, 1),
                          float=x['float'], watched=watched, alerted=alert or (old or {}).get('alerted', ''))

    def loop(self):
        try:
            self.msg = 'Loading daily prices for every US stock. The first start each day takes a few minutes.'
            log(self.msg)
            def note(i, n):
                self.msg = f'Loading daily prices: {i:,} of {n:,}. This only happens once a day.'
            if self.src.name == 'live':
                n = self.src.now()
                if n.weekday() > 4:
                    self.msg = 'The US market is closed today. Use --replay to practise on a past day.'; self.done = True; return
                if n.strftime('%H:%M') >= '11:00':
                    self.msg = "Today's session is over. Start this 15-30 minutes before the US open, or use --replay to practise."; self.done = True; return
            self.src.prepare(note)
            log(f'{len(self.src.base):,} stocks between $1 and $20')
            if self.src.name == 'live':
                threading.Thread(target=self.finder, daemon=True).start()
            while True:
                t = self.src.now().strftime('%H:%M')
                if t >= '11:02':
                    break
                self.msg = 'Waiting for the open at 9:30. Movers are listed below.' if t < '09:30' else 'Looking for setups.' if t < '10:30' else 'No new entries after 10:30. Managing open trades until 11:00.'
                if t >= '09:40' and not self.frames:
                    self.msg = 'No moving stocks found yet. If it stays like this, the US market may be closed for a holiday.'
                try:
                    self.step(); self.err = ''
                except Exception as e:
                    self.err = f'{type(e).__name__}: {e}'; log('problem:', self.err)
                    if os.environ.get('DEBUG'): traceback.print_exc()
                hot = bool(self.armed) or any(r['open'] for r in self.trades.get('base', {}).values() if r['day'] == self.src.day)
                self.src.wait(hot)
            self.finish()
        except Exception as e:
            self.err = str(e); self.msg = 'Stopped.'; log('STOPPED:', e)
            if os.environ.get('DEBUG'): traceback.print_exc()
        self.done = True

    def finish(self):
        self.armed = []
        # keep the day's bars so new ideas can be tested on exactly what you saw
        for t, d in self.frames.items():
            f = os.path.join(self.dir, 'bars', self.src.day, t + '.csv'); os.makedirs(os.path.dirname(f), exist_ok=True)
            d[['Open', 'High', 'Low', 'Close', 'Volume']].to_csv(f)
        jsave(os.path.join(self.dir, 'bars', self.src.day, '_info.json'),
              {t: dict(self.src.base[t], float=(self.floats.get(t) or {}).get('float'), seen=str(self.seen.get(t))) for t in self.frames})
        self.msg = 'Session finished. Fill in your notes, then look at Results.'; log(self.msg)

    # ---- what the page shows
    def state(self):
        with self.lock:
            now = self.src.now(); rows = list(self.trades.get('base', {}).values()); eq = apply_limits(rows)
            today = sorted((r for r in rows if r['day'] == self.src.day), key=lambda r: r['t_in'])
            cnt = [r for r in today if r['counted']]; losses = sum(1 for r in cnt if not r['open'] and r['R'] < 0)
            live = next((r for r in cnt if r['open']), None)
            stop = f'{MAX_LOSSES} losses today: stop trading.' if losses >= MAX_LOSSES else f'{MAX_DAY} trades done today: stop trading.' if len(cnt) >= MAX_DAY and not live else ''
            watch = []
            arm = {a['ticker'] for a in self.armed}
            for t, d in self.frames.items():
                x, b = d.iloc[-1], self.src.base[t]; fl = (self.floats.get(t) or {}).get('float')
                ok = dict(gain=0.10 <= x.gain <= 0.50, price=2 <= x.Close <= 20, float=fl is not None and fl < BASE['max_float'],
                          volume=x.cumvol >= BASE['rvol_frac'] * b['av50'], top3=bool(x.top))
                tr = [r for r in today if r['ticker'] == t and r['watched']]
                st = 'Setup' if t in arm else 'In trade' if any(r['open'] for r in tr) else 'Done today' if tr else 'Watching' if all(ok.values()) else 'Not yet'
                watch.append(dict(ticker=t, name=(self.floats.get(t) or {}).get('name', ''), price=round(float(x.Close), 3), gain=round(float(x.gain) * 100, 1), float=fl,
                                  volume=int(x.cumvol), vol=round(float(x.cumvol / b['av50'] / BASE['rvol_frac'] * 5), 1), ok=ok, status=st, news=self.news.get(t),
                                  age=int((now - d.index[-1] - MIN).total_seconds() // 60)))
            order = {'Setup': 0, 'In trade': 1, 'Watching': 2, 'Done today': 3, 'Not yet': 4}
            watch.sort(key=lambda w: (order[w['status']], -w['gain']))
            armed = []
            for a in self.armed:
                ps = a['entry'] - a['stop']; sh = int(min(eq * RISK / ps, eq / a['entry'])) if ps > 0 else 0
                px, hi = self.tick.get(a['ticker'], (0, 0))
                armed.append(dict(ticker=a['ticker'], price=round(px, 3), hit=hi >= a['trigger'], trigger=round(a['trigger'], 2), stop=round(a['stop'], 2), target=round(a['target'], 2), shares=sh, risk=round(sh * ps, 2),
                                  cost=round(sh * a['entry'], 2), gain=round(a['gain'] * 100, 1), at=f"{a['bar'] + MIN:%H:%M}", key=f"{a['ticker']} {a['bar']:%H:%M}"))
            # how far behind the newest price of any listed stock is
            lag = min((int((now - d.index[-1] - MIN).total_seconds() // 60) for d in self.frames.values()), default=0)
            late = lag if self.src.name == 'live' and '09:34' <= f'{now:%H:%M}' <= '11:00' and lag >= 3 else 0
            return dict(late=late, mode=self.src.name, day=self.src.day, ny=f'{now:%H:%M:%S}', sg=f"{now.tz_convert('Asia/Singapore'):%H:%M}", msg=self.msg, err=self.err, done=self.done,
                        updated=None if self.last is None else f'{self.last:%H:%M:%S}', account=round(eq, 2), trades=len(cnt), losses=losses, stop=stop,
                        armed=armed, watch=watch, today=[dict(r, mine=self.notes.get(r['id'])) for r in today], slow=self.src.screen_ok is False)

    def results(self):
        with self.lock:
            out = []
            for v, (nm, _) in VARIANTS.items():
                rows = list(self.trades.get(v, {}).values()); eq = apply_limits(rows)
                out.append(dict(name=nm, **summary(rows), account=round(eq, 2)))
            base = list(self.trades.get('base', {}).values()); apply_limits(base)
            good = [r for r in base if r['counted'] and not r['open']]
            def cut(name, f, bands):
                res = []
                for lab, lo, hi in bands:
                    q = [r['R'] for r in good if f(r) is not None and lo <= f(r) < hi]
                    if q: res.append(dict(band=lab, n=len(q), win=round(100 * np.mean(np.array(q) > 0)), avg=round(float(np.mean(q)), 2)))
                return dict(name=name, rows=res)
            cuts = [cut('Entry time (New York)', lambda r: r['t_in'], [('9:30-9:44', '09:30', '09:45'), ('9:45-9:59', '09:45', '10:00'), ('10:00-10:30', '10:00', '10:31')]),
                    cut('Price', lambda r: r['entry'], [('$2-5', 0, 5), ('$5-10', 5, 10), ('$10-20', 10, 99)]),
                    cut('Gain at setup', lambda r: r['gain'], [('10-20%', 0, 20), ('20-30%', 20, 30), ('30-50%', 30, 99)]),
                    cut('Float', lambda r: r['float'], [('Under 1M', 0, 1e6), ('1-5M', 1e6, 5e6), ('5-10M', 5e6, 10e6), ('10-20M', 10e6, 1e9)]),
                    cut('Stop distance', lambda r: (1 - r['stop'] / r['entry']) * 100, [('Under 3%', 0, 3), ('3-6%', 3, 6), ('Over 6%', 6, 99)])]
            mine = []
            for r in base:
                m = self.notes.get(r['id']) or {}
                if m.get('took') == 'yes' and m.get('entry') and m.get('exit') and m['entry'] > r['stop']:
                    mine.append(dict(R=(m['exit'] - m['entry']) / (m['entry'] - r['stop']), sys=r['R'], tag=m.get('tag') or 'None'))
            me = dict(n=len(mine)) if not mine else dict(n=len(mine), win=round(100 * np.mean([x['R'] > 0 for x in mine])), avg=round(float(np.mean([x['R'] for x in mine])), 2),
                                                        sys=round(float(np.mean([x['sys'] for x in mine])), 2),
                                                        tags=sorted(({'tag': g, 'n': sum(x['tag'] == g for x in mine), 'avg': round(float(np.mean([x['R'] for x in mine if x['tag'] == g])), 2)} for g in {x['tag'] for x in mine}), key=lambda z: z['avg']))
            days = len({r['day'] for r in base})
            return dict(mode=self.src.name, variants=out, cuts=cuts, me=me, days=days, trades=sorted((dict(r, mine=self.notes.get(r['id'])) for r in base), key=lambda r: (r['day'], r['t_in']), reverse=True))

    def chart(self, t):
        with self.lock:
            d = self.frames.get(t)
            if d is None:
                return dict(ticker=t, tf={})
            plan = next((dict(entry=a['trigger'], stop=a['stop'], target=a['target']) for a in self.armed if a['ticker'] == t), None)
            out = None
            if plan is None:
                r = next((r for r in sorted(self.trades.get('base', {}).values(), key=lambda r: r['t_in'], reverse=True) if r['ticker'] == t and r['day'] == self.src.day), None)
                if r:
                    plan = dict(entry=r['entry'], stop=r['stop'], target=r['entry'] + BASE['R'] * (r['entry'] - r['stop']), entry_time=r['t_in'])
                    if not r['open']:
                        out = dict(result=RESULT.get(r['why'], r['why']), exit=r['exit'], exit_time=r['t_out'], R=r['R'])
            return dict(ticker=t, date=self.src.day, et_utc_offset=int(d.index[-1].utcoffset().total_seconds() // 3600), plan=plan, outcome=out, tf={'1': pack(d)})

    def note(self, b):
        num = lambda v: float(v) if str(v or '').strip() else None
        k = str(b.get('id', ''))
        with self.lock:
            if k not in self.trades.get('base', {}):
                raise ValueError('unknown trade')
            self.notes[k] = dict(took=b.get('took') if b.get('took') in ('yes', 'no') else '', entry=num(b.get('entry')), exit=num(b.get('exit')),
                                 tag=str(b.get('tag') or '')[:40], text=str(b.get('text') or '')[:2000])
            jsave(os.path.join(self.dir, 'notes.json'), self.notes)


# ------------------------------------------------------------------ the page (private)
def public_host(port):
    """The codespace's own private address for this port (only you can open it, signed in to GitHub). Empty elsewhere."""
    n, d = os.environ.get('CODESPACE_NAME'), os.environ.get('GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN', 'app.github.dev')
    return f'{n}-{port}.{d}' if n else ''


def handler(app, port):
    kinds = {'.html': 'text/html; charset=utf-8', '.css': 'text/css', '.js': 'text/javascript', '.json': 'application/json', '.png': 'image/png', '.svg': 'image/svg+xml', '.ico': 'image/x-icon'}
    docs = os.path.realpath(DOCS)

    def page(path):
        """The website's own files. Scan data is fetched fresh from the public site, so this copy never shows old scans."""
        path = {'/': '/index.html', '/notes': '/notes'}.get(path, path)
        if path == '/notes':
            return open(os.path.join(HERE, 'page.html'), 'rb').read(), kinds['.html']
        f = os.path.realpath(os.path.join(docs, path.lstrip('/'))); kind = kinds.get(os.path.splitext(f)[1], 'application/octet-stream')
        if not f.startswith(docs + os.sep):
            return None, kind
        m = re.fullmatch(r'/(data|lookup)/([A-Za-z0-9_./-]+\.json)', path)
        if m and '..' not in path:
            try:
                u = (SITE + 'data/' if m[1] == 'data' else LOOKUP) + m[2]
                return urllib.request.urlopen(urllib.request.Request(u + f'?v={int(time.time())}', headers=UA), timeout=15).read(), kind
            except Exception:
                pass
        return (open(f, 'rb').read() if os.path.isfile(f) else None), kind

    hosts = {f'127.0.0.1:{port}', f'localhost:{port}'} | ({public_host(port)} if public_host(port) else set())

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def send(self, body, kind='application/json', code=200):
            b = body if isinstance(body, bytes) else json.dumps(body, default=lambda v: v.item() if hasattr(v, 'item') else str(v)).encode()
            self.send_response(code); self.send_header('Content-Type', kind); self.send_header('Content-Length', str(len(b)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            try: self.wfile.write(b)
            except (BrokenPipeError, ConnectionResetError): pass

        def do_GET(self):
            if self.headers.get('Host') not in hosts: return self.send(dict(error='no'), code=403)
            u = urlparse(self.path)
            try:
                if u.path == '/api/state': return self.send(app.state())
                if u.path == '/api/results': return self.send(app.results())
                if u.path == '/api/chart': return self.send(app.chart(parse_qs(u.query).get('t', [''])[0]))
                body, kind = page(u.path)
                return self.send(body, kind) if body is not None else self.send(dict(error='not found'), code=404)
            except Exception as e:
                if os.environ.get('DEBUG'): traceback.print_exc()
                self.send(dict(error=str(e)), code=500)

        def do_POST(self):
            if self.headers.get('Host') not in hosts or self.headers.get('Origin', f'http://127.0.0.1:{port}').split('//')[-1] not in hosts or self.path != '/api/note':
                return self.send(dict(error='no'), code=403)
            try:
                app.note(json.loads(self.rfile.read(min(int(self.headers.get('Content-Length', 0)), 20000)))); self.send(dict(ok=True))
            except Exception as e:
                self.send(dict(error=str(e)), code=400)
    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--replay', nargs='?', const='last', help='practise on a past day, e.g. 2026-12-31 (default: the last finished trading day)')
    ap.add_argument('--speed', type=float, default=20, help='replay speed: 20 = one market minute every 3 seconds')
    ap.add_argument('--port', type=int, default=8787)
    a = ap.parse_args()
    try:
        import yfinance as yf
    except ImportError:
        sys.exit('One thing to install first:  python3 -m pip install --user yfinance')
    day = a.replay
    if day == 'last':
        x = yf.Ticker('SPY').history(period='10d', interval='1d')
        now = pd.Timestamp.now(tz=NY); x = x[(x.index.strftime('%Y-%m-%d') < now.strftime('%Y-%m-%d')) | (now.hour >= 16)]
        if x.empty: sys.exit('Could not reach Yahoo. Try again in a few minutes.')
        day = x.index[-1].strftime('%Y-%m-%d')
    app = App(Replay(day, a.speed) if day else Live())
    srv = ThreadingHTTPServer(('127.0.0.1', a.port), handler(app, a.port))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    cloud = public_host(a.port)
    url = f'https://{cloud}/' if cloud else f'http://127.0.0.1:{a.port}/'
    log('Running. Open the Live tab here:', url + '#/day/live')
    if cloud:
        log(f'(port: http://127.0.0.1:{a.port})')          # makes the codespace open the port by itself
    log('Press Ctrl+C in this window to stop it.')
    threading.Thread(target=app.loop, daemon=True).start()
    try:
        n = 0
        while True:
            time.sleep(1); n += 1
            if n % 300 == 0 and not app.done:          # a codespace goes to sleep if its terminal stays quiet
                log('still running:', app.msg)
    except KeyboardInterrupt:
        log('Closed. Your trades and notes are saved in the data folder.')


if __name__ == '__main__':
    main()
