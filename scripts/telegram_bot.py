"""Telegram alerts for the yx Screener. Standard library only. Runs from .github/workflows/telegram.yml.

Sends only what is new: market filter changes, new Triggered and Waiting stocks, big news and big moves on those stocks
and on the stocks you follow, market-wide news, large market moves, and reminders for Fed, inflation and jobs days.

Settings (GitHub Actions secrets): TELEGRAM_TOKEN, TELEGRAM_CHAT_ID, and optionally MY_STOCKS, a starting list
such as "AAPL, MSFT". After that, change the list by texting the bot: add NVDA, remove NVDA, list.
The repository, its logs and the saved state are public, so nothing here prints or saves the name of a stock you follow.
"""
import argparse, datetime as dt, email.utils, hashlib, hmac, html, json, os, re, sys, time, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

ET_, SGT, UTC = ZoneInfo('America/New_York'), ZoneInfo('Asia/Singapore'), dt.timezone.utc
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UA = {'User-Agent': 'Mozilla/5.0 (yx-screener)'}
esc = lambda s: html.escape(str(s), quote=False)

# 2027 dates. Fed: federalreserve.gov (revised 12 Nov 2026: no rate decision in October, no December meeting). CPI and jobs: bls.gov.
FED = '01-27 03-17 04-28 06-09 07-28 09-15 11-17'.split()
CPI = '01-13 02-11 03-10 04-13 05-12 06-10 07-14 08-11 09-14 10-14 11-10 12-10'.split()
JOBS = '01-08 02-05 03-05 04-02 05-07 06-04 07-02 08-06 09-03 10-08 11-05 12-03'.split()
EVENTS = sorted([(dt.datetime.fromisoformat(f'2027-{d}T{t}').replace(tzinfo=ET_), n) for ds, t, n in
                 ((FED, '14:00', 'Fed interest rate decision'), (CPI, '08:30', 'US inflation report (CPI)'), (JOBS, '08:30', 'US jobs report')) for d in ds])

FEEDS = [
    ('BBC World', 'https://feeds.bbci.co.uk/news/world/rss.xml'),
    ('BBC Business', 'https://feeds.bbci.co.uk/news/business/rss.xml'),
    ('CNBC', 'https://www.cnbc.com/id/100003114/device/rss/rss.html'),
    ('MarketWatch', 'https://feeds.content.dowjones.io/public/rss/mw_topstories'),
    ('Google World', 'https://news.google.com/rss/headlines/section/topic/WORLD?hl=en-US&gl=US&ceid=US:en'),
    ('Google Business', 'https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=en-US&gl=US&ceid=US:en'),
    ('Federal Reserve', 'https://www.federalreserve.gov/feeds/press_monetary.xml'),
]
W = lambda p: re.compile(r'\b(?:' + p + r')\b', re.I)
CONFLICT = W(r'attack(?:s|ed)?|bomb(?:s|ed|ing|ings)?|missiles?|air ?strikes?|strikes? on|invasion|invades?|invaded|war|blockade|explosions?|terror(?:ist|ism)?|assassinat\w+|nuclear|earthquake|tsunami|pandemic|outbreak|cyber ?attack|coup')
MARKET = W(r'stocks|stock market|wall street|s&p(?: 500)?|nasdaq|dow jones|the dow|stock futures|financial markets|global markets|markets (?:fall|drop|rise|slide|react|brace|tumble|plunge)|oil|crude|treasur(?:y|ies)|bond yields?|investors')
POLICY = W(r'emergency (?:rate|meeting|cut)|rate (?:cut|hike|increase)|(?:cuts?|raises?|hikes?|holds?) (?:interest )?rates|tariffs?|bank (?:failure|collapse|run)|debt ceiling|defaults? on|government shutdown|credit rating|export (?:ban|controls?)|trading halt(?:ed)?|circuit breaker')
CRASH = W(r'plung\w+|tumbl\w+|crash\w*|sell-?off|nosediv\w+|sink(?:s|ing)?|soar(?:s|ed|ing)?|surg(?:e|es|ed|ing)|worst day|best day|bear market')
INDEX = W(r'stocks|wall street|s&p(?: 500)?|nasdaq|dow|stock market|futures')
JUNK = re.compile(r'\?$|\b(?:should you|better buy|vs\.?|versus|reasons? (?:to|why)|could (?:make|turn)|millionaire|i(?:\'|’)d|my (?:top|favorite)|best (?:stocks?|etfs?)|stocks? to (?:buy|watch)|here(?:\'|’)s (?:why|what|how)|a decade ago|history says|prediction|opinion|what to know|explained|podcast|live updates|class action|shareholder (?:alert|rights)|investor alert|law (?:firm|offices?)|llp|deadline|lead plaintiff|encourages? investors|reminds? investors|on behalf of|most active stocks)\b', re.I)
STOCK_NEWS = [
    ('Earnings', W(r'(?:first|second|third|fourth)[- ]quarter|q[1-4]|full[- ]year results|earnings|guidance|preliminary results|to report')),
    ('Share offering', W(r'(?:public|direct|registered|secondary|share|stock|notes?|atm) offering|private placement|convertible notes|at-the-market|prices (?:upsized )?offering|dilution')),
    ('FDA or trial', W(r'fda|phase (?:1|2|3|i|ii|iii)|clinical trial|topline|top-line|complete response letter|pdufa')),
    ('Deal', W(r'acquir\w+|acquisition|merger|takeover|buyout|go(?:es|ing)? private|strategic alternatives|spin-?off')),
    ('Trouble', W(r'bankrupt\w*|chapter 11|delist\w*|reverse (?:stock )?split|going concern|restat\w+|fraud|subpoena|short seller|short report|sec (?:charges|probe|investigation)|ceo (?:resigns|steps down|fired)|recall(?:s|ed)?|trading halt\w*')),
    ('Contract', re.compile(r'\b(?:wins|awarded|secures|lands)\b.{0,50}\b(?:contract|order|deal)\b', re.I)),
]
STOP = set('a an the of to in on for and or as at by with from after before over is are was were be it its his her their this that says say said new more than amid into out up down has have had will would could not no us u.s. uk live news report reports'.split())


def get(url, tries=2):
    for i in range(tries):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20).read()
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(2)


# ---------- Telegram ----------
def send(text, button=None, quiet=None):
    """Returns True when Telegram accepted it. Never prints the error itself: it can hold the token or the message."""
    now = dt.datetime.now(SGT)
    data = dict(chat_id=os.environ['TELEGRAM_CHAT_ID'].strip(), text=text[:4000], parse_mode='HTML', link_preview_options=json.dumps({'is_disabled': True}),
                disable_notification='true' if (now.hour < 8 if quiet is None else quiet) else 'false')
    if button:
        data['reply_markup'] = json.dumps({'inline_keyboard': [[{'text': t, 'url': u}] for t, u in button]})
    req = f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN'].strip()}/sendMessage"
    for i in range(3):
        try:
            urllib.request.urlopen(req, data=urllib.parse.urlencode(data).encode(), timeout=30).read()
            time.sleep(1)
            return True
        except urllib.error.HTTPError as e:
            why = {400: 'the chat ID is wrong, or you have not pressed Start in the bot', 401: 'the token is wrong', 403: 'the bot is blocked, or you have not pressed Start', 404: 'the token is wrong'}.get(e.code, '')
            print(f'Telegram refused the message (code {e.code}){": " + why if why else ""}')
            if e.code != 429 and e.code < 500:
                return False
            time.sleep(15)
        except Exception as e:
            print('Telegram could not be reached:', type(e).__name__)
            time.sleep(5)
    return False


# ---------- your stock list, changed by texting the bot ----------
# The list lives only in your private chat, as a pinned message. Nothing about it is written to the public repository.
LIST_HEAD = 'My stocks (keep this message pinned)'
HELP = ('Text me:\n<b>add NVDA</b> to follow a stock\n<b>remove NVDA</b> to stop\n<b>list</b> to see your stocks\n\n'
        'You can name several at once, such as <b>add NVDA, AMD</b>. I read messages when I run, so a reply can take a while.')
TICKER = re.compile(r'[A-Z][A-Z.\-]{0,6}')


def api(method, **kw):
    req = f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN'].strip()}/{method}"
    return json.loads(urllib.request.urlopen(req, data=urllib.parse.urlencode(kw).encode(), timeout=30).read())['result']


def split_list(t):
    return list(dict.fromkeys(x for x in re.split(r'[\s,;$]+', t.upper()) if TICKER.fullmatch(x)))


def my_stocks(read_only=False):
    """Reads the pinned list and applies any add / remove / list messages sent since the last run."""
    chat = os.environ['TELEGRAM_CHAT_ID'].strip()
    start = split_list(os.environ.get('MY_STOCKS', ''))[:25]      # used only until you change the list from the chat
    try:
        pin = api('getChat', chat_id=chat).get('pinned_message') or {}
        text = pin.get('text', '')
        ours = text.startswith(LIST_HEAD) and (pin.get('from') or {}).get('is_bot')
        mine = [x for x in split_list(text.split('\n', 1)[-1]) if x != 'NONE'] if ours else start
        if read_only:
            return mine
        ups = api('getUpdates', timeout=0, allowed_updates=json.dumps(['message']))
    except Exception as e:
        print('Could not read your messages:', type(e).__name__)
        return start
    was, reply, bad = list(mine), None, []
    for u in ups:
        m = u.get('message') or {}
        if str((m.get('chat') or {}).get('id')) != chat:      # anyone can find a bot, so only your own chat counts
            continue
        c = re.match(r'/?(add|remove|delete|list|help|start)\b(?:@\w+)?\s*(.*)', (m.get('text') or '').strip(), re.I | re.S)
        if not c:
            reply = reply or 'help'; continue
        what, names = c[1].lower(), split_list(c[2])
        if what == 'list':
            reply = 'list'
        elif what in ('help', 'start') or not names:
            reply = reply or 'help'
        elif what == 'add':
            reply = 'list'
            for t in names:
                if t in mine:
                    continue
                try:
                    quote(t); mine.append(t)
                except urllib.error.HTTPError as e:
                    bad.append(t) if e.code == 404 else mine.append(t)
                except Exception:
                    mine.append(t)
        else:
            reply = 'list'; mine = [t for t in mine if t not in names]
    over, mine = mine[25:], mine[:25]
    try:
        if mine != was:
            n = api('sendMessage', chat_id=chat, text=f"{LIST_HEAD}\n{', '.join(mine) or 'none'}", disable_notification='true')
            api('pinChatMessage', chat_id=chat, message_id=n['message_id'], disable_notification='true')
            if ours:
                try:
                    api('unpinChatMessage', chat_id=chat, message_id=pin['message_id'])
                except Exception:
                    pass
        note = (f"\n\nNot found: {esc(', '.join(bad))}" if bad else '') + ('\n\nThe limit is 25 stocks.' if over else '')
        if reply == 'help':
            send(HELP)
        elif reply == 'list' and (mine == was or note):
            send(f"<b>Your stocks</b>\n{esc(', '.join(mine) or 'none')}{note}")
        if ups:
            api('getUpdates', offset=ups[-1]['update_id'] + 1, timeout=0)      # only now are they marked as read
    except Exception as e:
        print('Could not update your list:', type(e).__name__)
    return mine


# ---------- data ----------
def quote(sym):
    """Last price, change % from the previous close, and the time of the last trade."""
    m = json.loads(get(f'https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range=1d&interval=1d'))['chart']['result'][0]['meta']
    p, c = m['regularMarketPrice'], m.get('chartPreviousClose') or m.get('previousClose')
    return p, (p / c - 1) * 100, dt.datetime.fromtimestamp(m['regularMarketTime'], UTC)


def feed(name, raw):
    out = []
    for it in ET.fromstring(raw).iter('item'):
        title, link = (it.findtext('title') or '').strip(), (it.findtext('link') or '').strip()
        src = (it.findtext('source') or '').strip() or name
        if src != name and title.endswith(' - ' + src):
            title = title[:-len(src) - 3]
        try:
            when = email.utils.parsedate_to_datetime(it.findtext('pubDate'))
            when = when if when.tzinfo else when.replace(tzinfo=UTC)
        except Exception:
            continue   # an undated story can't be shown to be new
        if title and link.startswith('http'):
            out.append(dict(title=html.unescape(title), url=link, source=re.sub(r'^BBC .*', 'BBC', src), time=when, feed=name, text=re.sub(r'<[^>]+>', ' ', it.findtext('description') or '') if not name.startswith('Google') else ''))
    return out


def words(t):
    return {re.sub(r"('s|’s|s)$", '', w) for w in re.findall(r"[a-z0-9&'’]{3,}", t.lower()) if w not in STOP}


def groups(items):
    """Puts stories about the same event together."""
    gs = []
    for it in sorted(items, key=lambda i: i['time'], reverse=True):
        w = words(it['title'])
        for g in gs:
            if any(len(w & v) >= 3 and len(w & v) / max(1, min(len(w), len(v))) >= .4 for v in g['w']):
                g['items'].append(it); g['w'].append(w); break
        else:
            gs.append(dict(items=[it], w=[w]))
    return gs


def kind_of(g):
    """What makes a story big enough to send: several outlets, and a clear link to the market."""
    its = [i for i in g['items'] if not JUNK.search(i['title'])]
    if not its:
        return None
    titles, full = ' | '.join(i['title'] for i in its), ' | '.join(i['title'] + ' ' + i['text'] for i in its)
    n = len({i['source'].lower() for i in its})
    if any(i['feed'] == 'Federal Reserve' and re.search(r'FOMC statement|emergency', i['title']) for i in its):
        return 'Fed'
    if n >= 3 and CONFLICT.search(titles) and MARKET.search(full):
        return 'World event'
    if n >= 3 and POLICY.search(titles) and (MARKET.search(full) or W('fed|federal reserve|us|u\\.s\\.|trump|white house|china').search(titles)):
        return 'Policy'
    if n >= 3 and any(INDEX.search(i['title']) and CRASH.search(i['title']) for i in its):
        return 'Market move'
    return None


def stock_news(tk, now, hours=36):
    res = json.loads(get('https://query1.finance.yahoo.com/v1/finance/search?' + urllib.parse.urlencode(dict(q=tk, newsCount=15, quotesCount=1))))
    for n in res.get('news', []):
        rel, t = n.get('relatedTickers') or [], html.unescape(n.get('title', ''))
        when = dt.datetime.fromtimestamp(n.get('providerPublishTime', 0), UTC)
        # stories that only mention the stock in a long list are about something else
        if tk not in rel[:2] or len(rel) > 3 or now - when > dt.timedelta(hours=hours) or JUNK.search(t):
            continue
        k = next((k for k, p in STOCK_NEWS if p.search(t)), None)
        if k:
            yield dict(kind=k, title=t, url=n['link'], source=n.get('publisher', ''), time=when, id=n.get('uuid') or n['link'])


# ---------- messages ----------
def when_sg(t):
    s = t.astimezone(SGT)
    return f"{s:%a} {s.day} {s:%b}, {s.strftime('%I:%M%p').lstrip('0').lower()} SGT"


HOLIDAYS = '2027-01-01 2027-01-18 2027-02-15 2027-03-26 2027-05-31 2027-06-18 2027-07-05 2027-09-06 2027-11-25 2027-12-24'.split()


def traded_since(t, now):
    """Has the US market been open (9:30am-4pm New York) at any point between t and now?"""
    d = t.astimezone(ET_).date()
    while d <= now.astimezone(ET_).date():
        if d.weekday() < 5 and str(d) not in HOLIDAYS:
            a, b = (dt.datetime.combine(d, dt.time(*x), ET_) for x in ((9, 30), (16, 0)))
            if max(a, t) < min(b, now):
                return True
        d += dt.timedelta(days=1)
    return False


def age(t, now, label='Published'):
    """When it really came out, how late this message is, and whether the market has had time to react."""
    m = max(0, int((now - t).total_seconds() // 60))
    ago = f'{m} min' if m < 60 else f'{m // 60}h {m % 60}m' if m < 1440 else f'{m // 1440}d {m % 1440 // 60}h'
    return f"{label}: {when_sg(t)} ({ago} before this message)\nUS market {'has been open since then' if traded_since(t, now) else 'has not opened since then'}"


def market_line(s):
    on = s['market_uptrend'] and s.get('iwm_uptrend')
    st = lambda b: 'uptrend' if b else 'not in uptrend'
    return on, f"QQQ: {st(s['market_uptrend'])}\nIWM: {st(s.get('iwm_uptrend'))}"


def status_text(s, events):
    on, line = market_line(s)
    t = f"<b>Market filter: {'ON' if on else 'OFF, no new swing trades'}</b>\n{line}\nSpare cash: {esc(s['idle']['hold'])}\n\n"
    for k in ('TRIGGERED', 'WAITING'):
        t += f"{k.title()}: {esc(', '.join(x['ticker'] for x in s[k]) or 'none')}\n"
    if events:
        t += '\n<b>Next 7 days</b>\n' + '\n'.join(f'{when_sg(e)}: {n}' for e, n in events)
    return t


def run(state, now, site, mine, manual=False, offline=None):
    """state is changed only after a message is accepted, so a failed one is tried again next time."""
    ok = True
    key = os.environ.get('TELEGRAM_TOKEN', '').encode()
    hid = lambda *a: hmac.new(key, '|'.join(map(str, a)).encode(), hashlib.sha256).hexdigest()[:20]   # can't be traced back to a stock
    seen = state.setdefault('seen', {})
    new = lambda k: k not in seen
    mark = lambda k: seen.__setitem__(k, int(now.timestamp()))
    first = 'swing' not in state
    s = json.load(open(os.path.join(ROOT, 'docs', 'data', 'swing.json')))
    on, line = market_line(s)
    chart = lambda t: f'{site}#/swing/chart/{t}'
    soon = [(e, n) for e, n in EVENTS if now <= e <= now + dt.timedelta(days=7)]

    def post(text, button=None, *keys, **kw):
        nonlocal ok
        if send(text, button, **kw):
            for k in keys:
                mark(k)
            return True
        ok = False
        return False

    # 1. status: first run, runs started by hand, and every Sunday evening or Monday (also shows the bot is alive)
    sg = now.astimezone(SGT)
    wk = (sg + dt.timedelta(days=1)).strftime('week-%G-%V')
    weekly = (sg.weekday() == 6 and sg.hour >= 18 or sg.weekday() == 0) and new(wk)
    if first or manual or weekly:
        head = 'Your screener bot is on' if first else 'The week ahead' if weekly and not manual else 'Screener status'
        if not post(f'<b>{head}</b>\nUS close: {esc(s["as_of"])}\n\n' + status_text(s, soon), [('Open screener', site)], *([wk] if weekly else [])) and first:
            return False

    # 2. swing scan: only what changed since the last one
    old = state.get('swing') or {}
    if not first:
        good = True
        if old.get('on') != on:
            good &= post(f"<b>Market filter turned {'ON' if on else 'OFF'}</b>\n{line}\n\n" + ('Swing setups can trigger again.' if on else 'No new swing trades. Keep managing open ones by your rules.'), [('Open Market', site + '#/swing/market')])
        for x in s['TRIGGERED']:
            k = f"trig|{x['ticker']}|{s['as_of']}"
            if new(k):
                good &= post(f"<b>TRIGGERED: {esc(x['ticker'])}</b>{' · ' + esc(x['name']) if x.get('name') else ''}\n{esc(x.get('setup', ''))} · grade {esc(x.get('grade') or '-')}{' · marubozu' if x.get('marubozu') else ''}\n\n"
                             f"Close: ${x['close']:.2f}\nStop if you buy near there: ${x['stop']:.2f} ({x['stop_pct']}% below)\n\nYour rule: buy at the next US open. Work out the stop and shares again from your real buy price.", [('Open chart', chart(x['ticker']))], k)
        add = [x for x in s['WAITING'] if x['ticker'] not in old.get('waiting', [])]
        if add:
            good &= post('<b>New on Waiting</b>\n' + '\n'.join(f"<a href=\"{esc(chart(x['ticker']))}\">{esc(x['ticker'])}</a> · {esc(x.get('setup', ''))} · needs a close above ${x['trigger_above']:.2f}" + ('' if x.get('adx_ok', True) else ' · ADX outside 30–50') for x in add)
                         + ('' if on else '\n\nThe market filter is off, so these can\'t trigger yet.'), [('Open Waiting', site + '#/swing/waiting')])
        if good:
            state['swing'] = dict(on=on, waiting=[x['ticker'] for x in s['WAITING']], as_of=s['as_of'])
    else:
        state['swing'] = dict(on=on, waiting=[x['ticker'] for x in s['WAITING']], as_of=s['as_of'])
        for x in s['TRIGGERED']:
            mark(f"trig|{x['ticker']}|{s['as_of']}")

    # 3. Fed, inflation and jobs days: one reminder in the 26 hours before
    for e, n in soon:
        k = f'event|{e:%Y-%m-%d}|{n}'
        if new(k) and e - now <= dt.timedelta(hours=26):
            post(f"<b>{'Coming up' if e - now > dt.timedelta(hours=3) else 'Soon'}: {n}</b>\n{when_sg(e)} ({e:%-I:%M%p} New York)\n\n"
                 + ('Prices can swing sharply at the announcement and during the press conference 30 minutes later.' if 'Fed' in n else 'It comes out an hour before the US open, so gaps and fast moves at the open are more likely.'), None, k)

    # 4. market-wide news
    items, up = [], 0
    for name, url in (FEEDS if offline is None else []):
        try:
            got = feed(name, get(url)); items += got; up += 1
            print(f'{name}: {len(got)} stories')
        except Exception as e:
            print(f'{name}: failed ({type(e).__name__})')
    items += offline or []
    if offline is None and not up:
        print('No news feed worked this time.')
    items = [i for i in items if dt.timedelta(hours=-1) <= now - i['time'] <= dt.timedelta(hours=12)]
    big = [(k, g) for g in groups(items) for k in [kind_of(g)] if k]
    print(f'{len(items)} recent stories, {len(big)} big enough to send')
    top = lambda g: next(i for i in g['items'] if not JUNK.search(i['title']))
    day = now.astimezone(ET_).strftime('%Y-%m-%d')
    sent = state.get('news', []) if state.get('news_day') == day else []
    past = [set(w) for w in state.get('topics', [])]
    for k, g in big:
        w = set().union(*g['w'][:3])
        if any(len(w & p) >= 4 for p in past) or (len(sent) >= 4 and k != 'Fed'):
            continue
        t = top(g); srcs = sorted({i['source'] for i in g['items']})
        if first or post(f"<b>Market news: {k}</b>\n{esc(t['title'])}\n\nReported by {esc(', '.join(srcs[:4]))}{f' and {len(srcs) - 4} more' if len(srcs) > 4 else ''}\n{age(min(i['time'] for i in g['items']), now, 'First reported')}", [('Read it', t['url']), ('Open Market', site + '#/swing/market')]):
            past.append(w); sent = sent + [k]
    state.update(news=sent if not first else [], news_day=day, topics=[sorted(p)[:25] for p in past][-25:])

    # 5. large market moves: one message per level a day (S&P and Nasdaq futures trade almost all day, so this also catches overnight shocks)
    for sym, name, levels in (('ES=F', 'S&P 500 futures', (1.5, 3, 5)), ('NQ=F', 'Nasdaq 100 futures', (2, 4, 6)), ('CL=F', 'Oil', (6, 10)), ('^VIX', 'VIX, the market fear gauge', (25, 50))):
        if offline is not None and sym not in run.fake:
            continue
        try:
            p, ch, at = run.fake[sym] if offline is not None else quote(sym)
        except Exception as e:
            print(f'{name}: no price ({type(e).__name__})'); continue
        if now - at > dt.timedelta(hours=2) or (sym == '^VIX' and ch < 0):
            continue
        hit = [l for l in levels if abs(ch) >= l]
        keys = [f"move|{sym}|{at.astimezone(ET_):%Y-%m-%d}|{'up' if ch > 0 else 'down'}|{l}" for l in hit]
        if hit and new(keys[-1]):
            why = [f"<a href=\"{html.escape(top(g)['url'])}\">{esc(top(g)['title'])}</a>" for _, g in big[:2]]
            post(f"<b>Big market move: {esc(name)} {ch:+.1f}%</b>\nNow {p:,.2f}, compared with the last close.\nPrice time: {when_sg(at)}" + ('\n\nPossible reasons:\n' + '\n'.join(why) if why else ''), [('Open Market', site + '#/swing/market')], *keys)

    # 6. your stocks and the current setups: big news and big moves
    setups = [x['ticker'] for x in s['TRIGGERED'] + s['WAITING']]
    fails, news = 0, []
    for tk in (list(dict.fromkeys(mine + setups)) if offline is None else []):
        tag = 'you own or follow it' if tk in mine else 'on your setup list'
        try:
            for n in stock_news(tk, now):
                k = hid('news', n['id'])
                if new(k):
                    if first:
                        mark(k)
                    else:
                        news.append((k, f"<b>{esc(tk)} · {n['kind']}</b>\n<a href=\"{html.escape(n['url'])}\">{esc(n['title'])}</a> ({esc(n['source'])})\n{age(n['time'], now)}"))
            p, ch, at = quote(tk)
            k = hid('move', tk, at.astimezone(ET_).date())
            if abs(ch) >= 8 and now - at < dt.timedelta(hours=18) and new(k):
                post(f"<b>{esc(tk)} {ch:+.1f}%</b>\nLast price ${p:,.2f} ({tag}).\nPrice time: {when_sg(at)}", [('Open chart' if tk in setups else 'Check it', chart(tk) if tk in setups else f'{site}#/swing/check/{tk}')], k)
        except Exception as e:
            fails += 1
        time.sleep(.3)
    news = list({k: t for k, t in news}.items())
    if news:
        post('<b>News on your stocks</b>\n\n' + '\n\n'.join(t for _, t in news[:6]), [('Open News', site + '#/swing/news')], *[k for k, _ in news])
    if fails:
        print(f'{fails} stock lookups failed')

    # 7. Saturday: how the screener's rules did this week
    if not first and offline is None:
        try:
            import telegram_brief as R
            k = R.weekly_due(now, seen)
            if k:
                if R.weekly(now):
                    mark(k)
                else:
                    ok = False
        except Exception as e:
            print('Weekly report:', type(e).__name__)

    for k in [k for k, t in seen.items() if now.timestamp() - t > 45 * 86400]:
        del seen[k]
    return ok


run.fake = {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--state', default='bot-state.json')
    ap.add_argument('--manual', action='store_true', help='always send the status message')
    ap.add_argument('--report', action='store_true', help='send the weekly report now')
    a = ap.parse_args()
    if not os.environ.get('TELEGRAM_TOKEN', '').strip() or not os.environ.get('TELEGRAM_CHAT_ID', '').strip():
        print('TELEGRAM_TOKEN or TELEGRAM_CHAT_ID is not set, so nothing was sent.')
        return 1 if a.manual else 0
    state = json.load(open(a.state)) if os.path.exists(a.state) else {}
    if a.report:
        import telegram_brief as R
        now = dt.datetime.now(UTC)
        ok = R.weekly(now)
        if ok and now.astimezone(SGT).weekday() == 5 and state.get('seen'):     # so tonight's timed run doesn't send it again
            state['seen'][f'report|{now.astimezone(SGT):%G-%V}'] = int(now.timestamp())
            json.dump(state, open(a.state, 'w'), indent=0, sort_keys=True)
        print('Weekly report sent.' if ok else 'The weekly report was not sent.')
        return 0 if ok else 1
    before = json.dumps(state, sort_keys=True)
    mine = my_stocks()
    site = os.environ.get('SITE_URL', 'https://yixiantan05.github.io/screener/')
    try:
        ok = run(state, dt.datetime.now(UTC), site, mine, a.manual)
    except Exception as e:   # the message could name one of your stocks, so only its type and line are printed
        tb = e.__traceback__
        while tb.tb_next:
            tb = tb.tb_next
        print(f'Stopped: {type(e).__name__} at line {tb.tb_lineno}'); ok = False
    if json.dumps(state, sort_keys=True) != before:
        json.dump(state, open(a.state, 'w'), indent=0, sort_keys=True)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
