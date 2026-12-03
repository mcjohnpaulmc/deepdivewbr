/* Campaign Intelligence web app (v1.6.1).
   Security: no inline scripts, styles or event handlers (strict CSP); every interpolated value is HTML-escaped by the html`` tag;
   state-changing requests carry the CSRF token; the server enforces every permission and scope rule. */
'use strict';
(() => {
  // ------------------------------------------------------------------ escaping & templating
  class Safe { constructor(s) { this.s = s; } toString() { return this.s; } }
  const raw = (s) => new Safe(String(s));
  const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;', '`': '&#96;' };
  const esc = (v) => String(v ?? '').replace(/[&<>"'`]/g, (c) => ESC[c]);
  const val = (v) => (v instanceof Safe ? v.s : Array.isArray(v) ? v.map(val).join('') : v === null || v === undefined || v === false ? '' : esc(v));
  const html = (strings, ...vals) => raw(strings.reduce((o, s, i) => o + s + (i < vals.length ? val(vals[i]) : ''), ''));
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const fmt = (n, d = 0) => (n === null || n === undefined || n === '' || Number.isNaN(+n) ? 'N/A' : (+n).toLocaleString('en-US', { maximumFractionDigits: d, minimumFractionDigits: d }));
  const pct = (r) => (r && r.pct !== null && r.pct !== undefined ? `${fmt(r.pct, 1)}%` : 'N/A');
  const nd = (r) => (r && r.d ? `${fmt(r.n)} / ${fmt(r.d)}` : '');

  // ------------------------------------------------------------------ API
  const csrf = () => decodeURIComponent((document.cookie.match(/(?:^|; )ci_csrf=([^;]+)/) || [])[1] || '');
  async function api(path, { method = 'GET', body, form } = {}) {
    const headers = { Accept: 'application/json' };
    if (method !== 'GET') headers['X-CSRF-Token'] = csrf();
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    const res = await fetch('/api/v1' + path, { method, headers, credentials: 'same-origin', body: form || (body !== undefined ? JSON.stringify(body) : undefined) });
    if (res.status === 401) { showSignin(); throw new Error('Please sign in'); }
    const ct = res.headers.get('content-type') || '';
    if (!ct.includes('json')) { if (!res.ok) throw new Error(`Request failed (${res.status})`); return res; }
    const j = await res.json();
    if (!res.ok) { const e = (j.errors || [])[0] || {}; const err = new Error(e.message || `Request failed (${res.status})`); err.code = e.code; throw err; }
    return j;
  }
  const qs = (o) => { const p = new URLSearchParams(); Object.entries(o).forEach(([k, v]) => (Array.isArray(v) ? v.forEach((x) => p.append(k, x)) : v ? p.append(k, v) : 0)); const s = p.toString(); return s ? '?' + s : ''; };

  // ------------------------------------------------------------------ state
  const S = { me: null, view: 'workspace', p: {}, f: { q: '', practice: [], status: [], channel: '' }, practices: {}, campaigns: [], pinned: false, viewStart: Date.now(),
    tab: { admin: 'users', settings: 'practices' }, nc: { step: 0 }, filterOpen: false };
  const can = (p) => !!S.me && S.me.permissions.includes(p);
  const toast = (m) => { const t = $('#toast'); t.textContent = m; t.classList.add('show'); clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove('show'), 3200); };

  // ------------------------------------------------------------------ components
  const prIndex = (code) => Math.max(0, Object.keys(S.practices).indexOf(code)) % 8;
  const prChip = (code) => html`<span class="chip prchip pr${prIndex(code)}" title="Practice">${S.practices[code] || code}</span>`;
  const score = (v) => (v === null || v === undefined ? html`<span class="score s-n">N/A</span>` : html`<span class="score ${v >= 80 ? 's-g' : v >= 60 ? 's-a' : 's-r'}">${Math.round(v)}</span>`);
  const BANDC = { 'Continue / Scale': 'c-green', Optimize: 'c-amber', 'Pause / Reassess': 'c-red', 'Insufficient Data': 'c-grey' };
  const bandChip = (b) => html`<span class="chip ${BANDC[b] || 'c-grey'}">${b || 'Insufficient Data'}</span>`;
  const STC = { Active: 'c-blue', Planned: 'c-violet', Paused: 'c-amber', Completed: 'c-green', Cancelled: 'c-grey' };
  const statusChip = (s) => html`<span class="chip ${STC[s] || 'c-grey'}">${s}</span>`;
  const RESC = { Supported: 'c-green', 'Not supported': 'c-red', Inconclusive: 'c-amber', Testing: 'c-blue' };
  const colorOf = (v) => (v === null || v === undefined ? '#B9C1CF' : v >= 80 ? '#1C9A66' : v >= 60 ? '#C98207' : '#CC4437');
  const kpi = (l, v, d, cls = 'accent') => html`<div class="card kpi ${cls}"><div class="l">${l}</div><div class="v">${v}</div><div class="d">${d}</div></div>`;
  const card = (title, body, right = '') => html`<div class="card"><div class="hd"><h3>${title}</h3>${right}</div>${body}</div>`;
  const head = (t, p, actions = '') => html`<div class="pagehead"><div><h1>${t}</h1><p>${p}</p></div><div class="actions">${actions}</div></div>`;
  const empty = (m) => html`<div class="empty">${m}</div>`;
  const bars = (rows, max = 100, unit = '') => html`<div class="bars">${rows.map((r) => html`<div class="bar"><span class="lb" title="${r.l}">${r.l}</span><span class="tr"><span class="fl" data-w="${Math.max(0, Math.min(100, ((r.v ?? 0) / (max || 1)) * 100))}" data-c="${r.c || colorOf(r.v)}"></span></span><span class="vl">${r.t ?? (r.v === null || r.v === undefined ? 'N/A' : fmt(r.v, 1) + unit)}</span></div>`)}</div>`;
  const table = (heads, rows) => (rows.length ? html`<div class="tablewrap"><table><thead><tr>${heads.map((h) => html`<th>${h}</th>`)}</tr></thead><tbody>${rows.map((r) => html`<tr>${r.map((c) => html`<td>${c}</td>`)}</tr>`)}</tbody></table></div>` : empty('Nothing to show yet.'));
  function ring(v) {
    const r = 62, c = 2 * Math.PI * r, p = v === null || v === undefined ? 0 : v / 100;
    return html`<div class="ring"><svg width="150" height="150" viewBox="0 0 150 150" role="img" aria-label="Overall score"><circle cx="75" cy="75" r="${r}" fill="none" stroke="#EEF1F5" stroke-width="12"/><circle cx="75" cy="75" r="${r}" fill="none" stroke="${colorOf(v)}" stroke-width="12" stroke-linecap="round" stroke-dasharray="${c * p} ${c}" transform="rotate(-90 75 75)"/></svg><div class="c"><div><b>${v === null || v === undefined ? '—' : fmt(v, 1)}</b><span>Overall score</span></div></div></div>`;
  }
  const btn = (label, act, data = {}, cls = '') => html`<button type="button" class="btn ${cls}" data-act="${act}" ${raw(Object.entries(data).map(([k, v]) => `data-${esc(k)}="${esc(v)}"`).join(' '))}>${label}</button>`;
  const opt = (v, label, sel) => html`<option value="${v}" ${sel ? raw('selected') : ''}>${label}</option>`;
  function applyDynamicStyles(root) {
    $$('[data-w]', root).forEach((el) => { el.style.width = `${el.dataset.w}%`; if (el.dataset.c) el.style.background = el.dataset.c; });
  }
  function modal(content) {
    $('#modal').innerHTML = content ? val(html`<div class="modal-bg" data-act="close-modal"></div><div class="modal" role="dialog" aria-modal="true">${content}</div>`) : '';
    const first = $('#modal input, #modal select, #modal textarea'); if (first) first.focus();
  }
  const errBox = (e) => html`<div class="callout warn">${e.message || e}</div>`;

  // ------------------------------------------------------------------ navigation
  const NAV = [
    ['Workspace', [['workspace', '◧', 'My Workspace'], ['exec', '◩', 'Executive Dashboard'], ['campaigns', '☰', 'Campaign Management']]],
    ['Analysis · Phases 1–4', [['mysheet', '▦', 'My Data Sheets', 'own_sheet'], ['p1', '①', 'Audience Analysis'], ['p2', '②', 'Engagement Analysis'], ['p3', '③', 'Content Analysis'], ['p4', '④', 'Meeting Analysis'], ['hypotheses', '◇', 'Hypotheses']]],
    ['Decisions', [['scorecards', '◎', 'Campaign Scorecards'], ['wbr', '▤', 'WBR Reports'], ['aicost', '$', 'AI Usage & Cost', 'ai_cost_read'], ['settings', '✎', 'Business Settings', 'business_settings'], ['admin', '⚙', 'Administration', 'platform_admin']]],
    ['Future release', [['planned5', '⑤', 'Opportunity Qual.'], ['planned6', '⑥', 'Solutioning & POC'], ['planned7', '⑦', 'Proposal & Negotiation'], ['planned8', '⑧', 'Deal Closure']]],
  ];
  const TITLES = Object.fromEntries(NAV.flatMap(([, items]) => items.map(([v, , l]) => [v, l])));
  Object.assign(TITLES, { campaign: 'Campaign', newcampaign: 'New Campaign' });
  const WSNAME = { exec: 'Campaign Workspace', intel: 'Campaign Intelligence Workspace', lead: 'Leadership Decision Workspace', admin: 'Administration' };
  const allowed = (perm) => !perm || can(perm);
  function renderNav() {
    $('#nav').innerHTML = val(NAV.map(([sec, items]) => html`<div class="navsec">${sec}</div>${items.filter((i) => allowed(i[3]) && !(i[0] === 'aicost' && can('platform_admin'))).map(([v, ic, l]) => html`<a tabindex="0" role="link" data-act="go" data-view="${v}" class="${v.startsWith('planned') ? 'planned' : ''} ${S.view === v ? 'on' : ''}" title="${l}"><span class="ic">${ic}</span><span class="lbl">${l}</span>${v.startsWith('planned') ? html`<span class="tag">Planned</span>` : ''}</a>`)}`));
  }
  const FILTER_VIEWS = new Set(['workspace', 'exec', 'campaigns', 'hypotheses', 'wbr', 'p1', 'p2', 'p3', 'p4', 'scorecards']);
  function renderFilters() {
    const el = $('#filters');
    if (!FILTER_VIEWS.has(S.view)) { el.classList.add('hidden'); return; }
    el.classList.remove('hidden');
    const prs = Object.entries(S.practices);
    el.innerHTML = val(html`<div class="fbar"><form class="fsearch" data-form="search"><span>⌕</span><input id="fq" name="q" autocomplete="off" maxlength="100" placeholder="Search campaigns, ID, solution or practice…" value="${S.f.q}"></form>
      <div class="ftabs">${prs.length > 1 ? prs.map(([code, name]) => html`<button type="button" class="pill ${S.f.practice.includes(code) ? 'on' : ''}" data-act="f-practice" data-code="${code}">${name}</button>`) : ''}</div>
      <select class="inp picker-s" data-change="f-status" aria-label="Status">${opt('', 'All statuses', !S.f.status.length)}${['Planned', 'Active', 'Paused', 'Completed', 'Cancelled'].map((s) => opt(s, s, S.f.status.includes(s)))}</select>
      <select class="inp picker-s" data-change="f-channel" aria-label="Channel">${opt('', 'All channels', !S.f.channel)}${['Email', 'LinkedIn'].map((s) => opt(s, s, S.f.channel === s))}</select>
      ${S.f.q || S.f.practice.length || S.f.status.length || S.f.channel ? btn('Clear all', 'f-clear', {}, 'ghost sm') : ''}</div>`);
  }
  const fq = () => qs({ q: S.f.q, practice: S.f.practice, status: S.f.status, channel: S.f.channel });

  // ------------------------------------------------------------------ router
  function setHash() { const p = new URLSearchParams(Object.entries(S.p).filter(([, v]) => v)); history.replaceState(null, '', `#/${S.view}${p.toString() ? '?' + p : ''}`); }
  function readHash() { const m = location.hash.match(/^#\/([a-z0-9]+)(?:\?(.*))?$/); if (m) { S.view = m[1]; S.p = Object.fromEntries(new URLSearchParams(m[2] || '')); } }
  async function go(view, params = {}) {
    track();
    S.view = view; S.p = params; setHash(); await render();
    window.scrollTo(0, 0);
  }
  function track() {
    const ms = Date.now() - S.viewStart;
    if (S.me && ms > 1500) api('/telemetry/events', { method: 'POST', body: [{ event: `Viewed ${TITLES[S.view] || S.view}`, route: '/' + S.view, duration_ms: Math.min(ms, 1800000), campaign_id: S.p.campaign || '' }] }).catch(() => {});
    S.viewStart = Date.now();
  }
  async function render() {
    renderNav(); renderFilters();
    $('#crumbTitle').textContent = TITLES[S.view] || 'Campaign Intelligence';
    const view = $('#view');
    view.innerHTML = '<div class="loading">Loading…</div>';
    try {
      const fn = VIEWS[S.view] || VIEWS.workspace;
      const out = await fn();
      view.innerHTML = val(out);
      applyDynamicStyles(view);
    } catch (e) { view.innerHTML = val(html`<div class="card">${errBox(e)}</div>`); }
  }

  // ------------------------------------------------------------------ boot / auth
  function showSignin() {
    $('#shell').classList.add('hidden'); $('#signin').classList.remove('hidden');
    const p = new URLSearchParams(location.search);
    $('#signin-msg').innerHTML = val(p.get('access') === 'pending' ? html`<div class="callout warn">Access pending: an administrator needs to add your account. Your request has been recorded.</div>` : p.get('signin') === 'failed' ? html`<div class="callout warn">Sign-in failed. Use your Mobius Google Workspace account.</div>` : '');
    if (['localhost', '127.0.0.1'].includes(location.hostname)) $('#dev-link').innerHTML = val(html`<a href="/api/v1/auth/dev">Local development sign-in</a>`);
  }
  async function boot() {
    try { S.me = (await api('/me')).data; } catch (e) { showSignin(); return; }
    S.practices = Object.fromEntries((S.me.practices_detail || []).map((p) => [p.code, p.name]));
    $('#signin').classList.add('hidden'); $('#shell').classList.remove('hidden');
    $('#uname').textContent = S.me.name; $('#urole').textContent = S.me.role; $('#avatar').textContent = S.me.name.split(' ').map((x) => x[0]).join('').slice(0, 2).toUpperCase();
    $('#wsBadge').textContent = WSNAME[S.me.landing] || ''; $('#wsBadge').className = `wsbadge ws-${S.me.landing}`; $('#crumbWs').textContent = WSNAME[S.me.landing] || '';
    $('#fyw').textContent = fyWeekLabel(new Date());
    try { S.pinned = localStorage.getItem('ci-pinned') === '1'; } catch (_) { S.pinned = false; }
    $('.app').classList.toggle('pinned', S.pinned);
    readHash(); await render();
  }
  function fyWeekLabel(d) {
    const ist = new Date(d.getTime() + (330 + d.getTimezoneOffset()) * 60000);
    const y = ist.getMonth() >= 3 ? ist.getFullYear() : ist.getFullYear() - 1;
    const start = new Date(y, 3, 1); const monday = new Date(start); monday.setDate(start.getDate() - ((start.getDay() + 6) % 7));
    const day = new Date(ist.getFullYear(), ist.getMonth(), ist.getDate());
    const wk = Math.floor((day - monday) / 604800000) + 1;
    return `FY${String(y % 100).padStart(2, '0')}-${String((y + 1) % 100).padStart(2, '0')} · W${String(wk).padStart(2, '0')}`;
  }

  // ------------------------------------------------------------------ events (delegated; no inline handlers)
  const ACT = {};
  const FORM = {};
  const CHANGE = {};
  document.addEventListener('click', (ev) => {
    const el = ev.target.closest('[data-act]');
    if (!el) return;
    const fn = ACT[el.dataset.act];
    if (fn) { ev.preventDefault(); Promise.resolve(fn(el, ev)).catch((e) => toast(e.message || 'Something went wrong')); }
  });
  document.addEventListener('keydown', (ev) => {
    if ((ev.key === 'Enter' || ev.key === ' ') && ev.target.matches('a[data-act]')) { ev.preventDefault(); ev.target.click(); }
    if (ev.key === 'Escape') modal('');
    if (ev.key === '[' && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) ACT.pin();
  });
  document.addEventListener('submit', (ev) => {
    const f = ev.target.closest('form[data-form]');
    if (!f) return;
    ev.preventDefault();
    const fn = FORM[f.dataset.form];
    if (fn) {
      const b = f.querySelector('button[type=submit]'); if (b) b.disabled = true;
      Promise.resolve(fn(f, Object.fromEntries(new FormData(f)))).catch((e) => { toast(e.message || 'Something went wrong'); const box = f.querySelector('.err'); if (box) box.textContent = e.message; }).finally(() => { if (b) b.disabled = false; });
    }
  });
  document.addEventListener('change', (ev) => { const el = ev.target.closest('[data-change]'); if (el && CHANGE[el.dataset.change]) Promise.resolve(CHANGE[el.dataset.change](el, ev)).catch((e) => toast(e.message)); });
  let sideT = null;
  const side = () => $('#side');
  document.addEventListener('mouseover', (ev) => { if (ev.target.closest('#side')) { clearTimeout(sideT); sideT = setTimeout(() => side().classList.add('open'), 150); } });
  document.addEventListener('mouseout', (ev) => { if (ev.target.closest('#side') && !ev.relatedTarget?.closest?.('#side')) { clearTimeout(sideT); sideT = setTimeout(() => side().classList.remove('open'), 120); } });
  document.addEventListener('focusin', (ev) => { if (ev.target.closest('#side')) side().classList.add('open'); });
  window.addEventListener('hashchange', () => { readHash(); render(); });
  window.addEventListener('beforeunload', track);

  Object.assign(ACT, {
    go: (el) => { side().classList.remove('open'); return go(el.dataset.view, el.dataset.campaign ? { campaign: el.dataset.campaign } : {}); },
    pin: () => { S.pinned = !S.pinned; $('.app').classList.toggle('pinned', S.pinned); $('#pin').textContent = S.pinned ? 'Unpin' : 'Pin'; $('#pin').setAttribute('aria-pressed', String(S.pinned)); try { localStorage.setItem('ci-pinned', S.pinned ? '1' : '0'); } catch (_) { /* storage unavailable */ } },
    logout: async () => { track(); await api('/auth/logout', { method: 'POST' }); location.href = '/app/'; },
    'close-modal': () => modal(''),
    'f-practice': (el) => { const c = el.dataset.code; S.f.practice = S.f.practice.includes(c) ? S.f.practice.filter((x) => x !== c) : [...S.f.practice, c]; return render(); },
    'f-clear': () => { S.f = { q: '', practice: [], status: [], channel: '' }; return render(); },
  });
  FORM.search = (f, d) => { S.f.q = (d.q || '').trim(); return render(); };
  CHANGE['f-status'] = (el) => { S.f.status = el.value ? [el.value] : []; return render(); };
  CHANGE['f-channel'] = (el) => { S.f.channel = el.value; return render(); };
  CHANGE.pick = (el) => go(S.view, { ...S.p, campaign: el.value });

  const VIEWS = {};
  window.CI = { S, api, html, raw, esc, val, fmt, pct, nd, prChip, score, bandChip, statusChip, RESC, kpi, card, head, empty, bars, table, ring, btn, opt, modal, toast, errBox, go, render, can, ACT, FORM, CHANGE, VIEWS, fq, qs, colorOf, applyDynamicStyles };
  document.addEventListener('DOMContentLoaded', () => { window.CI_SCREENS(window.CI); boot(); });
})();
