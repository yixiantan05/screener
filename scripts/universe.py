"""
Builds the scan universe: every US-listed common stock (Nasdaq, NYSE, NYSE American) that is roughly in
the strategy's price range, plus the Russell 2000 list in universe.csv.

Symbol lists come from github.com/rreichel3/US-Stock-Symbols, which refreshes them from Nasdaq every day.
If that fails, the scan falls back to universe.csv alone.
"""
import json, os, urllib.request
import numpy as np
import pandas as pd

SRC = 'https://raw.githubusercontent.com/rreichel3/US-Stock-Symbols/main/{0}/{0}_full_tickers.json'
ALL = {}   # every US common stock before the price filter: ticker -> (price, market cap, dollar volume, name), for the lookup page
BAD = r'\bFund\b|Municipal|Acquisition Corp|Warrant|Units?\b|Rights?\b|Preferred|Notes|Debenture|Subordinated|Fixed|Floating'


def us_stocks(min_price=1.5, max_price=55.0, min_dollar_vol=300_000):
    """DataFrame: Ticker, Name, Sector, NSector (Nasdaq sector), MarketCap for US common stocks priced min–max."""
    rows = []
    for ex in ('nasdaq', 'nyse', 'amex'):
        raw = urllib.request.urlopen(urllib.request.Request(SRC.format(ex), headers={'User-Agent': 'Mozilla/5.0'}), timeout=60).read()
        rows += json.loads(raw)
    d = pd.DataFrame(rows)
    d = d[d.symbol.str.fullmatch(r'[A-Z]{1,5}', na=False)]
    d = d[~d.name.str.contains(BAD, case=False, na=False)]
    px = pd.to_numeric(d.lastsale.str.lstrip('$'), errors='coerce')
    vol = pd.to_numeric(d.volume, errors='coerce')
    mc_all = pd.to_numeric(d.marketCap, errors='coerce')
    ALL.clear()
    ALL.update({t: (p, m, p * v, n) for t, p, m, v, n in zip(d.symbol, px, mc_all, vol, d.name.astype(str))})
    d = d[(px >= min_price) & (px <= max_price) & (px * vol >= min_dollar_vol)]
    return pd.DataFrame({'Ticker': d.symbol, 'Name': d.name.str.replace(r'\s+(Common Stock|Common Shares|Ordinary Shares?|Class [A-C] |American Depositary|Depositary).*$', '', regex=True),
                         'Sector': d.sector.fillna(''), 'NSector': d.sector.fillna(''),
                         'MarketCap': pd.to_numeric(d.marketCap, errors='coerce')})


def load_universe(root, scope='us'):
    """scope 'us' = all US stocks in range + Russell 2000 list; 'r2k' = universe.csv only."""
    r2k = pd.read_csv(os.path.join(root, 'universe.csv'))
    r2k['Ticker'] = r2k['Ticker'].astype(str).str.replace('.', '-', regex=False).str.replace(' ', '-', regex=False)
    r2k['Name'] = r2k['Name'].astype(str).str.title()
    r2k['InR2K'] = True
    if scope == 'r2k':
        return r2k
    try:
        us = us_stocks()
        print(f'US list: {len(us)} stocks in range')
    except Exception as e:
        print('US symbol list failed, using universe.csv only:', e)
        return r2k
    r2k['InR2K'] = True
    us = us.assign(InR2K=us.Ticker.isin(set(r2k.Ticker)))
    info = us.set_index('Ticker')[['NSector', 'MarketCap']]
    r = r2k[['Ticker', 'Name', 'Sector', 'InR2K']].join(info, on='Ticker')
    out = pd.concat([r, us[~us.Ticker.isin(set(r2k.Ticker))]]).drop_duplicates('Ticker', keep='first').reset_index(drop=True)
    out['InR2K'] = out.InR2K.fillna(False).astype(bool)
    return out


# Russell 2000 file uses GICS names; the Nasdaq list uses its own. Backtest used the Nasdaq names.
GICS_TO_NASDAQ = {'Information Technology': 'Technology', 'Health Care': 'Health Care', 'Industrials': 'Industrials',
                  'Energy': 'Energy', 'Financials': 'Finance', 'Consumer Discretionary': 'Consumer Discretionary',
                  'Materials': 'Basic Materials', 'Real Estate': 'Real Estate', 'Communication': 'Telecommunications',
                  'Consumer Staples': 'Consumer Staples', 'Utilities': 'Utilities'}


CORE = ('Technology', 'Industrials', 'Energy')   # strongest sectors in the 26 Dec 2026 backtest
CORE_R2K = ('Health Care',)                       # strong only for Russell 2000 members


def is_core(nsector, in_r2k):
    """True if the stock is in a sector that did well in the backtest (shown as a badge; not a filter)."""
    return nsector in CORE or (nsector in CORE_R2K and bool(in_r2k))


def eligible(u, sectors=None, r2k_only=(), mcap=(100e6, 10e9)):
    """Rows that pass the market-cap rule ($100M–10B) and, if sectors is given, the sector rule.
    Default: every sector. Stocks with no market cap on the Nasdaq list are kept only if they are Russell 2000 members."""
    ns = u.get('NSector', pd.Series('', index=u.index)).fillna('')
    ns = ns.where(ns != '', u.Sector.map(GICS_TO_NASDAQ).fillna(''))
    r2k = u.get('InR2K', pd.Series(False, index=u.index)).fillna(False).astype(bool)
    sec_ok = pd.Series(True, index=u.index) if sectors is None else (ns.isin(sectors) | (ns.isin(r2k_only) & r2k))
    mc = pd.to_numeric(u.get('MarketCap', pd.Series(np.nan, index=u.index)), errors='coerce')
    mc_ok = mc.between(*mcap) | (mc.isna() & r2k)
    return u[sec_ok & mc_ok].assign(NSector=ns[sec_ok & mc_ok])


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
