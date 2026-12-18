"""
Optional: adds a one-line "Why it matters" to each news item using the Claude API.
Only runs when the ANTHROPIC_API_KEY secret is set; otherwise the site shows Yahoo's own summary.
"""
import json, os, urllib.request

MODEL = os.environ.get('CLAUDE_MODEL', 'claude-haiku-5-5')


def _ask(prompt, key):
    body = json.dumps(dict(model=MODEL, max_tokens=120, messages=[dict(role='user', content=prompt)])).encode()
    req = urllib.request.Request('https://api.anthropic.com/v1/messages', data=body, headers={
        'x-api-key': key, 'anthropic-version': '2023-06-01', 'content-type': 'application/json'})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)['content'][0]['text'].strip()


def why_it_matters(items, mode='swing', limit=40):
    key = os.environ.get('ANTHROPIC_API_KEY')
    if not key:
        return
    style = ('a swing trader who buys small caps bouncing off the 9/21 EMA after a volume surge' if mode == 'swing'
             else 'a momentum day trader looking at small-cap gappers')
    for it in items[:limit]:
        prompt = (f"News on {it['ticker']} (screener status: {it['tag']}).\nHeadline: {it['title']}\nSummary: {it['summary']}\n\n"
                  f"In one plain sentence under 30 words, say what this could mean for {style} "
                  "(e.g. a real catalyst, dilution risk, an earnings date to avoid holding through). "
                  "Facts from the text only, no buy or sell advice. If the text is too thin to tell, say so.")
        try:
            it['why'] = _ask(prompt, key)
        except Exception as e:
            print('summary failed', it['ticker'], e)
