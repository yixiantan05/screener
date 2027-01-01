/* Share size calculator: opens over any page. Any element with data-calc="day|entry|stop" or "swing|entry|stop|risk" opens it filled in. */
(() => {
  const KEY = 'yx_calc', ACC = 'yx_account';
  const read = k => { try { return JSON.parse(localStorage.getItem(k)) || {}; } catch (e) { return {}; } };
  const write = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} };
  const num = s => { const v = parseFloat(String(s).replace(/[$,%\s]/g, '')); return isFinite(v) ? v : 0; };
  const usd = (v, d = 2) => '$' + v.toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
  const p = v => usd(v, v < 2 ? 3 : 2);
  const CAP = { day: 1, swing: 0.3 };

  function size(mode, acct, risk, entry, stop) {
    if (!(acct > 0)) return { msg: 'Type your account size.' };
    if (!(risk > 0)) return { msg: 'Type your risk %.' };
    if (!(entry > 0 && stop > 0)) return { msg: 'Type your buy price and stop.' };
    if (stop >= entry) return { msg: 'The stop must be below the buy price.' };
    const per = entry - stop, byRisk = Math.floor(acct * risk / 100 / per + 1e-9), byCap = Math.floor(acct * CAP[mode] / entry + 1e-9);
    const sh = Math.min(byRisk, byCap);
    if (sh < 1) return { msg: 'That risk is too small to buy even 1 share.' };
    return { sh, per, cost: sh * entry, loss: sh * per, capped: byCap < byRisk, stopPct: per / entry * 100 };
  }
  window.yxSize = size;

  const fab = document.createElement('button');
  fab.type = 'button'; fab.className = 'calc-fab'; fab.textContent = 'Share size'; fab.setAttribute('aria-expanded', 'false'); fab.setAttribute('aria-controls', 'calc');
  const box = document.createElement('section');
  box.id = 'calc'; box.className = 'calc'; box.hidden = true; box.setAttribute('role', 'dialog'); box.setAttribute('aria-label', 'Share size calculator');
  box.innerHTML = `<div class="calc-top"><h2>Share size</h2><button type="button" class="calc-x" aria-label="Close">×</button></div>
    <div class="calc-mode" role="group" aria-label="Type of trade"><button type="button" data-m="day">Day trade</button><button type="button" data-m="swing">Swing trade</button></div>
    <div class="calc-in">
      <label>Buy price<input id="cE" inputmode="decimal" autocomplete="off" placeholder="5.02"></label>
      <label>Stop<input id="cS" inputmode="decimal" autocomplete="off" placeholder="4.89"></label>
      <label>Account (US$)<input id="cA" inputmode="decimal" autocomplete="off"></label>
      <label>Risk %<input id="cR" inputmode="decimal" autocomplete="off"></label>
    </div><div class="calc-pre" id="cP"></div><div id="cO" aria-live="polite"></div>`;
  document.body.append(fab, box);
  const $ = i => document.getElementById(i);
  let mode = read(KEY).mode === 'swing' ? 'swing' : 'day';
  const px = { day: ['', ''], swing: ['', ''] };   // prices are kept separately for each type of trade

  const presets = () => { const a = read(ACC), A = a.pctA || 4, B = a.pctB || 2; return [['A', A], ['A + marubozu', A + 1], ['B', B], ['B + marubozu', B + 1]]; };
  function load() {
    const c = read(KEY), a = read(ACC);
    $('cA').value = mode === 'day' ? (c.dayAcct || 1480) : (a.size || '');
    $('cR').value = mode === 'day' ? (c.dayRisk || 2) : (c.swingRisk || a.pctA || 4);
    [$('cE').value, $('cS').value] = px[mode];
    box.querySelectorAll('[data-m]').forEach(b => { b.classList.toggle('on', b.dataset.m === mode); b.setAttribute('aria-pressed', b.dataset.m === mode); });
    draw();
  }
  function save() {
    const c = read(KEY), A = num($('cA').value), R = num($('cR').value);
    c.mode = mode; px[mode] = [$('cE').value, $('cS').value];
    if (mode === 'day') { if (A) c.dayAcct = A; if (R) c.dayRisk = R; }
    else { if (R) c.swingRisk = R; if (A) write(ACC, { ...read(ACC), size: A }); }
    write(KEY, c);
  }
  function draw() {
    const E = num($('cE').value), S = num($('cS').value), R = num($('cR').value), z = size(mode, num($('cA').value), R, E, S);
    $('cP').innerHTML = mode === 'swing' ? presets().map(([n, v]) => `<button type="button" data-r="${v}" class="${v === R ? 'on' : ''}">${n} · ${v}%</button>`).join('') : '';
    if (z.msg) { $('cO').innerHTML = `<p class="muted calc-msg">${z.msg}</p>`; return; }
    const row = (l, v) => `<div><span>${l}</span><b>${v}</b></div>`, notes = [];
    if (z.capped) notes.push(mode === 'day' ? 'Limited by your account size, so you risk less than planned.' : 'Limited to 30% of your account, so you risk less than planned.');
    if (mode === 'swing' && (z.stopPct < 11.95 || z.stopPct > 20.05)) notes.push(`Your swing rule needs the stop 12–20% below the buy price. This one is ${z.stopPct.toFixed(1)}%.`);
    $('cO').innerHTML = `<div class="calc-big"><span>Buy</span><b>${z.sh.toLocaleString('en-US')}</b><span>shares</span></div><div class="calc-out">`
      + row('Cost', usd(z.cost)) + row('Loss if stopped', usd(z.loss))
      + (mode === 'day' ? row('Sell all at 2R', p(E + 2 * z.per)) + row('Profit at 2R', usd(2 * z.loss))
        : row('Add same shares at +1R', p(E + z.per)) + row('Sell half at 3R', p(E + 3 * z.per)))
      + `</div>${notes.map(n => `<p class="calc-warn">${n}</p>`).join('')}`;
  }
  function open(on, focus = true) {
    box.hidden = !on; fab.hidden = on; fab.setAttribute('aria-expanded', on);
    if (on) { load(); if (focus) { $('cE').focus(); $('cE').select(); } } else fab.focus();
  }
  fab.onclick = () => open(true);
  box.querySelector('.calc-x').onclick = () => open(false);
  box.addEventListener('keydown', e => { if (e.key === 'Escape') open(false); });
  box.addEventListener('input', () => { save(); draw(); });
  box.addEventListener('focusin', e => { if (e.target.tagName === 'INPUT') e.target.select(); });
  box.addEventListener('click', e => {
    const m = e.target.closest('[data-m]'), r = e.target.closest('[data-r]');
    if (m) { save(); mode = m.dataset.m; load(); save(); }
    if (r) { $('cR').value = r.dataset.r; save(); draw(); }
  });
  document.addEventListener('click', e => {
    const b = e.target.closest('[data-calc]'); if (!b) return;
    e.preventDefault();
    const [m, en, st, risk] = b.dataset.calc.split('|');
    if (!box.hidden) save();
    mode = m === 'swing' ? 'swing' : 'day'; px[mode] = [en, st];
    const c = read(KEY); c.mode = mode; if (mode === 'swing' && +risk) c.swingRisk = +risk; write(KEY, c);
    open(true, false);
  });
})();
