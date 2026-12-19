"""
Builds the scan universe: every US-listed common stock (Nasdaq, NYSE, NYSE American) that is roughly in
the strategy's price range, plus the Russell 2000 list in universe.csv.

Symbol lists come from github.com/rreichel3/US-Stock-Symbols, which refreshes them from Nasdaq every day.
If that fails, the scan falls back to universe.csv alone.
"""
import json, os, urllib.request
import pandas as pd

SRC = 'https://raw.githubusercontent.com/rreichel3/US-Stock-Symbols/main/{0}/{0}_full_tickers.json'
BAD = r'\bFund\b|Municipal|Acquisition Corp|Warrant|Units?\b|Rights?\b|Preferred|Notes|Debenture|Subordinated|Fixed|Floating'


def us_stocks(min_price=1.5, max_price=25.0, min_dollar_vol=300_000):
    """DataFrame: Ticker, Name, Sector for US common stocks priced min–max with some trading."""
    rows = []
    for ex in ('nasdaq', 'nyse', 'amex'):
        raw = urllib.request.urlopen(urllib.request.Request(SRC.format(ex), headers={'User-Agent': 'Mozilla/5.0'}), timeout=60).read()
        rows += json.loads(raw)
    d = pd.DataFrame(rows)
    d = d[d.symbol.str.fullmatch(r'[A-Z]{1,5}', na=False)]
    d = d[~d.name.str.contains(BAD, case=False, na=False)]
    px = pd.to_numeric(d.lastsale.str.lstrip('$'), errors='coerce')
    vol = pd.to_numeric(d.volume, errors='coerce')
    d = d[(px >= min_price) & (px <= max_price) & (px * vol >= min_dollar_vol)]
    return pd.DataFrame({'Ticker': d.symbol, 'Name': d.name.str.replace(r'\s+(Common Stock|Common Shares|Ordinary Shares?|Class [A-C] |American Depositary|Depositary).*$', '', regex=True),
                         'Sector': d.sector.fillna('')})


def load_universe(root, scope='us'):
    """scope 'us' = all US stocks in range + Russell 2000 list; 'r2k' = universe.csv only."""
    r2k = pd.read_csv(os.path.join(root, 'universe.csv'))
    r2k['Ticker'] = r2k['Ticker'].astype(str).str.replace('.', '-', regex=False).str.replace(' ', '-', regex=False)
    r2k['Name'] = r2k['Name'].astype(str).str.title()
    if scope == 'r2k':
        return r2k
    try:
        us = us_stocks()
        print(f'US list: {len(us)} stocks in range')
    except Exception as e:
        print('US symbol list failed, using universe.csv only:', e)
        return r2k
    return pd.concat([r2k[['Ticker', 'Name', 'Sector']], us]).drop_duplicates('Ticker', keep='first').reset_index(drop=True)


SHORT = {
    'Biotechnology: Pharmaceutical Preparations': 'Pharmaceuticals',
    'Biotechnology: Biological Products (No Diagnostic Substances)': 'Biotech (biologics)',
    'Biotechnology: In Vitro & In Vivo Diagnostic Substances': 'Diagnostics',
    'Biotechnology: Electromedical & Electrotherapeutic Apparatus': 'Medical electronics',
    'Biotechnology: Laboratory Analytical Instruments': 'Lab instruments',
    'Computer Software: Prepackaged Software': 'Software',
    'Computer Software: Programming Data Processing': 'Data processing software',
    'EDP Services': 'IT services',
    'Radio And Television Broadcasting And Communications Equipment': 'Communications equipment',
    'Real Estate Investment Trusts': 'REITs',
    'Major Banks': 'Banks', 'Savings Institutions': 'Banks (savings)',
    'Investment Bankers/Brokers/Service': 'Brokers & investment banks',
    'Oil & Gas Production': 'Oil & gas producers', 'Integrated oil Companies': 'Integrated oil',
    'Oilfield Services/Equipment': 'Oilfield services', 'Industrial Machinery/Components': 'Industrial machinery',
    'Medical/Dental Instruments': 'Medical devices', 'Medical/Nursing Services': 'Healthcare services',
}


def industries():
    """{ticker: short industry name} for all US-listed stocks, from the Nasdaq-sourced symbol lists."""
    out = {}
    for ex in ('nasdaq', 'nyse', 'amex'):
        raw = urllib.request.urlopen(urllib.request.Request(SRC.format(ex), headers={'User-Agent': 'Mozilla/5.0'}), timeout=60).read()
        for r in json.loads(raw):
            ind = (r.get('industry') or '').strip()
            if ind:
                out[r['symbol'].replace('/', '-').replace('^', '-')] = SHORT.get(ind, ind.replace('Biotechnology: ', '').strip())
    return out
