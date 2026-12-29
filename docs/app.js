/* yx Screener: reads the JSON files in data/ that the GitHub Actions scans write, and draws each tab. */
const view = document.getElementById('view');
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const cache = {};
async function load(path, optional) {
  if (cache[path]) return cache[path];
  const r = await fetch(`data/${path}?v=${Date.now()}`);
  if (!r.ok) { if (optional) return null; throw new Error(`Couldn't load ${path} (${r.status})`); }
  return (cache[path] = await r.json());
}
const fx = (v, d = 2) => (v == null ? '–' : Number(v).toFixed(d));
const pct = v => (v == null ? '–' : `<span class="${v >= 0 ? 'up' : 'down'}">${v >= 0 ? '+' : ''}${Number(v).toFixed(1)}%</span>`);
const big = n => (n == null ? '–' : n >= 1e9 ? (n / 1e9).toFixed(2) + 'B' : n >= 1e6 ? (n / 1e6).toFixed(2) + 'M' : n >= 1e3 ? Math.round(n / 1e3) + 'K' : String(n));
const day = s => new Date(s + 'T12:00:00Z').toLocaleDateString('en-SG', { day: 'numeric', month: 'short' });
const ago = iso => {
  const m = Math.round((Date.now() - new Date(iso)) / 60000);
  return m < 60 ? `${m} min ago` : m < 1440 ? `${Math.round(m / 60)} h ago` : `${Math.round(m / 1440)} d ago`;
};
const ACC_KEY = 'yx_account';
function getAcct() { try { return JSON.parse(localStorage.getItem(ACC_KEY)) || {}; } catch (e) { return {}; } }
function setAcct(v) { try { localStorage.setItem(ACC_KEY, JSON.stringify(v)); } catch (e) {} }
function sizeFor(entry, stop, grade, bonus) {
  const a = getAcct();
  if (!a.size || !(entry > stop)) return null;
  const pct = (grade === 'A' ? (a.pctA || 4) : (a.pctB || 2)) + (bonus ? 1 : 0);
  const risk = a.size * pct / 100, cap = Math.floor(a.size * 0.30 / entry);
  let sh = Math.floor(risk / (entry - stop)); const capped = sh > cap; sh = Math.min(sh, cap);
  return { sh, value: sh * entry, pct: sh * entry / a.size * 100, risk: sh * (entry - stop), capped };
}
const sharesCell = (entry, stop, grade, bonus) => { const z = sizeFor(entry, stop, grade, bonus); return z ? `<b>${z.sh.toLocaleString()}</b><div class="muted" style="font-size:12px">$${Math.round(z.value).toLocaleString()} · ${z.pct.toFixed(0)}%${z.capped ? ' (30% cap)' : ''}</div>` : '<a href="#/swing/market" style="font-size:12px">set account</a>'; };
const sgnPct = v => { if (v == null || !isFinite(v)) return '–'; const r = +v.toFixed(1); return `${r < 0 ? '−' : '+'}${Math.abs(r).toFixed(1)}%`; };
const pill = (txt, c, bg) => `<span style="display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600;white-space:nowrap;color:${c};background:${bg};margin:1px 2px 1px 0">${txt}</span>`;
function flags(x) {
  let h = '';
  if (x.setup) h += x.setup === 'Flag' ? pill(`Flag · ${x.flag_days}d, ${fx(x.flag_range_pct, 1)}%`, 'var(--blue)', 'var(--line2)') : pill('Bounce', 'var(--blue)', 'var(--line2)');
  if (x.grade) h += x.grade === 'A' ? pill('A setup · 4% risk', 'var(--green)', 'var(--green-bg)') : pill('B setup · 2% risk', 'var(--amber)', 'var(--line2)');
  else if ('grade' in x) h += pill(`No grade · ADX ${fx(x.adx, 1)}`, 'var(--muted)', 'var(--line2)');
  if (x.marubozu) h += pill('Marubozu · +1% risk', 'var(--green)', 'var(--green-bg)');
  if (x.core_sector === true) h += pill('Strong sector', 'var(--green)', 'var(--green-bg)');
  else if (x.core_sector === false) h += pill('Weak sector', 'var(--amber)', 'var(--line2)');
  if (x.sector_etf) h += x.sector_up ? pill(`${x.sector_etf} ↑`, 'var(--green)', 'var(--green-bg)') : pill(`${x.sector_etf} ↓`, 'var(--red)', 'var(--red-bg)');
  if (x.cvd != null) h += x.cvd_ok ? pill('CVD +', 'var(--green)', 'var(--green-bg)') : pill('CVD −', 'var(--red)', 'var(--red-bg)');
  if (x.iwm_up === false) h += pill('IWM ↓', 'var(--red)', 'var(--red-bg)');
  if (x.earnings) h += x.earnings_days != null && x.earnings_days <= 7 ? pill(`⚠ Earnings ${day(x.earnings)}`, 'var(--red)', 'var(--red-bg)') : pill(`Earnings ${day(x.earnings)}`, 'var(--muted)', 'var(--line2)');
  return h || '<span class="muted">–</span>';
}
const tkLink = t => `<a class="tk" href="#/swing/chart/${esc(t)}">${esc(t)} ↗</a>`;
const section = (title, sub, color, body) => `<section class="card" style="overflow:hidden">
  <div class="sec-head"><span class="dot" style="background:${color}"></span><h2>${title}</h2><span class="muted">${sub}</span></div>${body}</section>`;
const empty = (title, text) => `<div class="empty"><b>${title}</b><p>${text}</p></div>`;

const SWING_TABS = s => [
  ['market', 'Market'], ['triggered', `Triggered (${s ? s.TRIGGERED.length : '–'})`], ['waiting', `Waiting (${s ? s.WAITING.length : '–'})`],
  ['forming', `Forming (${s ? s.FORMING.length : '–'})`], ['sectors', 'Sectors'], ['check', 'Check a stock'], ['news', 'News'], ['history', `History${s && s.history ? ` (${s.history.signals})` : ''}`]];
const DAY_TABS = [['demo', 'Demo replay'], ['gappers', 'Top gappers'], ['momentum', 'High-of-day momentum'], ['news', 'News & halts']];

function header(mode, tab, s, d) {
  document.querySelectorAll('.mode a').forEach(a => a.classList.toggle('on', a.dataset.mode === mode));
  const tabs = mode === 'day' ? DAY_TABS : SWING_TABS(s);
  document.getElementById('tabs').innerHTML = tabs.map(([k, l]) => `<a href="#/${mode}/${k}" class="${k === tab ? 'on' : ''}">${esc(l)}</a>`).join('');
  const st = document.getElementById('status');
  if (mode === 'swing' && s) st.textContent = `Data as of ${day(s.as_of)} US close · ${s.scanned.toLocaleString()} stocks · updated ${ago(s.built)}`;
  else if (mode === 'day' && d && d.demo) st.textContent = `DEMO replay · ${d.days.length} past days as of ${d.days[0] ? d.days[0].snapshot : '10:30'} ET · not live`;
  else if (mode === 'day') st.textContent = d ? `Scan at ${new Date(d.built).toLocaleTimeString('en-US', { timeZone: 'America/New_York', hour: 'numeric', minute: '2-digit' })} ET (${d.session}) · ${ago(d.built)}` : 'No day scan yet';
}

function banner(s) {
  const iwm = s.indexes.find(x => x.ticker === 'IWM');
  const iwmUp = iwm ? iwm.state === 'Uptrend' : true;
  const on = s.market_uptrend && iwmUp;
  const iwmLine = iwm ? `<p class="sub" style="margin-top:6px">IWM (small caps, must be in an uptrend): <b style="color:${iwmUp ? 'var(--green)' : 'var(--red)'}">${iwm.state}</b></p>` : '';
  const id = s.idle;
  const idleLine = id ? `<p class="sub" style="margin-top:6px">Idle money: <b style="color:${id.hold === 'QQQ' ? 'var(--green)' : 'var(--amber)'}">${id.hold === 'QQQ' ? 'Hold QQQ' : 'Hold cash'}</b> · QQQ ${fx(id.close)} is ${id.close > id.sma200 ? 'above' : 'below'} its 200-day SMA (${fx(id.sma200)})</p>` : '';
  const why = !s.market_uptrend ? 'QQQ is not in an uptrend' : 'IWM is not in an uptrend';
  return (on
    ? `<section class="banner on"><span class="dot" style="background:var(--green);width:12px;height:12px"></span><div><p><b>Market filter on: QQQ and IWM are in uptrends</b></p><p class="sub">Long swing trades allowed. A setups (ADX 30–40) risk 4%, B setups (ADX 40–50) risk 2%; add the same size at +1R; max hold 20 days, max 10 open, 5 new trades a week.</p></div></section>`
    : `<section class="banner off"><span class="dot" style="background:var(--red);width:12px;height:12px"></span><div><p><b>Market filter off: ${why}</b></p><p class="sub">No new long swing trades. Triggers are held back until QQQ and IWM are both in uptrends.</p></div></section>`).replace('</div></section>', iwmLine + idleLine + '</div></section>');
}

/* ---------- swing pages ---------- */
function market(s) {
  const cards = s.indexes.map(x => `<div class="card pad idx">
    <div style="display:flex;justify-content:space-between;gap:10px;align-items:center"><h2>${esc(x.name)} (${esc(x.ticker)})</h2><span class="chip ${x.state}">${x.state}</span></div>
    <p class="big num">${fx(x.close)}</p>
    <ul><li>Close ${x.close > x.sma50 ? 'above' : 'below'} 50 SMA (${fx(x.sma50)})</li><li>9 EMA ${x.ema9 > x.ema21 ? 'above' : 'below'} 21 EMA (${fx(x.ema9)} vs ${fx(x.ema21)})</li><li>ADX ${fx(x.adx, 1)}: ${x.adx >= 25 ? 'strong trend' : 'weak trend'}</li></ul>
    <div class="rets"><span>5d ${pct(x.r5)}</span><span>20d ${pct(x.r20)}</span><span>60d ${pct(x.r60)}</span></div>
    ${x.ticker === s.market ? '<p class="warn" style="font-size:12px;margin-top:8px">Your market filter</p>' : ''}</div>`).join('');
  const stat = (l, n, c, sub, h) => `<a class="card stat" href="#/swing/${h}"><span class="muted">${l}</span><b style="color:${c}">${n}</b><span class="muted">${sub}</span></a>`;
  const adxOk = s.WAITING.filter(x => x.adx_ok).length;
  const lead = s.sectors.filter(x => x.state === 'Uptrend').map(x => x.name);
  return `<h1>Market</h1>${banner(s)}<div class="grid">${cards}</div>
  <div class="grid small">${stat('Triggered', s.TRIGGERED.length, 'var(--green)', 'Every rule passed: buy at the next open', 'triggered')}
  ${stat('Waiting for trigger', s.WAITING.length, 'var(--amber)', `${adxOk} with ADX 30–50`, 'waiting')}
  ${stat('Forming', s.FORMING.length, 'var(--blue)', 'Surged, not yet back to the EMAs', 'forming')}
  ${stat('Sectors in uptrend', lead.length, 'var(--text)', esc(lead.slice(0, 3).join(', ') || 'None'), 'sectors')}</div>
  <section class="card pad" style="display:flex;flex-wrap:wrap;gap:12px 24px;align-items:center"><div style="flex:1 1 380px">
  <h2>Today's playbook: ${s.market_uptrend && s.iwm_uptrend !== false ? 'uptrend' : 'no uptrend'}</h2>
  <p class="muted" style="font-size:14px;margin-top:4px">${s.market_uptrend ? 'Take triggers that pass every rule (CVD and IWM included) at the next open. Sell just enough QQQ to pay for each one.' : 'Mostly cash. Build the leaders list (stocks holding above their 50 SMA while the market falls) so you are ready when QQQ turns up.'}</p></div>
  <a class="btn" href="#/swing/sectors">See leading sectors</a></section>
  ${acctCard()}`;
}
function acctCard() {
  const a = getAcct();
  setTimeout(() => {
    const f = document.getElementById('acct');
    if (f) f.onsubmit = e => { e.preventDefault(); setAcct({ size: +f.size.value || 0, pctA: +f.pctA.value || 4, pctB: +f.pctB.value || 2 }); route(); };
  });
  return `<section class="card pad"><h2>Position size</h2><p class="muted" style="margin:4px 0 12px">Used for the share counts on Triggered, Waiting and each chart: shares = account × risk % ÷ (entry − stop), capped so no position is over 30% of the account. A setups (ADX 30–40) use the A risk, B setups (ADX 40–50) the B risk. Saved on this device only.</p>
  <form id="acct" style="display:flex;flex-wrap:wrap;gap:12px;align-items:flex-end">
    <label class="muted">Account size (US$)<br><input name="size" type="number" inputmode="decimal" min="0" step="100" value="${a.size || ''}" placeholder="e.g. 145000" style="margin-top:4px;padding:10px;border-radius:8px;border:1px solid var(--btn);background:var(--bg);color:var(--text);width:160px;font:inherit"></label>
    <label class="muted">A setup risk (%)<br><input name="pctA" type="number" inputmode="decimal" min="0.1" max="10" step="0.1" value="${a.pctA || 4}" style="margin-top:4px;padding:10px;border-radius:8px;border:1px solid var(--btn);background:var(--bg);color:var(--text);width:100px;font:inherit"></label>
    <label class="muted">B setup risk (%)<br><input name="pctB" type="number" inputmode="decimal" min="0.1" max="10" step="0.1" value="${a.pctB || 2}" style="margin-top:4px;padding:10px;border-radius:8px;border:1px solid var(--btn);background:var(--bg);color:var(--text);width:100px;font:inherit"></label>
    <button class="btn" type="submit" style="background:var(--accent);border-color:var(--accent);color:#fff">Save</button>
  </form>${a.size ? `<p class="muted" style="margin-top:10px">Risking about US$${Math.round(a.size * (a.pctA || 4) / 100).toLocaleString()} on A setups and US$${Math.round(a.size * (a.pctB || 2) / 100).toLocaleString()} on B setups.</p>` : ''}</section>`;
}

function triggered(s) {
  const rows = s.TRIGGERED.map(x => `<tr><th>${tkLink(x.ticker)}</th><td style="white-space:normal;min-width:120px">${flags(x)}</td><td class="r">${fx(x.close)}</td><td class="r down">${fx(x.stop)}</td><td class="r">−${fx(x.stop_pct, 1)}%</td><td class="r">${x.add_at ? fx(x.add_at) : '–'}</td><td class="r up">${fx(x.target_3R)}</td><td class="r">${sharesCell(x.close, x.stop, x.grade, x.marubozu)}</td><td class="r">${fx(x.adx, 1)}</td><td class="r">${fx(x.trig_vol_x, 1)}×</td><td class="hide-sm">${esc(x.name)}</td></tr>`).join('');
  const body = rows ? `<div class="tw"><table><thead><tr><th>Ticker</th><th>Flags</th><th class="r">Close</th><th class="r">Stop (est.)</th><th class="r">Risk</th><th class="r">Add at +1R</th><th class="r">3R target</th><th class="r">Shares</th><th class="r">ADX</th><th class="r">Volume</th><th class="hide-sm">Name</th></tr></thead><tbody>${rows}</tbody></table></div>`
    : empty('Nothing triggered today', s.market_uptrend ? 'No stock closed above its bounce or flag high on 1.5× volume.' : `The market filter is off. <a href="#/swing/waiting">See the ${s.WAITING.length} stocks waiting for a trigger</a>.`);
  return `<h1>Triggered</h1>${banner(s)}${section('Triggered today', 'Every rule passed, CVD included: buy at the next open', 'var(--green)', body)}`;
}

function waiting(s) {
  const rows = s.WAITING.map(x => `<tr><th>${tkLink(x.ticker)}</th><td style="white-space:normal;min-width:120px">${flags(x)}</td><td class="r">${fx(x.close)}</td><td class="r">${fx(x.trigger_above)}</td><td class="r">${sgnPct((x.trigger_above / x.close - 1) * 100)}</td><td class="r down">${x.stop ? fx(x.stop) : '–'}</td><td class="r">${x.add_at ? fx(x.add_at) : '–'}</td><td class="r">${x.stop ? sharesCell(x.trigger_above, x.stop, x.grade) : '–'}</td><td class="r ${x.adx_ok ? 'up' : ''}" style="${x.adx_ok ? '' : 'color:var(--dim)'}">${fx(x.adx, 1)} ${x.adx_ok ? '✓' : '✕'}</td><td class="r">${big(x.need_volume)}</td><td>${day(x.bounce_date)}</td><td class="hide-sm">${esc(x.name)}</td></tr>`).join('');
  const body = rows ? `<div class="tw"><table><thead><tr><th>Ticker</th><th>Flags</th><th class="r">Close</th><th class="r">Trigger above</th><th class="r">Distance</th><th class="r">Est. stop</th><th class="r">Add at +1R</th><th class="r">Shares at trigger</th><th class="r">ADX 30–50</th><th class="r">Volume needed</th><th>Bounce / flag</th><th class="hide-sm">Name</th></tr></thead><tbody>${rows}</tbody></table></div>`
    : empty('No bounces or flags right now', 'Stocks move here when they bounce off the 9 or 21 EMA, or form a tight flag after a surge.');
  return `<h1>Waiting for trigger</h1>${section(`${s.WAITING.length} stocks`, 'Bounce or tight flag: needs a close above the bounce or flag high on 1.5× volume within 3 days, with ADX 30–50 and CVD positive. A marubozu trigger candle adds 1% risk. Tap a ticker for its chart.', 'var(--amber)', body)}`;
}

function forming(s) {
  const ST = { above: ['Above the EMAs', 'var(--blue)', 'waiting for a pullback'], between: ['Between the EMAs', 'var(--amber)', 'watch the 21 EMA'], below: ['Below the 21 EMA', 'var(--red)', 'needs a close back above it'] };
  const rows = s.FORMING.map(x => { const st = ST[x.status] || ST.above; return `<tr><th>${tkLink(x.ticker)}</th><td><span style="color:${st[1]};font-weight:600">${st[0]}</span><div class="muted" style="font-size:12px">${st[2]}${x.failed_bounce ? ` · bounce on ${day(x.failed_bounce)} failed` : ''}</div></td><td style="white-space:normal;min-width:110px">${flags(x)}</td><td class="r">${fx(x.close)}</td><td class="r">${fx(x.pct_above_ema9, 1)}%</td><td>${day(x.surge_date)}</td><td class="r up">+${fx(x.surge_gain_pct, 1)}%</td><td class="r">${fx(x.adx, 1)}</td><td class="hide-sm">${esc(x.name)}</td></tr>`; }).join('');
  const body = rows ? `<div class="tw"><table><thead><tr><th>Ticker</th><th>Where it is</th><th>Flags</th><th class="r">Close</th><th class="r">vs 9 EMA</th><th>Surge day</th><th class="r">Surge gain</th><th class="r">ADX</th><th class="hide-sm">Name</th></tr></thead><tbody>${rows}</tbody></table></div>`
    : empty('No recent surges', 'Stocks appear here the day they surge on 3× volume and +10–25%.');
  return `<h1>Forming</h1>${section(`${s.FORMING.length} stocks`, 'Surged in the last 6 days. Sorted by setup quality: above the EMAs first, then between them, then below the 21 EMA. Tap a ticker for its chart.', 'var(--blue)', body)}`;
}

function sectors(s) {
  const max = Math.max(5, ...s.sectors.map(x => Math.abs(x.r20 || 0)));
  const rows = s.sectors.map((x, i) => {
    const w = Math.min(100, Math.abs(x.r20 || 0) / max * 100), c = (x.r20 || 0) >= 0 ? 'var(--green)' : 'var(--red)';
    const sc = x.small_caps, b = sc ? sc.breadth : null;
    return `<tr><td class="muted">${i + 1}</td><th>${sc ? `<a class="tk" href="#/swing/sector/${x.ticker}">${esc(x.name)} ›</a>` : esc(x.name)}${i < 3 ? ' <span class="up" style="font-size:11px">TOP 3</span>' : ''}</th><td class="muted hide-sm">${x.ticker}</td><td class="r">${pct(x.r5)}</td>
    <td class="r">${pct(x.r20)}<span class="bar" style="justify-content:${(x.r20 || 0) >= 0 ? 'flex-start' : 'flex-end'}"><span style="width:${w}%;background:${c}"></span></span></td><td class="r">${pct(x.r60)}</td><td><span class="chip ${x.state}">${x.state}</span></td><td class="r hide-sm">${b == null ? '–' : `<span class="${b >= 60 ? 'up' : b <= 30 ? 'down' : 'warn'}">${b}%</span>`}</td></tr>`;
  }).join('');
  const up = s.sectors.filter(x => x.state === 'Uptrend').map(x => x.name);
  return `<h1>Leading sectors</h1>${section('Ranked by 20-day return', up.length ? `${up.length} in uptrends: ${esc(up.join(', '))}` : 'None in an uptrend', 'var(--green)',
    `<div class="tw"><table><thead><tr><th>#</th><th>Sector</th><th class="hide-sm">ETF</th><th class="r">5 days</th><th class="r">20 days</th><th class="r">60 days</th><th>Trend</th><th class="r hide-sm">Small caps in uptrend</th></tr></thead><tbody>${rows}</tbody></table></div>`)}
  <p class="muted">Tap a sector to see its sub-sectors. Returns and trends are from the sector ETFs (large caps); "small caps in uptrend" is the share of your Russell 2000 stocks in that sector above their 50 SMA with the 9 EMA over the 21 EMA.</p>
  <p class="muted">Context only: in your Russell 2000 backtest, trading only the top 3 sectors didn't improve results.</p>`;
}

function sectorPage(s, etf) {
  const x = s.sectors.find(r => r.ticker === etf), sc = x && x.small_caps;
  if (!sc) return `<h1>Sector</h1>${empty('No sub-sector data', 'It is built in the daily scan.')}`;
  const rank = s.sectors.indexOf(x) + 1;
  const bar = v => `<span class="bar"><span style="width:${v}%;background:${v >= 60 ? 'var(--green)' : v <= 30 ? 'var(--red)' : 'var(--amber)'}"></span></span>`;
  const rows = sc.subs.map(r => `<tr><th style="white-space:normal;min-width:160px">${esc(r.name)}</th><td class="r">${r.n}</td><td class="r">${pct(r.r5)}</td><td class="r">${pct(r.r20)}</td><td class="r">${pct(r.r60)}</td>
    <td class="r">${r.breadth}%${bar(r.breadth)}</td><td><span class="chip ${r.state}">${r.state}</span></td>
    <td style="white-space:normal;min-width:180px">${r.leaders.map(l => `<a class="tk" href="https://www.tradingview.com/chart/?symbol=${encodeURIComponent(l.ticker)}" target="_blank" rel="noopener" title="${esc(l.name)}">${esc(l.ticker)}</a> <span class="${l.r20 >= 0 ? 'up' : 'down'}" style="font-size:12px">${l.r20 >= 0 ? '+' : ''}${fx(l.r20, 0)}%</span>`).join(' · ')}</td>
    <td style="white-space:normal">${r.on_lists.map(o => `<a class="tk" href="#/swing/chart/${esc(o.ticker)}">${esc(o.ticker)}</a> <span class="muted" style="font-size:12px">${esc(o.list)}</span>`).join('<br>') || '<span class="muted">–</span>'}</td></tr>`).join('');
  const others = s.sectors.map(r => `<a href="#/swing/sector/${r.ticker}" class="${r.ticker === etf ? 'on' : ''}">${esc(r.name)}</a>`).join('');
  return `<div style="display:flex;flex-wrap:wrap;align-items:baseline;gap:6px 14px"><a href="#/swing/sectors" style="text-decoration:none;font-size:14px">← Sectors</a><h1>${esc(x.name)}</h1><span class="chip ${x.state}">${x.state}</span></div>
  <div class="chips">${others}</div>
  <div class="grid small">
    <div class="card stat"><span class="muted">Sector ETF (${esc(x.ticker)}) 20 days</span><b>${pct(x.r20)}</b><span class="muted">Rank ${rank} of ${s.sectors.length}</span></div>
    <div class="card stat"><span class="muted">Your small caps, median 20 days</span><b>${pct(sc.r20)}</b><span class="muted">${sc.stocks} Russell 2000 stocks</span></div>
    <div class="card stat"><span class="muted">Small caps in uptrend</span><b class="${sc.breadth >= 60 ? 'up' : sc.breadth <= 30 ? 'down' : 'warn'}">${sc.breadth}%</b><span class="muted">Above 50 SMA, 9 EMA &gt; 21 EMA</span></div>
  </div>
  ${section('Sub-sectors', 'Ranked by median 20-day return of the stocks in each', 'var(--green)', `<div class="tw"><table><thead><tr><th>Sub-sector</th><th class="r">Stocks</th><th class="r">5 days</th><th class="r">20 days</th><th class="r">60 days</th><th class="r">In uptrend</th><th>Trend</th><th>Leaders (20 days)</th><th>On your lists</th></tr></thead><tbody>${rows}</tbody></table></div>`)}
  <p class="muted">Returns are the median of the stocks in each sub-sector, so one big mover can't skew them. Trend: Uptrend = 60%+ of its stocks in an uptrend, Downtrend = 30% or less. Sub-sectors with fewer than 4 stocks are grouped under Other. Industry labels come from Nasdaq's listings.</p>`;
}

function historyPage(h) {
  if (!h || !h.trades || !h.trades.length) return `<h1>Signal history</h1>${section('No signals yet', '', 'var(--blue)', empty('Nothing recorded yet', 'Every Triggered signal is saved here from now on and followed day by day with your rules: stop, add at +1R, half at 3R, then the 21 EMA or 20 days.'))}`;
  const m = h.summary || {};
  const stat = (l, v, sub) => `<div class="card stat"><span class="muted">${l}</span><b>${v}</b><span class="muted">${sub}</span></div>`;
  const chip = st => st === 'closed' ? pill('Closed', 'var(--muted)', 'var(--line2)') : st === 'open' ? pill('Open', 'var(--blue)', 'rgba(88,166,255,.15)') : pill('Buys at next open', 'var(--amber)', 'var(--amber-bg)');
  const rows = h.trades.slice().sort((a, b) => b.signal_date.localeCompare(a.signal_date)).map(t => {
    const r = t.status === 'closed' ? t.result_R : t.open_R;
    const rTxt = r == null ? '–' : `<b class="${r >= 0 ? 'up' : 'down'}">${r >= 0 ? '+' : ''}${fx(r, 2)}R</b>${t.status === 'open' ? '<div class="muted" style="font-size:12px">open</div>' : ''}`;
    const ex = (t.exits || []).map(e => `${day(e.date)} ${esc(e.reason)} @ ${fx(e.price)}`).join('<br>') || '<span class="muted">–</span>';
    const fl = [t.iwm_up === false ? pill('IWM ↓', 'var(--red)', 'var(--red-bg)') : t.iwm_up ? pill('IWM ↑', 'var(--green)', 'var(--green-bg)') : '', t.sector_up === false ? pill('Sector ↓', 'var(--red)', 'var(--red-bg)') : t.sector_up ? pill('Sector ↑', 'var(--green)', 'var(--green-bg)') : '', t.earnings_days != null && t.earnings_days <= 7 ? pill('Earnings ≤7d', 'var(--red)', 'var(--red-bg)') : ''].join('');
    return `<tr><th><a class="tk" href="https://www.tradingview.com/chart/?symbol=${encodeURIComponent(t.ticker)}" target="_blank" rel="noopener">${esc(t.ticker)}</a></th><td>${chip(t.status)}</td><td class="r">${rTxt}</td><td>${day(t.signal_date)}</td><td class="r">${fx(t.fill)}</td><td class="r down">${fx(t.stop)}</td><td style="white-space:normal;min-width:200px;font-size:13px">${ex}</td><td style="white-space:normal;min-width:110px">${fl || '<span class="muted">–</span>'}</td></tr>`;
  }).join('');
  return `<h1>Signal history</h1>
  <div class="grid small">${stat('Signals', m.signals ?? 0, `${m.open || 0} open · ${m.pending || 0} waiting to fill`)}${stat('Win rate', m.win_rate == null ? '–' : m.win_rate + '%', `${m.closed || 0} closed · backtest 45%`)}${stat('Average R', m.avg_R == null ? '–' : (m.avg_R >= 0 ? '+' : '') + fx(m.avg_R, 2) + 'R', 'backtest +0.29R')}${stat('Total R', m.total_R == null ? '–' : (m.total_R >= 0 ? '+' : '') + fx(m.total_R, 2) + 'R', 'closed trades')}</div>
  ${section('Every Triggered signal', 'Followed with your rules from the next open. Newest first.', 'var(--blue)', `<div class="tw"><table><thead><tr><th>Ticker</th><th>Status</th><th class="r">Result</th><th>Signal</th><th class="r">Fill</th><th class="r">Stop</th><th>Exits</th><th>At signal</th></tr></thead><tbody>${rows}</tbody></table></div>`)}
  <p class="muted">Fills are the next day's open; if a day touches both the stop and 3R, the stop is assumed first. Judge it after about 30 closed trades, not before.</p>`;
}

function newsList(items, link) {
  if (!items.length) return empty('No news in the last few days', 'News for stocks on your lists appears here after each scan.');
  return `<ul class="news">${items.map(n => `<li data-tag="${esc(n.tag)}">
    ${link ? `<a class="tkbox" href="#/swing/chart/${esc(n.ticker)}">${esc(n.ticker)}</a>` : `<span class="tkbox">${esc(n.ticker)}</span>`}
    <div class="body"><p class="title">${esc(n.title)}</p>
    <p class="muted">${esc(n.source)} · ${ago(n.time)} · ${esc(n.tag)}</p>
    ${n.summary ? `<p class="sum">${esc(n.summary)}</p>` : ''}
    ${n.why ? `<p class="sum"><b style="color:var(--text)">Why it matters:</b> ${esc(n.why)}</p>` : ''}
    <a class="read" href="${esc(n.url)}" target="_blank" rel="noopener">Read full article ↗</a></div></li>`).join('')}</ul>`;
}

function newsPage(news) {
  if (!news) return `<h1>News</h1>${section('News', '', 'var(--blue)', empty('No news yet', 'News is fetched in the daily scan on GitHub.'))}`;
  const tags = ['All', ...new Set(news.items.map(n => n.tag))];
  setTimeout(() => document.querySelectorAll('.filters .pill').forEach(b => b.onclick = () => {
    document.querySelectorAll('.filters .pill').forEach(x => x.classList.toggle('on', x === b));
    document.querySelectorAll('.news li').forEach(li => li.style.display = b.dataset.t === 'All' || li.dataset.tag === b.dataset.t ? '' : 'none');
  }));
  return `<h1>News</h1><section class="card" style="overflow:hidden"><div class="filters">${tags.map((t, i) => `<button class="pill ${i ? '' : 'on'}" data-t="${esc(t)}">${esc(t)}</button>`).join('')}</div>${newsList(news.items, true)}</section>
  <p class="muted">Summaries come with each article from Yahoo Finance${news.items.some(n => n.why) ? '; “Why it matters” is written by Claude' : ''}.</p>`;
}

/* ---------- chart page ---------- */
let chart;
function ema(vals, span) { const k = 2 / (span + 1); let e; return vals.map(v => (e = e == null ? v : v * k + e * (1 - k))); }
function weekly(c) {
  const out = [];
  for (const b of c) {
    const d = new Date(b.time + 'T00:00:00Z'); d.setUTCDate(d.getUTCDate() - ((d.getUTCDay() + 6) % 7));
    const wk = d.toISOString().slice(0, 10), last = out[out.length - 1];
    if (last && last.time === wk) { last.high = Math.max(last.high, b.high); last.low = Math.min(last.low, b.low); last.close = b.close; last.volume += b.volume; }
    else out.push({ ...b, time: wk });
  }
  return out;
}
function drawChart(c, tf) {
  const box = document.getElementById('chart');
  if (chart) { chart.remove(); chart = null; }
  if (!window.LightweightCharts) { box.innerHTML = '<p class="muted">Chart library did not load. Check your connection.</p>'; return; }
  chart = LightweightCharts.createChart(box, {
    autoSize: true, layout: { background: { color: '#161B22' }, textColor: '#8B949E', fontFamily: 'Inter, sans-serif' },
    grid: { vertLines: { visible: false }, horzLines: { color: '#20262F' } }, rightPriceScale: { borderColor: '#262C36' },
    timeScale: { borderColor: '#262C36' }, crosshair: { mode: 0 } });
  const candles = tf === 'W' ? weekly(c.candles) : c.candles;
  const cs = chart.addCandlestickSeries({ upColor: '#3FB950', downColor: '#F85149', borderVisible: false, wickUpColor: '#3FB950', wickDownColor: '#F85149' });
  cs.setData(candles.map(({ volume, ...b }) => b));
  const vs = chart.addHistogramSeries({ priceScaleId: '', priceFormat: { type: 'volume' }, lastValueVisible: false, priceLineVisible: false });
  vs.priceScale().applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
  vs.setData(candles.map(b => ({ time: b.time, value: b.volume, color: b.close >= b.open ? 'rgba(63,185,80,.45)' : 'rgba(248,81,73,.45)' })));
  cs.priceScale().applyOptions({ scaleMargins: { top: 0.08, bottom: 0.25 } });
  const line = (data, color) => chart.addLineSeries({ color, lineWidth: 2, lastValueVisible: false, priceLineVisible: false, crosshairMarkerVisible: false }).setData(data);
  if (tf === 'W') {
    const closes = candles.map(b => b.close);
    line(ema(closes, 9).map((v, i) => ({ time: candles[i].time, value: v })), '#58A6FF');
    line(ema(closes, 21).map((v, i) => ({ time: candles[i].time, value: v })), '#D29922');
  } else {
    line(c.lines.sma50, '#8B949E'); line(c.lines.ema21, '#D29922'); line(c.lines.ema9, '#58A6FF');
    cs.setMarkers(c.markers.slice().sort((a, b) => a.time.localeCompare(b.time)).map(m => m.kind === 'surge'
      ? { time: m.time, position: 'belowBar', color: '#3FB950', shape: 'arrowUp', text: 'Surge' }
      : { time: m.time, position: 'belowBar', color: '#D29922', shape: 'arrowUp', text: m.kind === 'flag' ? 'Flag' : 'Bounce' }));
  }
  if (c.levels) {
    cs.createPriceLine({ price: c.levels.entry, color: '#3FB950', lineStyle: 2, lineWidth: 1, title: c.levels.label || 'Trigger' });
    if (c.levels.trigger && Math.abs(c.levels.trigger - c.levels.entry) > 0.005) cs.createPriceLine({ price: c.levels.trigger, color: '#D29922', lineStyle: 2, lineWidth: 1, title: 'Trigger' });
    cs.createPriceLine({ price: c.levels.stop, color: '#F85149', lineStyle: 2, lineWidth: 1, title: 'Stop' });
  }
  chart.timeScale().setVisibleLogicalRange({ from: candles.length - (tf === 'W' ? 30 : 70), to: candles.length + 2 });
}

async function chartPage(s, tk) {
  const c = await load(`charts/${tk}.json`, true);
  if (!c) return `<h1>${esc(tk)}</h1>${empty('Not on today\'s lists', 'Charts are kept for stocks in Triggered, Waiting or Forming.')}`;
  const list = s[c.kind.toUpperCase()].map(x => x.ticker), i = list.indexOf(tk);
  const back = { triggered: 'Triggered', waiting: 'Waiting', forming: 'Forming' }[c.kind];
  const prv = list[(i - 1 + list.length) % list.length], nxt = list[(i + 1) % list.length];
  const L = c.levels, mk = (l, v, col) => `<div><span class="muted">${l}</span><b class="num" style="color:${col || 'var(--text)'}">${v}</b></div>`;
  const plan = L ? `<section class="card pad"><h2 style="margin-bottom:12px">Trade plan if it triggers</h2><div class="plan">
      ${mk('Entry (est.)', fx(L.entry))}${mk(`Stop (−${fx((1 - L.stop / L.entry) * 100, 1)}%)`, fx(L.stop), 'var(--red)')}
      ${L.setup ? mk('Pattern', L.setup === 'Flag' ? 'Tight flag' : 'Bounce', 'var(--blue)') : ''}${L.grade ? mk('Setup', (L.grade === 'A' ? 'A · ' : 'B · ') + (L.risk_pct || (L.grade === 'A' ? 4 : 2)) + '% risk' + (L.marubozu ? ' (marubozu +1%)' : ''), L.grade === 'A' ? 'var(--green)' : 'var(--amber)') : ''}${L.add_at ? mk('Add same size at +1R', fx(L.add_at), 'var(--blue)') : ''}
      ${mk('Sell half at 3R', fx(L.target), 'var(--green)')}${mk('Risk per share', fx(L.entry - L.stop))}${(() => { const z = sizeFor(L.entry, L.stop, L.grade, L.marubozu); return z ? mk('Shares', z.sh.toLocaleString()) + mk('Position', '$' + Math.round(z.value).toLocaleString() + ' (' + z.pct.toFixed(0) + '%)') : mk('Shares', '<a href="#/swing/market" style="font-size:14px">set account</a>'); })()}</div>
      <p class="muted" style="margin-top:12px">Shares = your account × risk % ÷ risk per share, max 30% of the account. Recalculate the stop from your actual fill: 12–20% below it, or the swing low (flag low for flags) in between. A marubozu trigger candle (green, body 80%+ of the day's range) adds 1% risk. At +1R, buy the same number of shares again and move the stop on everything to your entry. Sell half of everything at 3R; sell the rest on a close below the 21 EMA or after 20 days.</p></section>`
    : `<section class="card pad"><h2 style="margin-bottom:12px">What to wait for</h2><div class="plan">${mk('9 EMA', fx(c.ema_now.ema9), 'var(--blue)')}${mk('21 EMA', fx(c.ema_now.ema21), 'var(--amber)')}</div>
      <p class="muted" style="margin-top:12px">A low within 1% of either line with a close above it is a bounce candle. The stock then moves to Waiting.</p></section>`;
  const surges = c.markers.filter(m => m.kind === 'surge').map(m => day(m.time)).join(', ');
  setTimeout(() => {
    drawChart(c, 'D');
    document.querySelectorAll('[data-tf]').forEach(b => b.onclick = () => {
      document.querySelectorAll('[data-tf]').forEach(x => x.classList.toggle('on', x === b)); drawChart(c, b.dataset.tf);
    });
  });
  return `<div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px">
    <div style="display:flex;flex-wrap:wrap;align-items:baseline;gap:6px 14px"><a href="#/swing/${c.kind}" style="text-decoration:none;font-size:14px">← ${back}</a><h1>${esc(tk)}</h1><span class="muted" style="font-size:14px">${esc(c.name)} · ${fx(c.close)}</span></div>
    ${list.length > 1 ? `<div style="display:flex;gap:8px"><a class="btn" href="#/swing/chart/${esc(prv)}">← ${esc(prv)}</a><a class="btn" href="#/swing/chart/${esc(nxt)}">${esc(nxt)} →</a></div>` : ''}</div>
  <div class="chips">${list.map(t => `<a href="#/swing/chart/${esc(t)}" class="${t === tk ? 'on' : ''}">${esc(t)}</a>`).join('')}</div>
  <div class="split"><section class="card pad main" style="display:flex;flex-direction:column;gap:12px">
    <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center"><button class="pill on" data-tf="D">Daily</button><button class="pill" data-tf="W">Weekly</button>
    <a href="https://www.tradingview.com/chart/?symbol=${encodeURIComponent(tk)}" target="_blank" rel="noopener" style="margin-left:auto;font-size:13px">Open in TradingView ↗</a></div>
    <div class="chart-box" id="chart"></div>
    <div class="legend"><span><span style="color:#58A6FF">━</span> 9 EMA</span><span><span style="color:#D29922">━</span> 21 EMA</span><span><span style="color:#8B949E">━</span> 50 SMA (daily)</span>
    <span><span class="up">▲</span> Surge${surges ? ' ' + surges : ''}</span>${L ? `<span><span class="warn">▲</span> Bounce</span><span><span class="up">┅</span> Trigger ${fx(L.entry)}</span><span><span class="down">┅</span> Stop ${fx(L.stop)}</span>` : ''}</div>
    <p class="muted">Pinch or scroll to zoom, drag to move. Charts by <a href="https://www.tradingview.com/lightweight-charts/" target="_blank" rel="noopener">TradingView Lightweight Charts</a>.</p></section>
  <aside class="side"><section class="card pad"><h2 style="margin-bottom:12px">Rule check</h2><ul class="checks">
    ${c.checks.map(([a, b, k]) => `<li><span>${esc(a)}</span><span class="${k}">${k === 'ok' ? '✓' : k === 'no' ? '✕' : k === 'wait' ? '…' : ''} ${esc(b)}</span></li>`).join('')}</ul></section>${plan}</aside></div>`;
}

/* ---------- day trading pages ---------- */
const PILLARS = d => `<div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center"><span class="muted">5 pillars:</span>
  ${[`Price $${d.rules.min_price}–$${d.rules.max_price}`, `Up ${d.rules.min_change}%+`, `Relative volume ${d.rules.min_rvol}×+`, 'News today', `Float under ${d.rules.max_float / 1e6}M`].map(p => `<span class="pill" style="cursor:default">${p}</span>`).join('')}</div>`;
function dayTable(rows, mode) {
  if (!rows.length) return empty('Nothing matches yet', 'Gappers appear here once a stock is up 10%+ between $2 and $20.');
  return `<div class="tw"><table><thead><tr><th>Symbol</th><th class="r">Price</th><th class="r">Change</th><th class="r">${mode === 'gap' ? 'Gap' : '% of high'}</th><th class="r">Volume</th><th class="r">Rel. vol</th><th class="r">Float</th><th>News</th><th class="r">Pillars</th></tr></thead><tbody>
  ${rows.map(r => `<tr><th>${esc(r.ticker)}${r.name ? `<div class="muted hide-sm" style="font-weight:400;font-size:12px">${esc(r.name)}</div>` : ''}</th><td class="r">${fx(r.price)}</td><td class="r up">+${fx(r.change, 1)}%</td>
    <td class="r">${mode === 'gap' ? pct(r.gap) : fx(r.pct_of_high, 1) + '%'}</td><td class="r">${big(r.volume)}</td>
    <td class="r ${r.pillars.rvol ? 'up' : ''}">${r.rvol == null ? '–' : fx(r.rvol, 1) + '×'}</td><td class="r ${r.pillars.float ? 'up' : ''}">${big(r.float)}</td>
    <td>${r.news ? '<a href="#/day/news" class="up" style="text-decoration:none">✓ News</a>' : '<span class="muted">–</span>'}</td>
    <td class="r"><b class="${r.score === 5 ? 'up' : r.score >= 4 ? 'warn' : ''}">${r.score} / 5</b></td></tr>`).join('')}</tbody></table></div>`;
}
const DAY_NONE = `<h1>Day trading</h1>${section('No scan yet', '', 'var(--amber)', empty('The day scan hasn\'t run yet', 'It runs on GitHub before the US open on weekdays. You can also run it by hand from the Actions tab.'))}`;
function gappers(d) {
  if (!d) return DAY_NONE;
  return `<h1>Top gappers</h1>${PILLARS(d)}${section('Biggest % gainers', 'Sorted by change. Green = pillar met.', 'var(--green)', dayTable(d.gappers, 'gap'))}
  <p class="muted">Relative volume compares today's volume with the same time of day over the last 4 days. Data from Yahoo Finance can be delayed up to 15 minutes, so use your broker's live scanner to enter.</p>`;
}
function momentum(d) {
  if (!d) return DAY_NONE;
  return `<h1>High-of-day momentum</h1>${PILLARS(d)}${section('Gainers at or near the day\'s high', 'Within 3% of today\'s high, including pre-market', 'var(--amber)', dayTable(d.momentum, 'hod'))}`;
}
function dayNews(d) {
  if (!d) return DAY_NONE;
  const halts = d.halts.length ? `<div class="tw"><table><thead><tr><th>Time</th><th>Symbol</th><th>Reason</th><th>Resumes</th></tr></thead><tbody>
    ${d.halts.map(h => `<tr><td>${esc(h.time)}</td><th>${esc(h.ticker)}</th><td>${esc(h.reason)}</td><td>${esc(h.resume) || '–'}</td></tr>`).join('')}</tbody></table></div>`
    : empty('No halts today', 'Codes: LUDP = volatility pause, T1 = news pending, H10 = SEC halt.');
  return `<h1>News &amp; halts</h1><div class="split"><div class="main">${section('News on today\'s gappers', '', 'var(--green)', newsList(d.news, false))}</div>
  <div class="side">${section('Trading halts', 'From Nasdaq', 'var(--red)', halts)}</div></div>`;
}

/* ---------- day-trading DEMO (replay of past days from research data) ---------- */
const DEMO_BANNER = `<section class="banner demo"><span class="dot" style="background:var(--amber);width:12px;height:12px"></span><div><p><b>DEMO: replay of past days, not live. Day-trading rules are not proven yet.</b></p><p class="sub">Each table is what the rules would have shown at 10:30 ET (11:30pm SGT in winter) on that day, using only data up to then. Outcomes come from the rest of the morning.</p></div></section>`;
const hm = s => s ? +s.slice(0, 2) * 60 + +s.slice(3, 5) : null;
const sgt = (et, off) => { if (!et) return ''; let m = hm(et) + (8 - off) * 60; const nd = m >= 1440; m %= 1440; return `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}${nd ? ' +1d' : ''}`; };
const etsg = (et, off) => et ? `${et} ET <span class="muted">(${sgt(et, off)} SGT)</span>` : '–';
const STATUS = { Setup: ['var(--green)', 'var(--green-bg)'], Watching: ['var(--amber)', 'var(--amber-bg)'], Failed: ['var(--muted)', 'var(--line2)'] };
const statusChip = s => pill(s, ...(STATUS[s] || STATUS.Failed));
const NEWS_G = { A: ['A', 'var(--green)', 'var(--green-bg)'], B: ['B', 'var(--blue)', 'rgba(88,166,255,.15)'], C: ['C · weak', 'var(--muted)', 'var(--line2)'], RED: ['Red flag', 'var(--red)', 'var(--red-bg)'], none: ['None', 'var(--muted)', 'var(--line2)'], 'n/a': ['No data', 'var(--dim)', 'var(--line2)'] };
const newsPill = g => { const z = NEWS_G[g] || NEWS_G['n/a']; return pill(z[0], z[1], z[2]); };
const PILL_NAMES = [['price', 'Price $2–20'], ['gain', 'Up 10%+'], ['float', 'Float under 20M'], ['rvol', 'RVOL 5×+'], ['news', 'No red-flag news']];
const dots = p => `<span class="dots" title="${PILL_NAMES.map(([k, l]) => `${p[k] ? '✓' : '✕'} ${l}`).join('\n')}">${PILL_NAMES.map(([k]) => `<i class="${p[k] ? 'on' : ''}"></i>`).join('')}</span>`;
const DEMO_COLS = [
  ['rank', '#', 'r', x => x.rank], ['ticker', 'Ticker', '', x => x.ticker], ['status', 'Status', '', x => ({ Setup: 0, Watching: 1, Failed: 2 })[x.status]],
  ['price', 'Price', 'r', x => x.price], ['gain', '% gain', 'r', x => x.gain], ['gap', 'Gap', 'r', x => x.gap], ['volume', 'Volume', 'r', x => x.volume],
  ['rvol', 'RVOL', 'r', x => x.rvol], ['float', 'Float', 'r', x => x.float], ['news', 'News', '', x => ({ A: 0, B: 1, C: 2, none: 3, 'n/a': 4, RED: 5 })[x.news]],
  ['score', 'Pillars', '', x => x.score], ['entry_time', 'Entry', '', x => hm(x.entry_time) ?? 9999], ['R', 'Outcome', 'r', x => x.R ?? -99]];
let demoSort = { key: 'rank', dir: 1 };
const DEMO_RES = { 'hit target': 'target', stopped: 'stop', 'time stop': 'time', '11:00 close': '11:00' };
const demoR = R => { const r = +R.toFixed(1); return r === 0 ? '0R' : `${r > 0 ? '+' : '−'}${Math.abs(r).toFixed(1)}R`; };
function demoRows(dd, off) {
  const col = DEMO_COLS.find(c => c[0] === demoSort.key) || DEMO_COLS[0];
  const rows = dd.stocks.slice().sort((a, b) => { const va = col[3](a), vb = col[3](b); return (va > vb ? 1 : va < vb ? -1 : 0) * demoSort.dir || a.rank - b.rank; });
  return rows.map(x => `<tr><td class="r muted">${x.rank}</td><th><a class="tk" href="#/day/${dd.date}/${esc(x.ticker)}">${esc(x.ticker)} ↗</a></th><td>${statusChip(x.status)}</td>
    <td class="r">${fx(x.price)}</td><td class="r up">+${fx(x.gain, 1)}%</td><td class="r">${pct(x.gap)}</td><td class="r">${big(x.volume)}</td>
    <td class="r ${x.pillars.rvol ? 'up' : 'down'}">${x.rvol == null ? '–' : (x.rvol >= 100 ? Math.round(x.rvol).toLocaleString() : fx(x.rvol, 1)) + '×'}</td><td class="r ${x.pillars.float ? 'up' : 'down'}">${big(x.float)}</td>
    <td>${newsPill(x.news)}</td><td>${dots(x.pillars)} <span class="muted" style="font-size:12px">${x.score}/5</span></td>
    <td>${x.entry_time ? `${x.entry_time} ET<div class="muted" style="font-size:12px">${sgt(x.entry_time, off)} SGT</div>` : '<span class="muted">–</span>'}</td>
    <td class="r">${x.R == null ? '<span class="muted">–</span>' : `<b class="${x.R >= 0 ? 'up' : 'down'}">${demoR(x.R)}</b> <span class="muted">${esc(DEMO_RES[x.result] || x.result)}</span>`}</td></tr>`).join('');
}
function demoPage(ix, date) {
  if (!ix || !ix.days.length) return `<h1>Day trading demo</h1>${DEMO_BANNER}${empty('No demo data', 'Run python scripts/build_day_demo.py in the Codespace.')}`;
  const dd = ix.days.find(x => x.date === date) || ix.days[0], off = dd.et_utc_offset;
  const picker = `<div class="chips" role="tablist" aria-label="Demo day">${ix.days.map(x => `<a href="#/day/demo/${x.date}" class="${x.date === dd.date ? 'on' : ''}">${new Date(x.date + 'T12:00:00Z').toLocaleDateString('en-SG', { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' })} <span style="opacity:.75">· ${x.stocks.length}</span></a>`).join('')}</div>`;
  const head = DEMO_COLS.map(([k, l, cls]) => `<th class="${cls} sort${demoSort.key === k ? ' on' : ''}" data-k="${k}" aria-sort="${demoSort.key === k ? (demoSort.dir > 0 ? 'ascending' : 'descending') : 'none'}">${l}${demoSort.key === k ? (demoSort.dir > 0 ? ' ▲' : ' ▼') : ''}</th>`).join('');
  setTimeout(() => document.querySelectorAll('th.sort').forEach(th => th.onclick = () => {
    const k = th.dataset.k; demoSort = { key: k, dir: demoSort.key === k ? -demoSort.dir : (['gain', 'volume', 'rvol', 'score', 'R', 'price', 'gap'].includes(k) ? -1 : 1) };
    view.innerHTML = demoPage(ix, dd.date);
  }));
  const c = dd.counts, r = ix.rules;
  const body = dd.stocks.length ? `<div class="tw"><table class="demo"><thead><tr>${head}</tr></thead><tbody>${demoRows(dd, off)}</tbody></table></div>` : empty('No stock passed the pillars', '');
  return `<h1>Day trading demo</h1>${DEMO_BANNER}${picker}
  ${section(`${dd.stocks.length} stocks at ${dd.snapshot} ET (${sgt(dd.snapshot, off)} SGT)`, `${c.Setup} setup · ${c.Watching} watching · ${c.Failed} failed. Click a column to sort, a ticker for its chart.`, 'var(--amber)', body)}
  <p class="muted">Pillars: price $2–20, up 10%+ on the previous close, float under 20M, RVOL 5×+ (volume so far at least 25% of the 50-day average daily volume), no red-flag news since the previous day's 4pm ET.
  Setup = first pullback after a new high of day, up to ${r.max_gain_setup}%, top ${r.top} gainer, MACD above signal, entries ${esc(r.entries)}: buy 2c over the pullback candle, stop 1c under its low, ${r.R}R target, out after ${r.time_bars} bars if not above entry, flat by ${r.flat}.
  Watching = passes all 5 pillars at ${dd.snapshot}, no setup yet. Failed = passed earlier, not at ${dd.snapshot}. Only stocks the backtest downloaded bars for are scanned (each day's biggest movers), and floats are today's figures.</p>`;
}

let dchart, mchart;
const TF_MIN = { '1': 1, '5': 5, '30': 30, '60': 60 };
function demoChart(s, tf) {
  const box = document.getElementById('chart'), mbox = document.getElementById('macd');
  [dchart, mchart].forEach(c => c && c.remove()); dchart = mchart = null;
  mbox.style.display = tf === '1' ? '' : 'none';
  if (!window.LightweightCharts) { box.innerHTML = '<p class="muted">Chart library did not load.</p>'; return; }
  const off = s.et_utc_offset, intra = tf !== 'D', d = s.tf[tf];
  if (!d) { box.innerHTML = '<p class="muted">No data for this timeframe.</p>'; return; }
  const p2 = n => String(n).padStart(2, '0');
  const fmt = t => { if (typeof t !== 'number') return typeof t === 'string' ? t : `${t.year}-${p2(t.month)}-${p2(t.day)}`; const z = new Date(t * 1000), et = `${p2(z.getUTCHours())}:${p2(z.getUTCMinutes())}`; return `${et} ET (${sgt(et, off)} SGT)`; };
  const opts = { autoSize: true, layout: { background: { color: '#161B22' }, textColor: '#8B949E', fontFamily: 'Inter, sans-serif' },
    grid: { vertLines: { visible: false }, horzLines: { color: '#20262F' } }, rightPriceScale: { borderColor: '#262C36', minimumWidth: 70 },
    timeScale: { borderColor: '#262C36', timeVisible: intra, secondsVisible: false }, crosshair: { mode: 0 }, localization: { timeFormatter: fmt } };
  dchart = LightweightCharts.createChart(box, opts);
  const T = d.t, bars = T.map((t, i) => ({ time: t, open: d.o[i], high: d.h[i], low: d.l[i], close: d.c[i] }));
  const cs = dchart.addCandlestickSeries({ upColor: '#3FB950', downColor: '#F85149', borderVisible: false, wickUpColor: '#3FB950', wickDownColor: '#F85149', priceLineVisible: false, priceFormat: { type: 'price', precision: d.c[d.c.length - 1] < 5 ? 3 : 2, minMove: 0.001 } });
  cs.setData(bars);
  const vs = dchart.addHistogramSeries({ priceScaleId: '', priceFormat: { type: 'volume' }, lastValueVisible: false, priceLineVisible: false });
  vs.priceScale().applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
  vs.setData(T.map((t, i) => ({ time: t, value: d.v[i], color: d.c[i] >= d.o[i] ? 'rgba(63,185,80,.45)' : 'rgba(248,81,73,.45)' })));
  cs.priceScale().applyOptions(intra ? { scaleMargins: { top: 0.06, bottom: 0.24 } } : { mode: 1, scaleMargins: { top: 0.06, bottom: 0.04 } });
  const line = (k, color, style = 0) => d[k] && dchart.addLineSeries({ color, lineWidth: k === 'vw' ? 1 : 2, lineStyle: style, lastValueVisible: false, priceLineVisible: false, crosshairMarkerVisible: false })
    .setData(T.map((t, i) => ({ time: t, value: d[k][i] })).filter(x => x.value != null));
  line('e50', '#A371F7'); line('e21', '#D29922'); line('e9', '#58A6FF'); if (intra) line('vw', '#E6EDF3', 2);
  const P = s.plan, O = s.outcome;
  if (P) {
    cs.createPriceLine({ price: P.entry, color: '#3FB950', lineStyle: 2, lineWidth: 1, title: 'Entry', axisLabelVisible: intra });
    cs.createPriceLine({ price: P.stop, color: '#F85149', lineStyle: 2, lineWidth: 1, title: 'Stop', axisLabelVisible: intra });
    cs.createPriceLine({ price: P.target, color: '#58A6FF', lineStyle: 2, lineWidth: 1, title: '2R', axisLabelVisible: intra });
    const at = et => { if (!intra) return s.date; const m = hm(et), step = TF_MIN[tf]; const base = Date.UTC(+s.date.slice(0, 4), +s.date.slice(5, 7) - 1, +s.date.slice(8, 10)) / 1000; const t = base + Math.floor(m / step) * step * 60; let k = 0; while (k < T.length - 1 && T[k + 1] <= t) k++; return T[k]; };
    const mk = [{ time: at(P.entry_time), position: 'belowBar', color: '#3FB950', shape: 'arrowUp', text: `Entry ${fx(P.entry, 2)}` }];
    if (O) mk.push({ time: at(O.exit_time), position: O.R >= 0 ? 'aboveBar' : 'belowBar', color: O.R >= 0 ? '#58A6FF' : '#F85149', shape: O.R >= 0 ? 'arrowDown' : 'arrowUp', text: `${O.result} ${O.R >= 0 ? '+' : ''}${fx(O.R, 1)}R` });
    if (!intra) mk.length = 1, mk[0].text = 'Trade day';
    cs.setMarkers(mk.sort((a, b) => (a.time > b.time ? 1 : -1)));
  } else if (!intra) cs.setMarkers([{ time: s.date, position: 'aboveBar', color: '#D29922', shape: 'arrowDown', text: 'Demo day' }]);
  const ts = dchart.timeScale(), base = Date.UTC(+s.date.slice(0, 4), +s.date.slice(5, 7) - 1, +s.date.slice(8, 10)) / 1000;
  if (tf === '1') ts.setVisibleRange({ from: base + 7 * 3600, to: base + 11.5 * 3600 });
  else if (tf === '5') ts.setVisibleRange({ from: base + 4 * 3600, to: base + 16 * 3600 });
  else if (tf === 'D') ts.setVisibleLogicalRange({ from: T.length - 70, to: T.length + 2 });
  else ts.fitContent();
  if (tf === '1' && d.macd) {
    mchart = LightweightCharts.createChart(mbox, { ...opts, rightPriceScale: { borderColor: '#262C36', minimumWidth: 70 } });
    mchart.addHistogramSeries({ lastValueVisible: false, priceLineVisible: false, priceFormat: { type: 'price', precision: 3, minMove: 0.001 } })
      .setData(T.map((t, i) => ({ time: t, value: d.hist[i], color: d.hist[i] >= 0 ? 'rgba(63,185,80,.6)' : 'rgba(248,81,73,.6)' })));
    mchart.addLineSeries({ color: '#58A6FF', lineWidth: 1, lastValueVisible: false, priceLineVisible: false }).setData(T.map((t, i) => ({ time: t, value: d.macd[i] })));
    mchart.addLineSeries({ color: '#D29922', lineWidth: 1, lastValueVisible: false, priceLineVisible: false }).setData(T.map((t, i) => ({ time: t, value: d.sig[i] })));
    let busy = false;
    const sync = (a, b) => a.timeScale().subscribeVisibleLogicalRangeChange(r => { if (busy || !r) return; busy = true; b.timeScale().setVisibleLogicalRange(r); busy = false; });
    sync(dchart, mchart); sync(mchart, dchart);
    mchart.timeScale().setVisibleLogicalRange(ts.getVisibleLogicalRange());
  }
}

async function demoStock(ix, date, tk) {
  const s = await load(`day_demo/${date}_${tk}.json`, true);
  const dd = ix && ix.days.find(x => x.date === date);
  if (!s || !dd) return `<h1>${esc(tk)}</h1>${DEMO_BANNER}${empty('Not in the demo', 'Pick a stock from the demo table.')}`;
  const off = s.et_utc_offset, x = s.row, P = s.plan, O = s.outcome;
  const list = dd.stocks.slice().sort((a, b) => a.rank - b.rank).map(z => z.ticker), i = list.indexOf(tk);
  const prv = list[(i - 1 + list.length) % list.length], nxt = list[(i + 1) % list.length];
  const mk = (l, v, col) => `<div><span class="muted">${l}</span><b class="num" style="color:${col || 'var(--text)'}">${v}</b></div>`;
  const plan = P ? `<section class="card pad"><h2 style="margin-bottom:12px">Trade plan (BEST rules)</h2><div class="plan">
      ${mk('Entry', fx(P.entry, 4), 'var(--green)')}${mk('Stop', fx(P.stop, 4), 'var(--red)')}${mk('2R target', fx(P.target, 4), 'var(--blue)')}${mk('Risk per share', fx(P.risk_ps, 4))}
      ${mk('Shares', P.shares.toLocaleString())}${mk('Risk', '$' + fx(P.risk_usd, 2))}</div>
      <ul class="checks" style="margin-top:14px"><li><span>Signal candle</span><span>${etsg(P.signal_time, off)}</span></li><li><span>Entry filled</span><span>${etsg(P.entry_time, off)}</span></li>
      <li><span>Buy-stop</span><span>${fx(P.trigger, 4)} = high ${fx(P.pb_high, 4)} + 2c</span></li><li><span>Stop</span><span>low ${fx(P.pb_low, 4)} − 1c</span></li></ul>
      <p class="muted" style="margin-top:12px">Shares = 2% of a US$1,500 account ÷ risk per share, capped at the account size ($${Math.round(P.position_usd).toLocaleString()} here). No slippage or fees.</p></section>
      <section class="card pad"><h2 style="margin-bottom:12px">Outcome that day</h2>${O ? `<div class="plan">${mk('Result', esc(O.result), O.R >= 0 ? 'var(--green)' : 'var(--red)')}${mk('R', `${O.R >= 0 ? '+' : ''}${fx(O.R, 2)}R`, O.R >= 0 ? 'var(--green)' : 'var(--red)')}${mk('Exit', fx(O.exit, 4))}${mk('P&L', `${O.pnl_usd >= 0 ? '+' : '−'}$${fx(Math.abs(O.pnl_usd), 2)}`, O.pnl_usd >= 0 ? 'var(--green)' : 'var(--red)')}</div>
      <p class="muted" style="margin-top:10px">Exit at ${etsg(O.exit_time, off)}. Time stop = not above entry 3 bars after the fill.</p>` : '<p class="muted">–</p>'}</section>`
    : `<section class="card pad"><h2 style="margin-bottom:8px">No setup by ${dd.snapshot} ET</h2><p class="muted">${x.status === 'Watching' ? 'Passed all 5 pillars at ' + dd.snapshot + ' but no first-pullback entry had filled.' : 'Passed all 5 pillars earlier in the morning but not at ' + dd.snapshot + '.'}</p></section>`;
  const news = s.news.length ? `<ul class="checks">${s.news.map(n => `<li style="display:block"><div>${newsPill(n.grade)} <span class="muted" style="font-size:12px">${n.time.length === 5 ? etsg(n.time, off) : esc(n.time) + ' ET'}</span></div><div style="margin-top:4px">${esc(n.title)}</div></li>`).join('')}</ul>`
    : `<p class="muted">${s.news_downloaded ? 'No headlines since the previous day\'s 4pm ET.' : 'No news was downloaded for this ticker in the backtest data.'}</p>`;
  setTimeout(() => {
    demoChart(s, '1');
    document.querySelectorAll('[data-tf]').forEach(b => b.onclick = () => { document.querySelectorAll('[data-tf]').forEach(z => z.classList.toggle('on', z === b)); demoChart(s, b.dataset.tf); });
  });
  return `${DEMO_BANNER}<div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px">
    <div style="display:flex;flex-wrap:wrap;align-items:baseline;gap:6px 14px"><a href="#/day/demo/${date}" style="text-decoration:none;font-size:14px">← ${day(date)} table</a><h1>${esc(tk)}</h1>${statusChip(x.status)}<span class="muted" style="font-size:14px">${day(date)} · ${fx(x.price)} at ${dd.snapshot} ET</span></div>
    ${list.length > 1 ? `<div style="display:flex;gap:8px"><a class="btn" href="#/day/${date}/${esc(prv)}">← ${esc(prv)}</a><a class="btn" href="#/day/${date}/${esc(nxt)}">${esc(nxt)} →</a></div>` : ''}</div>
  <div class="split"><section class="card pad main" style="display:flex;flex-direction:column;gap:12px">
    <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center">${[['1', '1m'], ['5', '5m'], ['30', '30m'], ['60', '60m'], ['D', 'D']].map(([k, l]) => `<button class="pill ${k === '1' ? 'on' : ''}" data-tf="${k}">${l}</button>`).join('')}
    <span class="muted" style="margin-left:auto;font-size:12px">Times in ET (SGT in brackets)</span></div>
    <div class="chart-box" id="chart"></div><div class="macd-box" id="macd"></div>
    <div class="legend"><span><span style="color:#58A6FF">━</span> 9 EMA</span><span><span style="color:#D29922">━</span> 21 EMA</span><span><span style="color:#A371F7">━</span> 50 EMA</span><span><span style="color:#E6EDF3">┅</span> VWAP (intraday)</span>
    ${P ? `<span><span class="up">┅</span> Entry ${fx(P.entry, 2)}</span><span><span class="down">┅</span> Stop ${fx(P.stop, 2)}</span><span><span style="color:var(--blue)">┅</span> 2R ${fx(P.target, 2)}</span>` : ''}<span>MACD 12,26,9 under the 1m chart</span></div>
    <p class="muted">Pinch or scroll to zoom, drag to move. Charts by <a href="https://www.tradingview.com/lightweight-charts/" target="_blank" rel="noopener">TradingView Lightweight Charts</a>.</p></section>
  <aside class="side"><section class="card pad"><h2 style="margin-bottom:12px">At ${dd.snapshot} ET</h2><div class="plan">
      ${mk('Price', fx(x.price, 4))}${mk('Gain', `+${fx(x.gain, 1)}%`, 'var(--green)')}${mk('Gap at the open', x.gap == null ? '–' : `${x.gap >= 0 ? '+' : ''}${fx(x.gap, 1)}%`)}${mk('Float', big(x.float))}
      ${mk('RVOL', x.rvol == null ? '–' : fx(x.rvol, 1) + '×')}${mk('Volume', big(x.volume))}</div>
      <p class="muted" style="margin-top:10px">RVOL = volume so far ÷ 50-day average daily volume × 20 (25% of a day's volume by 10:30 ≈ 5×). Previous close ${fx(x.prev_close, 4)}.</p></section>
    <section class="card pad"><h2 style="margin-bottom:12px">5 pillars</h2><ul class="checks">${PILL_NAMES.map(([k, l]) => `<li><span>${l}</span><span class="${x.pillars[k] ? 'ok' : 'no'}">${x.pillars[k] ? '✓' : '✕'}</span></li>`).join('')}</ul></section>
    <section class="card pad"><h2 style="margin-bottom:12px">News ${newsPill(x.news)}</h2>${news}</section>${plan}</aside></div>`;
}

/* ---------- router ---------- */
const LOOKUP_BASE = location.hostname.endsWith('github.io')
  ? `https://raw.githubusercontent.com/${location.hostname.split('.')[0]}/${location.pathname.split('/')[1]}/lookup-data/`
  : 'lookup/';
async function checkPage(s, tk) {
  tk = (tk || '').toUpperCase().trim();
  const form = `<form id="ck" style="display:flex;gap:8px;flex-wrap:wrap;margin:8px 0 16px">
    <input name="t" value="${esc(tk)}" placeholder="Ticker, e.g. FENC" autocapitalize="characters" autocomplete="off" style="padding:10px;border-radius:8px;border:1px solid var(--btn);background:var(--bg);color:var(--text);width:180px;font:inherit;text-transform:uppercase">
    <button class="btn" type="submit" style="background:var(--accent);border-color:var(--accent);color:#fff">Check</button></form>`;
  setTimeout(() => { const f = document.getElementById('ck'); if (f && !tk) f.t.focus(); }, 0);
  const head = `<h1>Check a stock</h1><p class="muted">Type any ticker to see how many of your swing rules it passes, its chart, and the entry and stop if you bought at the next open. Data is from the last scan.</p>${form}`;
  if (!tk) return head;
  const ix = await load('lookup.json', true);
  if (!ix) return head + empty('Lookup data not built yet', 'It appears after the next swing scan.');
  if (!ix.stocks.includes(tk)) {
    const o = ix.outside[tk];
    if (!o) return head + empty(`${esc(tk)} isn't in the scan`, 'It is not a US-listed common stock (ETFs, funds, warrants and foreign listings are left out), or the ticker is mistyped.');
    const [px, mc] = Array.isArray(o) ? o : [null, o];
    const why = [];
    if (px != null && (px < 2 || px > 50)) why.push(`its price ($${fx(px)}) is outside your $2–50 rule`);
    if (mc != null && (mc < 0.1 || mc > 10)) why.push(`its market cap (about $${mc >= 1000 ? fx(mc / 1000, 2) + 'T' : fx(mc, 2) + 'B'}) is outside your $100M–10B rule`);
    if (!why.length) why.push('it trades too little (under about $300k a day on the symbol list) or had no price data on the last scan');
    return head + empty(`${esc(tk)} isn't in the scan`, `The screener skips it because ${why.join(' and ')}.`);
  }
  let c;
  try { const r = await fetch(`${LOOKUP_BASE}${encodeURIComponent(tk)}.json?d=${ix.as_of}`); if (!r.ok) throw new Error(r.status); c = await r.json(); }
  catch (e) { return head + empty(`Couldn't load ${esc(tk)}`, 'The chart data may still be publishing after the scan. Try again in a few minutes.'); }
  const L = c.levels, all = c.score === c.total;
  const mk = (l, v, col) => `<div><span class="muted">${l}</span><b class="num" style="color:${col || 'var(--text)'}">${v}</b></div>`;
  const z = sizeFor(L.entry, L.stop, L.grade, L.marubozu);
  const surges = c.markers.filter(m => m.kind === 'surge').map(m => day(m.time)).join(', ');
  setTimeout(() => {
    drawChart(c, 'D');
    document.querySelectorAll('[data-tf]').forEach(b => b.onclick = () => {
      document.querySelectorAll('[data-tf]').forEach(x => x.classList.toggle('on', x === b)); drawChart(c, b.dataset.tf);
    });
  });
  const plan = `<section class="card pad"><h2 style="margin-bottom:6px">If you bought at the next open</h2>
    <p class="muted" style="margin:0 0 12px">${all ? 'Every rule passes: this is a system trade.' : `<span style="color:var(--amber)">${c.total - c.score} rule${c.total - c.score > 1 ? 's' : ''} not met: this would be an off-system trade.</span>`}</p><div class="plan">
    ${mk('Entry (est.)', fx(L.entry))}${mk(`Stop (−${fx((1 - L.stop / L.entry) * 100, 1)}%)`, fx(L.stop), 'var(--red)')}
    ${mk('Pattern', L.setup === 'Flag' ? 'Tight flag' : L.setup === 'Bounce' ? 'Bounce' : 'None yet', 'var(--blue)')}${mk('Setup', L.grade ? (L.grade + ' · ' + L.risk_pct + '% risk') : 'No grade', L.grade === 'A' ? 'var(--green)' : L.grade === 'B' ? 'var(--amber)' : 'var(--muted)')}
    ${mk('Add same size at +1R', fx(L.add_at), 'var(--blue)')}${mk('Sell half at 3R', fx(L.target), 'var(--green)')}
    ${mk('Risk per share', fx(L.entry - L.stop))}${L.trigger ? mk('Trigger level', fx(L.trigger), 'var(--amber)') : mk('Trigger level', '–')}
    ${z ? mk('Shares', z.sh.toLocaleString()) + mk('Position', '$' + Math.round(z.value).toLocaleString() + ' (' + z.pct.toFixed(0) + '%)') : mk('Shares', '<a href="#/swing/market" style="font-size:14px">set account</a>')}</div>
    <p class="muted" style="margin-top:12px">Entry ≈ last close. Stop = under the ${L.setup === 'Flag' ? 'flag low' : 'recent swing low'}, kept 12–20% below entry; recalculate from your actual fill. Shares use your A/B risk (2% if there's no grade), max 30% of the account. Sell the rest on a close below the 21 EMA or after 20 days.</p></section>`;
  const outsideNote = c.outside ? `<div class="card pad" style="border-color:var(--amber);margin-bottom:12px"><b style="color:var(--amber)">Outside your scan rules: shown for reference only.</b> <span class="muted">The screener never puts this stock on Triggered, Waiting or Forming. The ✕ rows below show why.</span></div>` : '';
  return head + outsideNote + `<div style="display:flex;flex-wrap:wrap;align-items:baseline;gap:6px 14px;margin-bottom:10px"><h1>${esc(tk)}</h1><span class="muted" style="font-size:14px">${esc(c.name)} · ${fx(c.close)} · close of ${day(c.as_of)}</span>
    <span class="chip" style="${all ? 'color:var(--green)' : ''}"><b>${c.score} / ${c.total}</b> rules pass</span>
    ${c.state ? `<a class="btn" href="#/swing/chart/${esc(tk)}">On ${c.state.toLowerCase()} ›</a>` : ''}</div>
  <div class="split"><section class="card pad main" style="display:flex;flex-direction:column;gap:12px">
    <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center"><button class="pill on" data-tf="D">Daily</button><button class="pill" data-tf="W">Weekly</button>
    <a href="https://www.tradingview.com/chart/?symbol=${encodeURIComponent(tk)}" target="_blank" rel="noopener" style="margin-left:auto;font-size:13px">Open in TradingView ↗</a></div>
    <div class="chart-box" id="chart"></div>
    <div class="legend"><span><span style="color:#58A6FF">━</span> 9 EMA</span><span><span style="color:#D29922">━</span> 21 EMA</span><span><span style="color:#8B949E">━</span> 50 SMA (daily)</span>
    <span><span class="up">▲</span> Surge${surges ? ' ' + surges : ''}</span>${L.setup ? `<span><span class="warn">▲</span> ${L.setup}</span>` : ''}<span><span class="up">┅</span> Entry now ${fx(L.entry)}</span>${L.trigger ? `<span><span class="warn">┅</span> Trigger ${fx(L.trigger)}</span>` : ''}<span><span class="down">┅</span> Stop ${fx(L.stop)}</span></div>
    <p class="muted">Pinch or scroll to zoom, drag to move. Charts by <a href="https://www.tradingview.com/lightweight-charts/" target="_blank" rel="noopener">TradingView Lightweight Charts</a>.</p></section>
  <aside class="side"><section class="card pad"><h2 style="margin-bottom:12px">Rule check</h2><ul class="checks">
    ${c.checks.map(([a, b, k]) => `<li><span>${esc(a)}</span><span class="${k}">${k === 'ok' ? '✓' : k === 'no' ? '✕' : k === 'wait' ? '…' : ''} ${esc(b)}</span></li>`).join('')}</ul></section>${plan}</aside></div>`;
}

// One submit handler for the Check box, so it keeps working after a result page is drawn
document.addEventListener('submit', e => {
  if (e.target.id !== 'ck') return;
  e.preventDefault();
  const v = e.target.t.value.toUpperCase().trim();
  if (v) location.hash = '#/swing/check/' + encodeURIComponent(v);
});

async function route() {
  const [, mode = 'swing', tab = mode === 'day' ? 'demo' : 'market', arg] = (location.hash || '#/swing/market').split('/');
  try {
    if (mode === 'day' && (tab === 'demo' || /^\d{4}-\d{2}-\d{2}$/.test(tab))) {
      const ix = await load('day_demo/index.json', true);
      header('day', 'demo', null, { demo: true, days: ix ? ix.days : [] });
      view.innerHTML = tab === 'demo' ? demoPage(ix, arg) : await demoStock(ix, tab, decodeURIComponent(arg || ''));
    } else if (mode === 'day') {
      const d = await load('day.json', true);
      header('day', tab, null, d);
      view.innerHTML = tab === 'momentum' ? momentum(d) : tab === 'news' ? dayNews(d) : gappers(d);
    } else {
      const s = await load('swing.json');
      header('swing', tab === 'sector' ? 'sectors' : tab === 'chart' ? (s.WAITING.some(x => x.ticker === arg) ? 'waiting' : s.FORMING.some(x => x.ticker === arg) ? 'forming' : 'triggered') : tab, s);
      view.innerHTML = { market, triggered, waiting, forming, sectors }[tab]?.(s)
        ?? (tab === 'history' ? historyPage(await load('history.json', true)) : tab === 'sector' ? sectorPage(s, arg) : tab === 'news' ? newsPage(await load('news.json', true)) : tab === 'chart' ? await chartPage(s, decodeURIComponent(arg || '')) : tab === 'check' ? await checkPage(s, decodeURIComponent(arg || '')) : market(s));
    }
  } catch (e) {
    view.innerHTML = `<h1>Something went wrong</h1><p class="muted">${esc(e.message)}</p>`;
  }
  window.scrollTo(0, 0);
}
window.addEventListener('hashchange', route);
document.addEventListener('visibilitychange', () => { if (!document.hidden) { for (const k in cache) delete cache[k]; route(); } });
route();
