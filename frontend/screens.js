/* Screens for the Campaign Intelligence app. Loaded before DOMContentLoaded; registered into CI.VIEWS / ACT / FORM / CHANGE. */
'use strict';
window.CI_SCREENS = (CI) => {
  const { S, api, html, raw, val, fmt, pct, nd, prChip, score, bandChip, statusChip, RESC, kpi, card, head, empty, bars, table, ring, btn, opt, modal, toast,
    errBox, go, render, can, ACT, FORM, CHANGE, VIEWS, fq, qs } = CI;
  const PH = { p1: 'Audience', p2: 'Engagement', p3: 'Content', p4: 'Meetings' };
  const link = (label, view, campaign) => html`<a class="link" tabindex="0" data-act="go" data-view="${view}" data-campaign="${campaign || ''}">${label}</a>`;
  const ext = (url, label) => (url && /^https:\/\//.test(url) ? html`<a class="link" href="${url}" target="_blank" rel="noopener noreferrer">${label}</a>` : '');
  const campaigns = async () => (await api('/campaigns' + fq())).data;
  const reasonField = html`<label class="fl-lb">Reason (required)<textarea class="inp" name="reason" required minlength="5" maxlength="500"></textarea></label>`;

  // ================================================================ workspace & executive
  async function execData() { return (await api('/reports/executive' + fq())).data; }
  const W = {
    'ex-kpi': (d) => html`<div class="grid g4">${kpi('Active campaigns', d.kpis.active, `${d.kpis.in_view} in view`)}${kpi('Contacts reached', fmt(d.kpis.reached), 'email + LinkedIn')}${kpi('Positive responses', fmt(d.kpis.positive), 'across campaigns in view', 'green')}${kpi('Pipeline', '$' + fmt(d.kpis.pipeline_usd), 'from replies with a deal value', 'amber')}</div>`,
    'ex-active': (d) => card('My Active Campaigns', campTable(d.campaigns.filter((c) => ['Active', 'Planned', 'Paused'].includes(c.status)), true)),
    'ex-sync': (d, x) => card('Data Sheet Sync Issues', x.sheets && x.sheets.length ? html`<div class="list">${x.sheets.map((s) => { const c = (s.last_run || {}).counts || {}; return html`<div class="li"><div class="ico">▦</div><div><div class="t">${S.practices[s.practice] || s.practice} – data sheet</div><div class="m">Last sync ${s.last_synced_at ? s.last_synced_at.slice(0, 16).replace('T', ' ') : 'never'} · ${fmt(c.rejected || 0)} rejected · ${fmt(c.warnings || 0)} warnings</div></div><div class="r">${c.rejected ? html`<span class="chip c-red">Fix in sheet</span>` : html`<span class="chip c-green">OK</span>`}</div></div>`; })}</div>${btn('Open my data sheets', 'go', { view: 'mysheet' }, 'sm mt')}` : empty('No data sheets.')),
    'ex-week': (d, x) => card(`This FY week's sheet updates`, x.sheets && x.sheets.length ? table(['Practice', 'Campaign', 'P1', 'P2', 'P3'], x.sheets.flatMap((s) => s.campaigns.map((c) => [prChip(s.practice), c.name, tick(c.p1), tick(c.p2), tick(c.p3)]))) : empty('No data sheets.')),
    'ex-meetings': (d) => card('Meetings by campaign', bars(d.campaigns.filter((c) => c.meetings).map((c) => ({ l: c.name, v: c.meetings, c: '#0E9F9A', t: fmt(c.meetings) })), Math.max(1, ...d.campaigns.map((c) => c.meetings)))),
    'in-kpi': (d) => { const avg = (k) => { const v = d.campaigns.map((c) => c.scores[k]).filter((x) => x !== null); return v.length ? Math.round(v.reduce((a, b) => a + b, 0) / v.length) : null; }; return html`<div class="grid g4">${['p1', 'p2', 'p3', 'p4'].map((k) => kpi(`Avg ${PH[k]} score`, avg(k) ?? 'N/A', k.toUpperCase(), 'accent'))}</div>`; },
    'in-overview': (d) => card('Campaign Performance Overview', table(['Campaign', 'P1', 'P2', 'P3', 'P4', 'Overall', 'AI band'], d.campaigns.map((c) => [html`${link(c.name, 'scorecards', c.campaign_id)} ${prChip(c.practice)}`, score(c.scores.p1), score(c.scores.p2), score(c.scores.p3), score(c.scores.p4), score(c.overall), bandChip(c.band)]))),
    'in-recs': (d, x) => card('Top AI Recommendations', x.recs && x.recs.length ? html`<div class="list">${x.recs.slice(0, 8).map((r) => html`<div class="li"><div><div class="t">${r.title}</div><div class="m">${r.campaign_name} · ${r.phase.toUpperCase()}</div></div><div class="r"><span class="chip ${r.impact === 'High' ? 'c-red' : 'c-amber'}">${r.impact}</span> ${link('Open', r.phase, r.campaign_id)}</div></div>`)}</div>` : empty('No open recommendations.')),
    'in-hyps': (d, x) => card('Hypotheses in testing', x.hyps && x.hyps.length ? html`<div class="list">${x.hyps.filter((h) => h.result === 'Testing').slice(0, 8).map((h) => html`<div class="li"><div><div class="t">${h.statement}</div><div class="m">${h.hypothesis_id} · ${h.campaign_id} · ${h.source}</div></div></div>`)}</div>` : empty('No hypotheses yet.')),
    'ld-kpi': (d) => html`<div class="grid g5">${kpi('Active campaigns', d.kpis.active, `${d.kpis.in_view} in view`)}${kpi('Recommended to scale', d.kpis.scale, 'score ≥ scale threshold', 'green')}${kpi('Need optimisation', d.kpis.optimize, 'optimise band', 'amber')}${kpi('Leadership review', d.kpis.review, 'pause or insufficient data', 'red')}${kpi('Average score', d.kpis.avg_score ?? 'N/A', 'campaigns with enough data', 'grey')}</div>`,
    'ld-practice': (d) => card('Performance by Practice', practiceTable(d.by_practice)),
    'ld-score': (d) => card('Campaign Score Comparison', bars(d.campaigns.map((c) => ({ l: c.name, v: c.overall })))),
    'ld-review': (d) => card('Campaigns Requiring Leadership Review', table(['Campaign', 'Score', 'AI band', 'Coverage', ''], d.campaigns.filter((c) => c.band !== 'Continue / Scale' && c.status === 'Active').map((c) => [html`${c.name} ${prChip(c.practice)}<div class="id">${c.campaign_id}</div>`, score(c.overall), bandChip(c.band), `${fmt(c.coverage)}%`, can('decide') ? btn('Record decision', 'go', { view: 'scorecards', campaign: c.campaign_id }, 'sm') : 'View only']))),
    'ld-cost': (d, x) => (x.cost ? card('AI Spend vs Budget', html`<div class="v">$${fmt(x.cost.mtd_usd, 2)} <span class="muted">of $${fmt(x.cost.budget_usd)} · ${fmt(x.cost.pct, 1)}%</span></div>${bars([{ l: 'Month to date', v: x.cost.pct }])}`) : ''),
  };
  const tick = (b) => (b ? html`<span class="chip c-green">✓ Updated</span>` : html`<span class="chip c-red">Missing</span>`);
  const practiceTable = (rows) => table(['Practice', 'Campaigns', 'Reached', 'Positive rate', 'Meetings', 'Pipeline', 'Avg score', 'AI band mix'], rows.map((p) => [prChip(p.practice), p.campaigns, fmt(p.reached), p.positive_pct === null ? 'N/A' : `${fmt(p.positive_pct, 1)}% (${fmt(p.positive)} / ${fmt(p.reached)})`, p.meetings, '$' + fmt(p.pipeline_usd), score(p.avg_score), raw(Object.entries(p.bands).map(([b, n]) => val(html`${bandChip(b)}×${n} `)).join(''))]));
  function campTable(list, compact = false) {
    const heads = compact ? ['Campaign', 'Status', 'Phases', 'Overall'] : ['Campaign ID', 'Campaign', 'Practice', 'Owner', 'Status', 'P1', 'P2', 'P3', 'P4', 'Overall', 'AI band'];
    return table(heads, list.map((c) => (compact ? [html`${link(c.name, 'campaign', c.campaign_id)} ${prChip(c.practice)}`, statusChip(c.status), raw(['p1', 'p2', 'p3', 'p4'].map((k) => val(score(c.scores[k]))).join(' ')), score(c.overall)]
      : [html`<span class="id">${c.campaign_id}</span>`, link(c.name, 'campaign', c.campaign_id), prChip(c.practice), c.owner_name, statusChip(c.status), score(c.scores.p1), score(c.scores.p2), score(c.scores.p3), score(c.scores.p4), score(c.overall), bandChip(c.band)])));
  }
  async function widgetPage(ids) {
    const d = await execData();
    const x = {};
    const jobs = [];
    if (ids.some((i) => ['ex-sync', 'ex-week'].includes(i)) && can('own_sheet')) jobs.push(api('/data-sources/me').then((r) => { x.sheets = r.data; }));
    if (ids.includes('in-hyps')) jobs.push(api('/hypotheses' + fq()).then((r) => { x.hyps = r.data; }));
    if (ids.includes('in-recs')) jobs.push(api('/recommendations/top' + fq()).then((r) => { x.recs = r.data; }));
    if (ids.includes('ld-cost') && can('ai_cost_read')) jobs.push(api('/ai-usage').then((r) => { x.cost = r.data; }));
    await Promise.allSettled(jobs);
    return html`<div class="grid g2 wgrid">${ids.filter((i) => W[i]).map((i) => html`<div class="${['ex-kpi', 'ex-active', 'in-kpi', 'in-overview', 'ld-kpi', 'ld-practice', 'ld-review'].includes(i) ? 'span2' : ''}">${W[i](d, x)}</div>`)}</div>`;
  }
  VIEWS.workspace = async () => {
    if (S.me.landing === 'admin') return VIEWS.admin();
    const titles = { exec: ['Campaign workspace', `All campaigns in your practice${Object.keys(S.practices).length > 1 ? 's' : ''}. Update your data sheets by Friday 11:00 IST; the app syncs them automatically.`], intel: ['Campaign intelligence', 'Cross-campaign analysis for Phases 1–4. AI results apply automatically; any result can be overridden with a reason.'], lead: ['Leadership decision workspace', 'Campaign performance, AI-recommended decisions and campaigns awaiting your review.'] };
    const [t, p] = titles[S.me.landing] || titles.exec;
    const acts = html`${can('own_sheet') ? btn('▦ My data sheets', 'go', { view: 'mysheet' }) : ''}${can('create_campaign') ? btn('+ New campaign from brief', 'go', { view: 'newcampaign' }, 'pri') : ''}`;
    return html`${head(t, p, acts)}${S.me.widgets.length ? await widgetPage(S.me.widgets) : empty('No widgets are enabled for your role. P2M can enable them in Business settings → Widget presets.')}`;
  };
  VIEWS.exec = async () => html`${head('Executive dashboard', 'Campaign performance, AI recommendations and decisions across practices, solutions and channels.', html`<a class="btn" href="/api/v1/reports/executive/export${fq()}">⬇ Export XLSX</a>`)}${await widgetPage(['ld-kpi', 'ld-practice', 'ld-score', 'ld-review'])}`;

  // ================================================================ campaigns
  VIEWS.campaigns = async () => {
    const list = await campaigns();
    return html`${head('Campaign management', 'Every campaign belongs to one practice; its system-generated ID (e.g. CMP-RET-2026-0001) links every phase, sheet row and decision.', can('create_campaign') ? btn('+ New campaign from brief', 'go', { view: 'newcampaign' }, 'pri') : '')}<div class="card">${campTable(list)}<div class="statusline mt">Showing ${list.length} campaigns.</div></div>`;
  };
  const TRANS = { Planned: ['Active', 'Cancelled'], Active: ['Paused', 'Completed', 'Cancelled'], Paused: ['Active', 'Completed', 'Cancelled'] };
  const FIELDS = [['name', 'Campaign name'], ['solution', 'Solution'], ['solution_pitch', 'Solution pitch'], ['objective', 'Objective'], ['industries', 'Target industries'], ['geography', 'Target geography'], ['company_size', 'Company size'], ['revenue_band', 'Revenue band'], ['target_titles', 'Target titles'], ['seniority', 'Seniority'], ['channels', 'Channels'], ['start_date', 'Start date']];
  VIEWS.campaign = async () => {
    const id = S.p.campaign;
    if (!id) return go('campaigns');
    const c = (await api(`/campaigns/${encodeURIComponent(id)}`)).data;
    const s = c.summary;
    const editable = can('edit_campaign');
    const acts = html`${(TRANS[c.status] || []).filter(() => editable).map((t) => btn(t, 'status', { id, to: t }, 'sm'))}${can('move_practice') ? btn('Move practice', 'move', { id }, 'sm') : ''}${can('platform_admin') && c.status === 'Completed' ? btn('Unlock', 'unlock', { id }, 'sm') : ''}${editable ? btn('↻ Recompute', 'recompute', { id }, 'sm') : ''}`;
    return html`${head(c.name, html`<span class="id">${c.campaign_id}</span> · ${prChip(c.practice)} ${statusChip(c.status)} · owner ${c.owner_name}${c.moved_from ? ` · moved from ${c.moved_from}` : ''}`, acts)}
      ${c.ai_blocked ? html`<div class="callout warn mb">AI analysis for this campaign is paused because it would exceed the monthly AI budget. An Administrator can approve it under Administration → AI budget.</div>` : ''}
      <div class="grid g64 mb"><div class="card"><div class="hd"><h3>Phase scores</h3>${link('Open scorecard', 'scorecards', id)}</div><div class="grid g4">${['p1', 'p2', 'p3', 'p4'].map((k) => html`<div class="phasecard"><div class="ph">${k.toUpperCase()}</div><div class="nm">${PH[k]}</div><div class="big">${s.scores[k] === null ? 'N/A' : fmt(s.scores[k], 1)}</div><div class="muted small">${s.statuses[k] || ''}</div>${link('Details →', k, id)}</div>`)}</div></div>
      <div class="card">${ring(s.overall)}<div class="mt">${bandChip(s.band)}</div><div class="muted small mt">Coverage ${fmt(s.coverage)}% · confidence ${s.confidence || '—'}</div></div></div>
      <div class="card"><div class="hd"><h3>Campaign profile</h3><span class="muted small">AI-filled values can be edited; edits are recorded</span></div>
      <form data-form="campaign-edit" data-id="${id}"><div class="grid g2">${FIELDS.map(([k, l]) => html`<label class="fl-lb">${l} ${c.field_source && c.field_source[k] === 'ai' ? html`<span class="chip c-violet">AI</span>` : ''}<input class="inp" name="${k}" value="${c[k] || ''}" maxlength="1000" ${editable ? '' : raw('disabled')}></label>`)}</div>
      ${editable ? html`<div class="right mt"><button class="btn pri" type="submit">Save profile</button></div><div class="err"></div>` : ''}</form></div>`;
  };
  FORM['campaign-edit'] = async (f, d) => { await api(`/campaigns/${encodeURIComponent(f.dataset.id)}`, { method: 'PUT', body: d }); toast('Profile saved'); render(); };
  ACT.status = (el) => modal(html`<h3>Change status to ${el.dataset.to}</h3><form data-form="status" data-id="${el.dataset.id}" data-to="${el.dataset.to}"><label class="fl-lb">Reason (optional)<textarea class="inp" name="reason" maxlength="300"></textarea></label><div class="right mt">${btn('Cancel', 'close-modal')} <button class="btn pri" type="submit">Confirm</button></div><div class="err"></div></form>`);
  FORM.status = async (f, d) => { await api(`/campaigns/${encodeURIComponent(f.dataset.id)}/status`, { method: 'PATCH', body: { status: f.dataset.to, reason: d.reason || '' } }); modal(''); toast('Status changed'); render(); };
  ACT.move = async (el) => { const p = (await api('/practices')).data.filter((x) => x.active); modal(html`<h3>Move campaign to another practice</h3><p class="muted small">The Campaign ID does not change.</p><form data-form="move" data-id="${el.dataset.id}"><label class="fl-lb">Practice<select class="inp" name="practice">${p.map((x) => opt(x.code, `${x.name} (${x.code})`))}</select></label>${reasonField}<div class="right mt">${btn('Cancel', 'close-modal')} <button class="btn pri" type="submit">Move</button></div><div class="err"></div></form>`); };
  FORM.move = async (f, d) => { await api(`/campaigns/${encodeURIComponent(f.dataset.id)}/practice`, { method: 'POST', body: d }); modal(''); toast('Campaign moved'); render(); };
  ACT.unlock = (el) => modal(html`<h3>Unlock completed campaign</h3><form data-form="unlock" data-id="${el.dataset.id}"><label class="fl-lb">Days<input class="inp num" type="number" name="days" min="1" max="30" value="7"></label>${reasonField}<div class="right mt"><button class="btn pri" type="submit">Unlock</button></div><div class="err"></div></form>`);
  FORM.unlock = async (f, d) => { await api(`/campaigns/${encodeURIComponent(f.dataset.id)}/unlock`, { method: 'POST', body: { days: +d.days, reason: d.reason } }); modal(''); toast('Unlocked'); render(); };
  ACT.recompute = async (el) => { await api(`/campaigns/${encodeURIComponent(el.dataset.id)}/recompute`, { method: 'POST' }); toast('Recompute queued; scores refresh in a minute or two'); };

  // ================================================================ new campaign from brief
  VIEWS.newcampaign = async () => {
    const st = S.nc;
    const steps = ['Link the brief (Google Doc)', 'AI builds the profile', 'Create campaign'];
    const stepper = html`<div class="stepper">${steps.map((s, i) => html`<div class="step ${i < st.step ? 'done' : i === st.step ? 'cur' : ''}"><span class="n">${i < st.step ? '✓' : i + 1}</span>${s}</div>`)}</div>`;
    let body = '';
    if (st.step === 0) body = html`<form data-form="brief"><label class="fl-lb">Google Doc link of the campaign brief<input class="inp" name="doc_url" required maxlength="500" placeholder="https://docs.google.com/document/d/…"></label><p class="muted small">Use the brief template with a <b>Hypotheses</b> section (one per line). The Doc must be in the Campaign Briefs folder or shared with the Campaign Intelligence service account.</p><div class="right"><button class="btn pri" type="submit">Read brief</button></div><div class="err"></div></form>`;
    if (st.step === 1) {
      const x = st.brief.extracted, users = st.users || [];
      const v = (k) => (x[k === 'name' ? 'campaign_name' : k] || {}).value || '';
      const conf = (k) => { const f = x[k === 'name' ? 'campaign_name' : k] || {}; return f.value ? html`<span class="chip c-violet">AI · ${fmt(f.confidence, 2)}</span>` : html`<span class="chip c-amber">Not stated</span>`; };
      const hyps = [...x.brief_hypotheses.map((h) => ({ ...h, source: 'Brief' })), ...x.ai_hypotheses.map((h) => ({ ...h, source: 'AI' }))];
      body = html`<div class="callout violet mb">AI filled the profile from <b>${st.brief.doc_name}</b>. Fields not in the brief are marked <b>Not stated</b> — never guessed.</div>
        <form data-form="create-campaign"><div class="grid g2"><label class="fl-lb">Practice <span class="chip c-grey">You confirm</span><select class="inp" name="practice" required>${st.brief.allowed_practices.map((p) => opt(p, S.practices[p] || p, p === x.practice_code.value))}</select></label>
        <label class="fl-lb">Campaign ID <span class="chip c-grey">Generated by the system</span><input class="inp" disabled value="CMP-{practice}-{year}-#### on create"></label>
        ${FIELDS.map(([k, l]) => html`<label class="fl-lb">${l} ${conf(k)}<input class="inp" name="${k}" value="${v(k)}" maxlength="1000" ${k === 'name' ? raw('required minlength="3"') : ''}></label>`)}
        <label class="fl-lb">Campaign owner<select class="inp" name="owner_id">${users.map((u) => opt(u.user_id, `${u.name} · ${u.role}`, u.user_id === S.me.user_id))}</select></label>
        <label class="fl-lb">Sales team<input class="inp" name="sales_team" maxlength="60"></label></div>
        <div class="card mt"><div class="hd"><h3>Hypotheses</h3><span class="muted small">From the brief (kept as written) and AI proposals · everyone in the practice is alerted</span></div>${hyps.map((h, i) => html`<label class="row"><input type="checkbox" name="h${i}" value="1" ${h.source === 'Brief' ? raw('checked') : ''}> ${h.statement} <span class="chip c-grey">${h.phase}</span> <span class="chip ${h.source === 'Brief' ? 'c-blue' : 'c-violet'}">${h.source === 'Brief' ? 'From brief' : 'AI proposal'}</span></label>`)}</div>
        <div class="right mt">${btn('Use a different brief', 'nc-reset')} <button class="btn pri" type="submit">Create campaign</button></div><div class="err"></div></form>`;
      st.hyps = hyps;
    }
    if (st.step === 2) body = html`<div class="callout info mb"><b>${st.created.campaign_id} · ${st.created.name}</b> ${prChip(st.created.practice)} created as Planned. It now appears in the Campaigns tab of the practice's data sheets.</div>${btn('Open campaign', 'go', { view: 'campaign', campaign: st.created.campaign_id }, 'pri')} ${btn('New campaign', 'nc-reset')}`;
    return html`${head('New campaign', `Link the campaign brief (Google Doc). AI builds the profile, suggests the practice and reads the brief's hypotheses; you can change anything.`)}<div class="card">${stepper}${body}</div>`;
  };
  FORM.brief = async (f, d) => { const b = (await api('/campaigns/brief', { method: 'POST', body: { doc_url: d.doc_url } })).data; const users = (await api('/options/users')).data; Object.assign(S.nc, { step: 1, brief: b, users }); render(); };
  FORM['create-campaign'] = async (f, d) => {
    const hyps = S.nc.hyps.filter((_, i) => d[`h${i}`]).map((h) => ({ statement: h.statement, phase: h.phase, source: h.source }));
    const body = { brief_id: S.nc.brief.brief_id, hypotheses: hyps };
    ['practice', 'owner_id', 'sales_team', ...FIELDS.map((x) => x[0])].forEach((k) => { body[k] = d[k] || ''; });
    S.nc.created = (await api('/campaigns', { method: 'POST', body })).data; S.nc.step = 2; render();
  };
  ACT['nc-reset'] = () => { S.nc = { step: 0 }; return render(); };

  // ================================================================ my data sheets
  VIEWS.mysheet = async () => {
    const sheets = (await api('/data-sources/me')).data;
    const week = sheets[0] ? sheets[0].fy_week : '';
    return html`${head('My data sheets', 'One Google Sheet per practice. Pick the campaign by name; Campaign ID, Practice and FY Week fill in automatically. Add hypotheses on the Campaigns tab (columns J–K).')}
      <div class="callout warn mb"><b>${week}</b> · update your sheets by <b>Friday 11:00 IST</b>. The app reads them at 14:00 IST on Friday and daily at 20:00 IST.</div>
      ${sheets.length ? html`<div class="grid g2">${sheets.map((s) => { const run = s.last_run || {}; const c = run.counts || {}; return html`<div class="sheetcard"><div class="row"><b>${S.practices[s.practice] || s.practice} – Campaign Data</b><span class="grow"></span>${prChip(s.practice)} ${ext(s.sheet_url, 'Open sheet ↗')} ${btn('↻ Sync now', 'sync-now', { id: s.source_id }, 'sm')}</div>
        <div class="statusline mt-s">Template ${s.template_version} · last sync ${s.last_synced_at ? s.last_synced_at.replace('T', ' ').slice(0, 16) + ' UTC' : 'never'} · ${run.status || ''} · ${fmt(c.read || 0)} rows read · ${fmt(c.rejected || 0)} rejected · ${fmt(c.warnings || 0)} warnings</div>
        ${table(['Campaign', 'P1', 'P2', 'P3'], s.campaigns.map((x) => [html`<b>${x.name}</b><div class="id">${x.campaign_id}</div>`, tick(x.p1), tick(x.p2), tick(x.p3)]))}
        ${(run.errors || []).length ? html`<h4 class="mt">Rows to fix (also in the Sync Message column)</h4>${table(['Tab', 'Row', 'Issue'], run.errors.slice(0, 30).map((e) => [e.tab, e.row, e.message]))}` : ''}</div>`; })}</div>` : empty('No data sheets yet. They are created when an Administrator adds you to a practice.')}`;
  };
  ACT['sync-now'] = async (el) => { await api(`/data-sources/${encodeURIComponent(el.dataset.id)}/sync`, { method: 'POST' }); toast('Sync queued; refresh in a minute'); };

  // ================================================================ phase screens
  async function picker() {
    const list = await campaigns();
    if (!list.length) return { list, sel: null, el: empty('No campaigns match the filters.') };
    const sel = list.find((c) => c.campaign_id === S.p.campaign) || list[0];
    S.p.campaign = sel.campaign_id;
    return { list, sel, el: html`<div class="row mb"><label class="fl-lb">Campaign <select class="inp picker" data-change="pick">${list.map((c) => opt(c.campaign_id, `${c.name} · ${c.campaign_id}`, c.campaign_id === sel.campaign_id))}</select></label>${prChip(sel.practice)} ${statusChip(sel.status)} <span class="grow"></span>${can('own_sheet') ? btn('▦ My data sheets', 'go', { view: 'mysheet' }, 'sm') : ''}</div>` };
  }
  function scoreCard(ph, s, cid) {
    const sc = s || {};
    const ov = sc.override || (sc.metrics || {}).override;
    return card(`${PH[ph]} score`, html`<div class="row"><div class="big">${sc.score === null || sc.score === undefined ? 'N/A' : fmt(sc.score, 1)}</div><span class="chip c-grey">${sc.status || 'No data'}</span><span class="muted small">coverage ${fmt(sc.coverage || 0)}%</span></div>
      ${ov ? html`<div class="ovrd mt-s"><span class="chip c-blue">Overridden → ${ov.value}</span> <span class="muted small">“${ov.reason}”</span></div>` : ''}
      ${sc.dims && Object.keys(sc.dims).length ? bars(Object.entries(sc.dims).map(([l, v]) => ({ l: l.replace(/_/g, ' '), v }))) : ''}
      <div class="mt">${can('override') ? btn('Override score', 'ovr-phase', { id: `${cid}:${ph}`, ai: sc.score ?? '' }, 'sm') : ''}</div>`);
  }
  ACT['ovr-phase'] = (el) => modal(html`<h3>Override phase score</h3><p class="muted small">AI/computed value: ${el.dataset.ai || 'N/A'}. The override stays in place when data changes until removed.</p><form data-form="ovr" data-entity="phase_score" data-eid="${el.dataset.id}" data-field="score" data-ai="${el.dataset.ai}"><label class="fl-lb">New score (0–100)<input class="inp num" name="value" type="number" min="0" max="100" required></label>${reasonField}<div class="right mt">${btn('Cancel', 'close-modal')} <button class="btn pri" type="submit">Save override</button></div><div class="err"></div></form>`);
  FORM.ovr = async (f, d) => { await api('/overrides', { method: 'POST', body: { entity: f.dataset.entity, entity_id: f.dataset.eid, field: f.dataset.field, value: d.value, reason: d.reason, ai_value: f.dataset.ai || null } }); modal(''); toast('Override saved and audit-logged'); render(); };
  function recPanel(recs, cid) {
    if (!recs.length) return card('AI recommendations', empty('No significant gaps: no improvement needed right now.'));
    return card('AI recommendations', html`${recs.map((r) => html`<div class="rec mb"><div class="row"><span class="chip ${r.impact === 'High' ? 'c-red' : 'c-amber'}">${r.impact} impact</span><b>${r.title}</b><span class="chip c-grey">${r.status}</span></div>
      <div class="muted small mt-s"><b>Evidence:</b> ${r.evidence}</div><div class="small mt-s"><b>Suggested action:</b> ${r.action}</div>
      <div class="row mt-s">${(r.hypothesis_ids || []).map((h) => html`<span class="chip c-teal">${h}</span>`)}${can('hypotheses') && r.status === 'Open' ? html`${btn((r.hypothesis_ids || []).length ? '+ Test another angle' : 'Test as hypothesis', 'rec-hyp', { id: r.rec_id }, 'sm pri')}${btn('Mark actioned', 'rec-done', { id: r.rec_id }, 'sm')}${btn('Override', 'rec-ovr', { id: r.rec_id }, 'sm')}` : ''}</div></div>`)}`);
  }
  ACT['rec-hyp'] = async (el) => { const h = (await api(`/recommendations/${encodeURIComponent(el.dataset.id)}`, { method: 'POST', body: { action: 'hypothesis' } })).data; toast(`${h.hypothesis_id} created · alert emailed to the practice`); render(); };
  ACT['rec-done'] = async (el) => { await api(`/recommendations/${encodeURIComponent(el.dataset.id)}`, { method: 'POST', body: { action: 'actioned' } }); toast('Marked actioned'); render(); };
  ACT['rec-ovr'] = (el) => modal(html`<h3>Override recommendation</h3><form data-form="ovr" data-entity="recommendation" data-eid="${el.dataset.id}" data-field="status"><label class="fl-lb">Reason<select class="inp" name="value">${['Not relevant', 'Already addressed', 'Deferred'].map((x) => opt(x, x))}</select></label>${reasonField}<div class="right mt"><button class="btn pri" type="submit">Save</button></div><div class="err"></div></form>`);

  async function phaseView(ph, title, sub, extra) {
    const pk = await picker();
    if (!pk.sel) return html`${head(title, sub)}${pk.el}`;
    const d = (await api(`/campaigns/${encodeURIComponent(pk.sel.campaign_id)}/phase/${ph}`)).data;
    return html`${head(title, sub)}${pk.el}<div class="grid g64 mb">${scoreCard(ph, d.score, pk.sel.campaign_id)}${recPanel(d.recommendations, pk.sel.campaign_id)}</div>${await extra(d, pk.sel)}`;
  }
  VIEWS.p1 = () => phaseView('p1', 'Phase 1 · Audience analysis', 'Are we targeting the right companies and decision-makers? Source: P1_Audience tab of the data sheets.', async (d) => {
    const m = (d.score || {}).metrics || {};
    if (!m.contacts) return empty('No audience rows yet for this campaign.');
    return html`<div class="grid g4 mb">${kpi('Unique contacts', fmt(m.contacts), `${fmt(m.rows)} rows · ${fmt(m.duplicates)} duplicates`)}${kpi('Companies', fmt(m.companies), `${fmt(m.contacts_per_company, 2)} contacts per company`)}${kpi('Decision-makers', pct(m.decision_makers), nd(m.decision_makers), 'green')}${kpi('Rows in sheet', fmt(d.rows), 'synced', 'grey')}</div>
      <div class="grid g3">${['seniority', 'industry', 'geography'].map((k) => card(k[0].toUpperCase() + k.slice(1), bars((m[k] || []).map(([l, v]) => ({ l, v, c: '#2F6BFF', t: fmt(v) })), Math.max(1, ...(m[k] || []).map((x) => x[1])))))}</div>`;
  });
  VIEWS.p2 = () => phaseView('p2', 'Phase 2 · Engagement analysis', 'How is the audience responding across Email and LinkedIn? Every rate shows numerator and denominator.', async (d) => {
    const m = (d.score || {}).metrics || {};
    const em = m.email, li = m.linkedin, sl = m.smartlinks, rs = m.responses;
    const out = [];
    if (em) out.push(html`<div class="card mb"><div class="hd"><h3>Email</h3>${score(em.score)}</div><div class="funnel4"><div><div class="muted small">Delivered</div><div class="v">${fmt(em.delivered)}</div><div class="small">${pct(em.delivery)} of ${fmt(em.sent)} sent</div></div><div><div class="muted small">Unique opens</div><div class="v">${pct(em.open)}</div><div class="small">indicator only</div></div><div><div class="muted small">Human click-through</div><div class="v">${pct(em.ctr)}</div><div class="small">${nd(em.ctr)} · bots ${pct(em.bot_clicks)}</div></div><div class="${(em.lp_conversion || {}).pct !== null && (em.lp_conversion || {}).pct < 4 ? 'bad' : ''}"><div class="muted small">Landing-page conversion</div><div class="v">${pct(em.lp_conversion)}</div><div class="small">${nd(em.lp_conversion)}</div></div></div>
      ${table(['Measure', 'Rate', 'n / d'], [['Positive replies', pct(em.positive), nd(em.positive)], ['Follow-up coverage', pct(em.follow_up), nd(em.follow_up)], ['Meeting interest', pct(em.meeting_interest), nd(em.meeting_interest)], ['Unsubscribes', pct(em.unsubscribe), nd(em.unsubscribe)]])}
      <h4 class="mt">By stage</h4>${table(['Stage', 'Delivered', 'Clicks', 'CTR', 'Positive'], (em.by_stage || []).map((r) => [r.name, fmt(r.Delivered), fmt(r['Unique User Clicks']), r.ctr_pct === null ? 'N/A' : `${fmt(r.ctr_pct, 2)}%`, fmt(r['Positive Replies'])]))}
      ${(em.ab_tests || []).length ? html`<h4 class="mt">A/B tests</h4>${table(['Batch', 'Stage', 'A', 'CTR', 'B', 'CTR', 'z (clicks)'], em.ab_tests.map((t) => [t.batch, t.stage, t.a.subject, pct(t.a.ctr), t.b.subject, pct(t.b.ctr), t.z_ctr === null ? 'N/A' : html`${fmt(t.z_ctr, 2)} ${Math.abs(t.z_ctr) >= 1.96 ? html`<span class="chip c-green">significant</span>` : ''}`]))}` : ''}</div>`);
    if (li) out.push(card('LinkedIn', table(['Measure', 'Rate', 'n / d'], [['Acceptance', pct(li.acceptance), nd(li.acceptance)], ['Replies', pct(li.replies), nd(li.replies)], ['Positive', pct(li.positive), nd(li.positive)], ['Meeting interest', pct(li.meeting_interest), nd(li.meeting_interest)]]), score(li.score)));
    if (sl) out.push(card('Sales Navigator Smart Links', table(['Smart Link', 'Views', 'Unique viewers'], (sl.by_link || []).map((r) => [r.name, fmt(r.Views), fmt(r['Unique Viewers'])])), html`<span class="muted small">avg view ${fmt(sl.avg_view_time_s)} s</span>`));
    if (rs) out.push(card('Replies by type', bars(rs.by_type.map(([l, v]) => ({ l, v, c: '#6A58D0', t: fmt(v) })), Math.max(1, ...rs.by_type.map((x) => x[1]))), html`<span class="muted small">pipeline $${fmt(rs.pipeline_usd)}</span>`));
    return out.length ? html`<div class="grid g2">${out}</div>` : empty('No engagement rows yet for this campaign.');
  });
  VIEWS.p3 = () => phaseView('p3', 'Phase 3 · Content analysis', 'Which messages, landing pages, decks and flyers drive meaningful responses? 5–20 messages per channel plus all replies.', async (d) => {
    const ch = ((d.score || {}).metrics || {}).channels || {};
    const links = d.links || [];
    return html`<div class="grid g3 mb">${['Email', 'LinkedIn'].map((c) => kpi(`${c} messages analysed`, ch[c] ? `${ch[c].analysed} of ${ch[c].messages}` : '0', ch[c] && !ch[c].sufficient ? 'Insufficient data (fewer than 5)' : `limit ${d.sampling.min}–${d.sampling.max}`))}${kpi('Linked content', links.length, `${(d.funnels || []).length} funnel diagnoses`, 'grey')}</div>
      ${(d.funnels || []).map((f) => html`<div class="callout warn mb"><b>${f.pattern}.</b> ${f.explanation} <span class="muted small">Focus: ${f.focus} · rates computed in code</span></div>`)}
      ${card('Linked content (landing pages, decks, flyers, Smart Links)', table(['Link', 'Type', 'Snapshot', 'Score', 'Findings'], links.map((l) => { const sc = l.score || {}; const snap = (l.snapshots || []).slice(-1)[0] || {}; return [html`<b>${l.data['Link Name']}</b><div class="muted small">${l.data.Channel}</div>`, html`<span class="chip c-blue">${l.data['Link Type']}</span>`, html`${snap.captured_at ? snap.captured_at.slice(0, 10) : '—'} <span class="chip c-grey">${snap.status || 'pending'}</span>${snap.message ? html`<div class="err">${snap.message}</div>` : ''}`, score(sc.overall), html`${((sc.findings || {}).findings || []).slice(0, 3).map((x) => html`<div class="small">• ${x}</div>`)}${sc.score_id && can('override') ? btn('Override', 'ovr-link', { id: sc.score_id, ai: sc.overall }, 'sm ghost') : ''}`]; })))}
      <div class="mt">${card('Analysed messages', table(['Message', 'Why selected', 'Score', 'Dimensions', 'Findings'], (d.messages || []).map((m) => [html`<b>${m.channel}</b> · ${m.message['Message Stage'] || ''} ${m.message.Variant || ''}<div class="muted small">${m.message['Subject Line'] || ''}</div>`, m.sample_reason, score(m.overall), bars(Object.entries(m.scores || {}).map(([l, v]) => ({ l, v }))), html`${((m.findings || {}).findings || []).map((x) => html`<div class="small">• ${x}</div>`)}${can('override') ? btn('Override', 'ovr-msg', { id: m.score_id, ai: m.overall }, 'sm ghost') : ''}`])))}</div>`;
  });
  ACT['ovr-link'] = (el) => modal(html`<h3>Override linked-content score</h3><form data-form="ovr" data-entity="link_score" data-eid="${el.dataset.id}" data-field="overall" data-ai="${el.dataset.ai}"><label class="fl-lb">Score<input class="inp num" type="number" name="value" min="0" max="100" required></label>${reasonField}<div class="right mt"><button class="btn pri" type="submit">Save</button></div><div class="err"></div></form>`);
  ACT['ovr-msg'] = (el) => modal(html`<h3>Override message score</h3><form data-form="ovr" data-entity="content_score" data-eid="${el.dataset.id}" data-field="overall" data-ai="${el.dataset.ai}"><label class="fl-lb">Score<input class="inp num" type="number" name="value" min="0" max="100" required></label>${reasonField}<div class="right mt"><button class="btn pri" type="submit">Save</button></div><div class="err"></div></form>`);
  VIEWS.p4 = () => phaseView('p4', 'Phase 4 · Meeting analysis', 'Are campaigns producing quality meetings? Notes come from Google Docs; recordings from Google Drive (with consent).', async (d) => {
    const ms = d.meetings || [];
    if (!ms.length) return empty('No meetings in the data sheets for this campaign yet.');
    return html`${ms.map((m) => { const a = m.analysis || {}; const f = a.fields || {}; return html`<div class="card mb"><div class="hd"><h3>${m.data['Company Name']} <span class="sub">${m.data['Meeting Type'] || ''} · ${m.row_date} · ${m.data['Meeting Status']}</span></h3>${score(a.score)}</div>
      ${a.status && a.status !== 'Analysed' ? html`<div class="callout warn">${a.status}: ${a.message}</div>` : ''}
      ${Object.keys(f).length ? table(['Field', 'Value', 'Basis', ''], Object.entries(f).map(([k, v]) => [k.replace(/_/g, ' '), html`${v.override ? html`<s class="muted">${v.value}</s> <b>${v.override.value}</b>` : v.value}${v.evidence ? html`<div class="evidence">${v.evidence}</div>` : ''}`, html`<span class="chip ${v.basis === 'Stated' ? 'c-green' : v.basis === 'Inferred' ? 'c-amber' : 'c-grey'}">${v.basis}</span>`, can('override') ? btn('Override', 'ovr-meet', { id: m.row_key, field: k }, 'sm ghost') : ''])) : ''}</div>`; })}`;
  });
  ACT['ovr-meet'] = (el) => modal(html`<h3>Override "${el.dataset.field.replace(/_/g, ' ')}"</h3><form data-form="ovr" data-entity="meeting" data-eid="${el.dataset.id}" data-field="${el.dataset.field}"><label class="fl-lb">Value<input class="inp" name="value" maxlength="1000" required></label>${reasonField}<div class="right mt"><button class="btn pri" type="submit">Save</button></div><div class="err"></div></form>`);

  // ================================================================ hypotheses
  VIEWS.hypotheses = async () => {
    const [hs, list] = await Promise.all([api('/hypotheses' + fq()).then((r) => r.data), campaigns()]);
    const n = (r) => hs.filter((h) => ((h.override || {}).value || h.result) === r).length;
    const src = { Brief: 'c-blue', AI: 'c-violet', 'AI recommendation': 'c-amber', User: 'c-teal', Sheet: 'c-teal' };
    return html`${head('Hypotheses', 'Hypotheses come from campaign briefs, data-sheet Campaigns tabs, AI recommendations and users. Every new hypothesis is emailed to all active users who work in that practice, to follow in the coming FY week.')}
      <div class="grid g5 mb">${kpi('Hypotheses', hs.length, 'in view')}${kpi('Supported', n('Supported'), 'evidence confirms', 'green')}${kpi('Not supported', n('Not supported'), 'no effect or the opposite', 'red')}${kpi('Inconclusive', n('Inconclusive'), 'sample too small', 'amber')}${kpi('Testing', n('Testing'), 'collecting data')}</div>
      <div class="card mb">${table(['ID', 'Hypothesis', 'Source', 'Test', 'Result', 'Evidence', ''], hs.map((h) => [html`<span class="id">${h.hypothesis_id}</span><div class="muted small">${h.campaign_id}</div>`, html`<b>${h.statement}</b>${h.status_note ? html`<div class="chip c-amber">${h.status_note}</div>` : ''}`, html`<span class="chip ${src[h.source] || 'c-grey'}">${h.source === 'Sheet' ? 'From data sheet' : h.source}</span>`, html`<div class="small">${(h.metric || {}).metric || 'being defined'}${(h.metric || {}).test_filter ? ` · test: “${h.metric.test_filter}”` : ''}</div>`, h.override ? html`<span class="chip c-blue">${h.override.value}</span><div class="muted small">AI said: ${h.result}</div>` : html`<span class="chip ${RESC[h.result]}">${h.result}</span>`, html`<span class="small">${h.evidence}</span>`, html`<span class="tbl-actions">${btn('Re-evaluate', 'hyp-eval', { id: h.hypothesis_id }, 'sm ghost')}${can('override_hypothesis') ? (h.override ? btn('Remove override', 'ovr-del', { id: h.override.override_id }, 'sm ghost') : btn('Override', 'hyp-ovr', { id: h.hypothesis_id, ai: h.result }, 'sm ghost')) : ''}</span>`]))}</div>
      ${can('hypotheses') ? html`<div class="card"><div class="hd"><h3>Add a hypothesis</h3><span class="muted small">AI defines the test metric · everyone in the practice gets an email alert</span></div><form data-form="add-hyp"><div class="formrow"><label class="fl-lb">Hypothesis<input class="inp" name="statement" required minlength="10" maxlength="500" placeholder="e.g. Shorter follow-ups get more replies from CFOs"></label><label class="fl-lb">Campaign<select class="inp" name="campaign_id">${list.map((c) => opt(c.campaign_id, `${c.name} · ${c.practice}`))}</select></label><label class="fl-lb">Phase<select class="inp" name="phase">${['P1', 'P2', 'P3', 'P4'].map((p) => opt(p, p, p === 'P3'))}</select></label></div><div class="right"><button class="btn pri" type="submit">Add hypothesis</button></div><div class="err"></div></form></div>` : ''}`;
  };
  FORM['add-hyp'] = async (f, d) => { const h = (await api('/hypotheses', { method: 'POST', body: d })).data; toast(`${h.hypothesis_id} added · alert emailed to the practice`); render(); };
  ACT['hyp-eval'] = async (el) => { await api(`/hypotheses/${encodeURIComponent(el.dataset.id)}/evaluate`, { method: 'POST' }); toast('Re-evaluated'); render(); };
  ACT['hyp-ovr'] = (el) => modal(html`<h3>Override hypothesis result</h3><p class="muted small">AI said: ${el.dataset.ai}. It stays visible next to your result.</p><form data-form="ovr" data-entity="hypothesis" data-eid="${el.dataset.id}" data-field="result" data-ai="${el.dataset.ai}"><label class="fl-lb">Result<select class="inp" name="value">${['Supported', 'Not supported', 'Inconclusive', 'Testing'].map((x) => opt(x, x))}</select></label>${reasonField}<div class="right mt"><button class="btn pri" type="submit">Save</button></div><div class="err"></div></form>`);
  ACT['ovr-del'] = async (el) => { await api(`/overrides/${encodeURIComponent(el.dataset.id)}`, { method: 'DELETE' }); toast('Override removed'); render(); };

  // ================================================================ scorecards & decisions
  VIEWS.scorecards = async () => {
    const pk = await picker();
    if (!pk.sel) return html`${head('Campaign scorecard', '')}${pk.el}`;
    const cid = pk.sel.campaign_id;
    const d = (await api(`/campaigns/${encodeURIComponent(cid)}/scorecard`)).data;
    const ph = d.phases || {};
    const ov = ph.overall || {};
    let dec = '';
    if (can('decide')) {
      let ai = {};
      try { ai = (await api(`/campaigns/${encodeURIComponent(cid)}/ai-decision`)).data; } catch (e) { ai = { decision: 'N/A', rationale: e.message }; }
      dec = html`<div class="callout violet mb">AI-recommended decision: <b>${ai.decision}</b>. ${ai.rationale}</div>${btn('Accept AI recommendation', 'dec-accept', { id: cid }, 'pri')} ${btn('Override', 'dec-ovr', { id: cid })}`;
    } else dec = html`<div class="callout info">Decisions are accepted or overridden by P2M and the Sales / Business Head.</div>`;
    return html`${head('Campaign scorecard', 'Phases 1–4 combined into one score (weights rescaled over phases with data). AI recommends the decision; leadership accepts or overrides it with a reason.')}${pk.el}
      <div class="grid g64 mb"><div class="card"><div class="grid g4">${['p1', 'p2', 'p3', 'p4'].map((k) => { const r = ph[k] || {}; return html`<div class="phasecard"><div class="ph">${k.toUpperCase()} · ${d.weights[k]}%</div><div class="nm">${PH[k]}</div><div class="big">${r.score === null || r.score === undefined ? 'N/A' : fmt(r.score, 1)}</div><span class="chip c-grey">${r.status || 'No data'}</span><div class="mt">${can('override') ? btn('Override', 'ovr-phase', { id: `${cid}:${k}`, ai: r.score ?? '' }, 'sm ghost') : ''}</div></div>`; })}</div>
      <div class="callout ${ov.coverage < 100 ? 'warn' : 'info'} mt">Score uses ${fmt(ov.coverage || 0)}% of the phase weight. ${ov.score === null ? 'Less than half the weight has data, so no overall score is produced.' : 'Missing phases are excluded, not treated as zero.'}</div></div>
      <div class="card">${ring(ov.score)}<div class="mt">${bandChip(ov.status)}</div><div class="muted small">confidence ${(ov.metrics || {}).confidence || '—'}</div></div></div>
      <div class="grid g2"><div class="card"><div class="hd"><h3>Leadership decision</h3></div>${dec}${(d.decisions || []).map((x) => html`<div class="callout info mt"><b>${x.decision}</b> ${x.accepted ? '(accepted AI)' : '(override)'} · ${x.owner_name} · ${x.created_at.slice(0, 10)}<div class="small">${x.comments}</div></div>`)}</div>
      ${card('Profile', html`<dl class="kv"><dt>Practice</dt><dd>${prChip(d.campaign.practice)}</dd><dt>Solution</dt><dd>${d.campaign.solution}</dd><dt>ICP</dt><dd>${d.campaign.industries} · ${d.campaign.geography}</dd><dt>Owner</dt><dd>${d.campaign.owner_name}</dd></dl>`)}</div>`;
  };
  ACT['dec-accept'] = (el) => modal(html`<h3>Accept the AI recommendation</h3><form data-form="decide" data-id="${el.dataset.id}" data-accept="1"><label class="fl-lb">Comments (optional)<textarea class="inp" name="comments" maxlength="1000"></textarea></label><div class="right mt"><button class="btn pri" type="submit">Record decision</button></div><div class="err"></div></form>`);
  ACT['dec-ovr'] = (el) => modal(html`<h3>Override the AI recommendation</h3><form data-form="decide" data-id="${el.dataset.id}" data-accept=""><label class="fl-lb">Your decision<select class="inp" name="decision">${['Scale', 'Continue', 'Optimize', 'Pause', 'Reassess after next WBR', 'Stop'].map((x) => opt(x, x))}</select></label><label class="fl-lb">Reason (required)<textarea class="inp" name="comments" required minlength="5" maxlength="1000"></textarea></label><div class="right mt"><button class="btn pri" type="submit">Record override</button></div><div class="err"></div></form>`);
  FORM.decide = async (f, d) => { await api(`/campaigns/${encodeURIComponent(f.dataset.id)}/decisions`, { method: 'POST', body: { accept: !!f.dataset.accept, decision: d.decision || '', comments: d.comments || '' } }); modal(''); toast('Decision recorded and audit-logged'); render(); };

  // ================================================================ WBR & AI cost
  VIEWS.wbr = async () => {
    const w = (await api('/reports/wbr' + fq())).data;
    return html`${head(`Weekly Business Review · ${w.week}`, `Week ${w.range[0]} to ${w.range[1]}. Generated from synced data only.`, html`<a class="btn" href="/api/v1/reports/executive/export${fq()}">⬇ Excel</a>`)}
      <div class="grid g4 mb">${kpi('Campaigns launched', w.launched.length, 'started last FY week')}${kpi('Positive responses', fmt(w.kpis.positive), 'all time, in view', 'green')}${kpi('Pipeline', '$' + fmt(w.kpis.pipeline_usd), 'from replies', 'amber')}${kpi('Decisions pending', w.decisions_pending.length, 'active, not in scale band', 'red')}</div>
      <div class="card mb"><div class="hd"><h3>By practice</h3></div>${practiceTable(w.by_practice)}</div>
      <div class="grid g2 mb">${card('Top-performing campaigns', campTable(w.top, true))}${card('Underperforming campaigns', campTable(w.under, true))}</div>
      <div class="grid g2">${card('Hypotheses to follow this week', w.follow_this_week.length ? html`<div class="list">${w.follow_this_week.map((h) => html`<div class="li"><div><div class="t">${h.statement}</div><div class="m">${h.hypothesis_id} · ${h.campaign_id}</div></div></div>`)}</div>` : empty('None in testing.'))}
      ${card('Hypothesis outcomes updated', w.hypotheses_updated.length ? html`<div class="list">${w.hypotheses_updated.map((h) => html`<div class="li"><div><div class="t">${h.statement}</div><div class="m">${h.evidence}</div></div><div class="r"><span class="chip ${RESC[h.result]}">${h.result}</span></div></div>`)}</div>` : empty('No changes last week.'))}</div>`;
  };
  async function costPanel(admin) {
    const c = (await api('/ai-usage')).data;
    return html`<div class="grid g4 mb">${kpi('Spend this month', '$' + fmt(c.mtd_usd, 2), `of $${fmt(c.budget_usd)} · ${fmt(c.pct, 1)}%`, c.pct >= 100 ? 'red' : c.pct >= 80 ? 'amber' : 'green')}${kpi('AI calls', fmt(c.calls), `${fmt(c.cache_hits)} cache hits`)}${kpi('Hard stop', c.hard_stop ? 'On' : 'Off', 'bulk jobs over budget need approval', 'grey')}${kpi('Blocked jobs', c.blocked.length, 'awaiting Administrator approval', c.blocked.length ? 'red' : 'grey')}</div>
      <div class="grid g2 mb">${card('By task (USD)', bars(c.by_task.map(([l, v]) => ({ l, v, c: '#6A58D0', t: '$' + fmt(v, 2) })), Math.max(0.01, ...c.by_task.map((x) => x[1]))))}${card('By campaign (USD)', bars(c.by_campaign.map(([l, v]) => ({ l, v, c: '#2F6BFF', t: '$' + fmt(v, 2) })), Math.max(0.01, ...c.by_campaign.map((x) => x[1]))))}</div>
      ${admin && c.blocked.length ? card('Over-budget jobs awaiting approval', table(['Campaign', ''], c.blocked.map((b) => [b, btn('Approve', 'ai-approve', { id: b }, 'sm pri')]))) : ''}
      ${card('Recent calls', table(['Time (UTC)', 'Task', 'Model', 'Campaign', 'Tokens in/out', 'Cost', 'Status'], c.recent.map((r) => [r.timestamp_utc.slice(0, 16).replace('T', ' '), r.task_type, r.model, r.campaign_id, `${fmt(r.input_tokens)}/${fmt(r.output_tokens)}`, '$' + fmt(r.cost_usd, 4), r.status])))}`;
  }
  VIEWS.aicost = async () => html`${head('AI usage & cost', 'Month-to-date AI spend in USD (read-only for P2M; the budget and approvals are managed by the Administrator).')}${await costPanel(false)}`;
  ACT['ai-approve'] = async (el) => { await api(`/admin/ai-jobs/${encodeURIComponent(el.dataset.id)}/approve`, { method: 'POST' }); toast('Approved and audit-logged'); render(); };
  ['5', '6', '7', '8'].forEach((n) => { VIEWS['planned' + n] = async () => html`<div class="planned-wrap"><span class="chip c-violet badge">Phase ${n}</span><h2>${{ 5: 'Opportunity Qualification', 6: 'Solutioning & POC', 7: 'Proposal & Negotiation', 8: 'Deal Closure' }[n]}</h2><p><b>Planned for a future release.</b> Campaign, Company and Contact IDs are already reserved for it.</p></div>`; });

  window.CI_SCREENS_ADMIN(CI, { link, ext, campaigns, reasonField, costPanel, practiceTable });
};
