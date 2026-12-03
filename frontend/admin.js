/* Business settings (P2M) and Administration (Administrator) screens. */
'use strict';
window.CI_SCREENS_ADMIN = (CI, X) => {
  const { S, api, html, raw, fmt, prChip, kpi, card, head, empty, bars, table, btn, opt, modal, toast, render, can, ACT, FORM, CHANGE, VIEWS } = CI;
  const { reasonField, costPanel } = X;
  const ROLES = ['Sales', 'Marketing', 'P2M', 'Sales / Business Head', 'Administrator'];
  const tabs = (scope, list) => html`<div class="tabs mb" role="tablist">${list.map(([k, l]) => html`<button type="button" role="tab" class="tab ${S.tab[scope] === k ? 'on' : ''}" aria-selected="${S.tab[scope] === k ? 'true' : 'false'}" data-act="tab" data-scope="${scope}" data-tab="${k}">${l}</button>`)}</div>`;
  ACT.tab = (el) => { S.tab[el.dataset.scope] = el.dataset.tab; return render(); };
  const when = (iso) => (iso ? String(iso).slice(0, 16).replace('T', ' ') : '—');

  // Generic editor for a flat (or one-level nested) settings object. Numbers stay numbers; booleans become checkboxes.
  function settingForm(key, value, editable, note = '') {
    const field = (path, v) => {
      const name = path.join('.');
      const label = path[path.length - 1].replace(/_/g, ' ');
      if (typeof v === 'boolean') return html`<label class="row"><input type="checkbox" name="${name}" value="1" ${v ? raw('checked') : ''} ${editable ? '' : raw('disabled')}> ${label}</label>`;
      if (typeof v === 'number') return html`<label class="fl-lb">${label}<input class="inp num" type="number" step="any" name="${name}" value="${v}" data-kind="n" ${editable ? '' : raw('disabled')}></label>`;
      if (Array.isArray(v)) return html`<label class="fl-lb">${label} <span class="muted small">(one per line)</span><textarea class="inp" name="${name}" data-kind="list" ${editable ? '' : raw('disabled')}>${v.join('\n')}</textarea></label>`;
      if (v && typeof v === 'object') return html`<fieldset class="card"><legend>${label}</legend><div class="grid g3">${Object.entries(v).map(([k, x]) => field([...path, k], x))}</div></fieldset>`;
      return html`<label class="fl-lb">${label}<input class="inp" name="${name}" value="${v ?? ''}" maxlength="500" ${editable ? '' : raw('disabled')}></label>`;
    };
    const sum = key.endsWith('_weights') ? html`<span class="chip c-grey">must total 100</span>` : '';
    return html`<div class="card mb"><div class="hd"><h3>${key.replace(/_/g, ' ')} ${sum}</h3><span class="muted small">${note}</span></div><form data-form="setting" data-key="${key}"><div class="grid g3">${Object.entries(value).map(([k, v]) => field([k], v))}</div>${editable ? html`<div class="right mt"><button class="btn pri" type="submit">Save</button></div><div class="err"></div>` : ''}</form></div>`;
  }
  FORM.setting = async (f) => {
    const key = f.dataset.key;
    const cur = S.settingsCache[key];
    const out = JSON.parse(JSON.stringify(cur));
    const setPath = (obj, path, v) => { let o = obj; path.slice(0, -1).forEach((p) => { o = o[p]; }); o[path[path.length - 1]] = v; };
    const getPath = (obj, path) => path.reduce((o, p) => o[p], obj);
    f.querySelectorAll('input[name], textarea[name]').forEach((el) => {
      const path = el.name.split('.');
      const orig = getPath(cur, path);
      let v;
      if (el.type === 'checkbox') v = el.checked;
      else if (el.dataset.kind === 'n') { v = Number(el.value); if (!Number.isFinite(v)) throw new Error(`${el.name} must be a number`); }
      else if (el.dataset.kind === 'list') v = el.value.split('\n').map((s) => s.trim()).filter(Boolean);
      else v = typeof orig === 'string' ? el.value : el.value;
      setPath(out, path, v);
    });
    await api(`/settings/${encodeURIComponent(key)}`, { method: 'PUT', body: { value: out } });
    toast('Saved and audit-logged'); render();
  };

  // ================================================================ business settings (P2M; Administrator read-only)
  VIEWS.settings = async () => {
    const editable = can('business_settings');
    const t = S.tab.settings;
    const tabList = [['practices', 'Practices'], ['weights', 'Weights & thresholds'], ['benchmarks', 'Benchmarks & AI rules'], ['widgets', 'Widget presets'], ['notify', 'Notification content']];
    if (can('approve_corrections')) tabList.push(['corrections', 'Correction requests']);
    if (can('file_upload')) tabList.push(['upload', 'File upload (fallback)']);
    let body = '';
    if (t === 'practices') {
      const ps = (await api('/settings/practices')).data;
      body = html`${card('Practices', table(['Code', 'Name', 'Description', 'Campaigns', 'Status', ''], ps.map((p) => [html`<b>${p.code}</b>`, prChip(p.code), p.description, fmt(p.campaigns || 0), p.active ? html`<span class="chip c-green">Active</span>` : html`<span class="chip c-grey">Inactive</span>`, editable ? btn('Edit', 'pr-edit', { code: p.code, name: p.name, desc: p.description || '', active: p.active ? '1' : '' }, 'sm ghost') : ''])))}
        ${editable ? html`<div class="card mt"><div class="hd"><h3>Add practice</h3><span class="muted small">The 3-letter code is used in Campaign IDs and locks once a campaign uses it</span></div><form data-form="pr-add"><div class="formrow"><label class="fl-lb">Name<input class="inp" name="name" required minlength="2" maxlength="60"></label><label class="fl-lb">Code<input class="inp" name="code" required pattern="[A-Za-z]{3}" maxlength="3"></label><label class="fl-lb">Description<input class="inp" name="description" maxlength="300"></label></div><div class="right"><button class="btn pri" type="submit">Add practice</button></div><div class="err"></div></form></div>` : ''}`;
    } else {
      const all = (await api('/settings')).data;
      S.settingsCache = all;
      if (t === 'weights') body = html`${settingForm('phase_weights', all.phase_weights, editable, 'Overall score weights; changing them recomputes every campaign')}${settingForm('thresholds', all.thresholds, editable)}${['p1_weights', 'p2_email_weights', 'p2_linkedin_weights', 'p3_email_weights', 'p3_linkedin_weights', 'p4_weights'].map((k) => settingForm(k, all[k], editable))}`;
      if (t === 'benchmarks') body = html`${settingForm('benchmarks', all.benchmarks, editable, 'Used to scale metrics to 0–100 and to detect gaps')}${settingForm('recommendation', all.recommendation, editable, 'When AI raises a recommendation')}${settingForm('p3_sampling', all.p3_sampling, editable)}`;
      if (t === 'notify') body = html`<div class="callout info mb">Placeholders: {fy_week}, {week_range}, {next_fy_week}, {campaign}. Delivery (on/off, time, holidays) is set by the Administrator.</div>${settingForm('notification_content', all.notification_content, editable)}${can('read_business_settings') ? html`${btn('Send me a test Friday reminder', 'test-mail', { kind: 'friday' }, 'sm')} ${btn('Send me a test hypothesis alert', 'test-mail', { kind: 'hypothesis' }, 'sm')}` : ''}`;
      if (t === 'widgets') {
        const reg = all.widget_registry;
        const pre = all.widget_presets || {};
        body = html`<div class="callout info mb">Choose which widgets each role sees on My Workspace. Locked widgets are always shown for that role.</div>${ROLES.filter((r) => r !== 'Administrator').map((r) => { const el = reg.filter((w) => w.el.includes(r)); const vis = (pre[r] && pre[r].visible) || el.filter((w) => w.def.includes(r)).map((w) => w.id); return html`<div class="card mb"><div class="hd"><h3>${r}</h3></div><form data-form="presets" data-role="${r}"><div class="grid g3">${el.map((w) => { const locked = (w.lock || []).includes(r); return html`<label class="row"><input type="checkbox" name="${w.id}" value="1" ${vis.includes(w.id) || locked ? raw('checked') : ''} ${locked || !editable ? raw('disabled') : ''}> ${w.name} ${locked ? html`<span class="chip c-grey">locked</span>` : ''}</label>`; })}</div>${editable ? html`<div class="right mt"><button class="btn pri" type="submit">Save ${r} preset</button></div><div class="err"></div>` : ''}</form></div>`; })}`;
      }
      if (t === 'corrections') {
        const rs = (await api('/corrections')).data;
        body = card('Correction requests (rows changed after the correction window)', rs.length ? table(['Campaign', 'Tab', 'Row', 'Requested by', 'When', ''], rs.map((r) => [r.campaign_id, r.tab, r.row_key, r.requested_by, when(r.requested_at), html`${btn('Approve', 'corr', { id: r.request_id, ok: '1' }, 'sm pri')} ${btn('Reject', 'corr', { id: r.request_id, ok: '' }, 'sm')}`])) : empty('No pending correction requests.'));
      }
      if (t === 'upload') {
        const ps = (await api('/practices')).data;
        body = card('Upload an export (CSV or XLSX)', html`<p class="muted small">Fallback when data cannot be entered in a sheet. Files are type-checked and virus-scanned; rows go through the same validation as sheet sync.</p><form data-form="upload"><div class="formrow"><label class="fl-lb">Tab<select class="inp" name="tab">${['P1_Audience', 'P2_Email', 'P2_LinkedIn', 'P2_Responses', 'P3_Messages', 'P3_Links', 'P4_Meetings'].map((x) => opt(x, x))}</select></label><label class="fl-lb">Practice<select class="inp" name="practice">${ps.map((p) => opt(p.code, p.name))}</select></label><label class="fl-lb">File<input class="inp" type="file" name="file" required accept=".csv,.xlsx"></label></div><div class="right"><button class="btn pri" type="submit">Upload</button></div><div class="err"></div></form>`);
      }
    }
    return html`${head('Business settings', editable ? 'Owned by P2M. Every change is versioned and audit-logged.' : 'Read-only: business settings are owned by P2M.')}${tabs('settings', tabList)}${body}`;
  };
  ACT['pr-edit'] = (el) => modal(html`<h3>Edit practice ${el.dataset.code}</h3><form data-form="pr-edit" data-code="${el.dataset.code}"><label class="fl-lb">Name<input class="inp" name="name" value="${el.dataset.name}" required maxlength="60"></label><label class="fl-lb">Description<input class="inp" name="description" value="${el.dataset.desc}" maxlength="300"></label><label class="row"><input type="checkbox" name="active" value="1" ${el.dataset.active ? raw('checked') : ''}> Active</label><div class="right mt">${btn('Cancel', 'close-modal')} <button class="btn pri" type="submit">Save</button></div><div class="err"></div></form>`);
  FORM['pr-edit'] = async (f, d) => { await api(`/settings/practices/${encodeURIComponent(f.dataset.code)}`, { method: 'PUT', body: { name: d.name, description: d.description || '', active: !!d.active } }); modal(''); toast('Practice saved'); render(); };
  FORM['pr-add'] = async (f, d) => { await api('/settings/practices', { method: 'POST', body: { name: d.name, code: d.code.toUpperCase(), description: d.description || '' } }); toast('Practice added'); render(); };
  FORM.presets = async (f, d) => {
    const pre = { ...(S.settingsCache.widget_presets || {}) };
    const order = S.settingsCache.widget_registry.filter((w) => w.el.includes(f.dataset.role)).map((w) => w.id);
    pre[f.dataset.role] = { order, visible: order.filter((id) => d[id]) };
    await api('/settings/widget_presets', { method: 'PUT', body: { value: pre } });
    toast(`${f.dataset.role} preset saved; applies at their next page load`); render();
  };
  ACT['test-mail'] = async (el) => { const r = (await api('/admin/notifications/test', { method: 'POST', body: { kind: el.dataset.kind } })).data; toast(r.sent ? 'Test email sent to you' : 'Not sent (check delivery settings)'); };
  ACT.corr = async (el) => { await api(`/corrections/${encodeURIComponent(el.dataset.id)}`, { method: 'POST', body: { approve: !!el.dataset.ok } }); toast(el.dataset.ok ? 'Approved' : 'Rejected'); render(); };
  FORM.upload = async (f) => {
    const fd = new FormData(f);
    const tab = fd.get('tab'); fd.delete('tab');
    const r = (await api(`/uploads/${encodeURIComponent(tab)}`, { method: 'POST', form: fd })).data;
    toast(`Uploaded: ${fmt((r.counts || {}).stored || 0)} rows stored, ${fmt((r.counts || {}).rejected || 0)} rejected`); render();
  };

  // ================================================================ administration (Administrator)
  VIEWS.admin = async () => {
    const t = S.tab.admin;
    const tabList = [['users', 'Users & access'], ['activity', 'User activity'], ['sources', 'Data sources'], ['ai', 'AI budget & prices'], ['delivery', 'Notification delivery'], ['audit', 'Security & audit']];
    let body = '';
    if (t === 'users') {
      const [us, reqs, ps] = await Promise.all([api('/admin/users'), api('/admin/access-requests'), api('/practices')]).then((r) => r.map((x) => x.data));
      S.practiceList = ps;
      body = html`${reqs.length ? card('Access requests (signed in but not invited)', table(['Email', 'Name', 'When', ''], reqs.map((r) => [r.email, r.name, when(r.requested_at), html`${btn('Invite', 'invite', { email: r.email, name: r.name }, 'sm pri')} ${btn('Dismiss', 'req-dismiss', { id: r.request_id }, 'sm')}`]))) : ''}
        <div class="card mt"><div class="hd"><h3>Users</h3>${btn('+ Invite user', 'invite', {}, 'pri sm')}</div>${table(['Name', 'Email', 'Role', 'Practices', 'Status', 'Last sign-in', ''], us.map((u) => [html`<b>${u.name}</b><div class="id">${u.user_id}</div>`, u.email, u.role, u.practices === 'ALL' ? html`<span class="chip c-grey">All practices</span>` : raw((u.practices || []).map((p) => CI.val(prChip(p))).join(' ')), html`<span class="chip ${u.status === 'Active' ? 'c-green' : u.status === 'Invited' ? 'c-amber' : 'c-grey'}">${u.status}</span>`, when(u.last_login_at), html`${btn('Edit', 'user-edit', { id: u.user_id }, 'sm ghost')} ${u.role !== 'Administrator' && u.role !== 'Sales / Business Head' ? btn('Create sheets', 'provision', { id: u.user_id }, 'sm ghost') : ''}`]))}</div>`;
      S.userCache = Object.fromEntries(us.map((u) => [u.user_id, u]));
    }
    if (t === 'activity') {
      const s = (await api('/admin/activity/summary')).data;
      const ev = (await api('/admin/activity/events?' + new URLSearchParams({ category: S.actCat || '', page: String(S.actPage || 1) }))).data;
      body = html`<div class="grid g5 mb">${kpi('Active today', s.active_today, 'distinct users')}${kpi('Weekly active', s.wau, 'last 7 days')}${kpi('Monthly active', s.mau, 'last 30 days')}${kpi('Avg time on screen', `${Math.round(s.avg_screen_ms / 1000)} s`, 'screen views, 30 days', 'grey')}${kpi('Failed sign-ins', s.failed_signins_7d, 'last 7 days', s.failed_signins_7d ? 'red' : 'grey')}</div>
        <div class="grid g2 mb">${card('Daily active users (14 days)', bars(s.per_day.map(([d, n]) => ({ l: d.slice(5), v: n, c: '#2F6BFF', t: String(n) })), Math.max(1, ...s.per_day.map((x) => x[1]))))}${card('Sheet update compliance (this FY week)', Object.keys(s.compliance).length ? bars(Object.entries(s.compliance).map(([p, v]) => ({ l: S.practices[p] || p, v }))) : empty('No active campaigns with sheets.'), s.compliance_overall === null ? '' : html`<span class="muted small">overall ${s.compliance_overall}%</span>`)}</div>
        <div class="grid g2 mb">${card('Most-used screens (30 days)', table(['Screen', 'Views'], s.screens.map(([r, n]) => [r, fmt(n)])))}${card('Users (30 days)', table(['User', 'Role', 'Sessions', 'Minutes'], s.users.map((u) => [u.email, u.role, u.sessions, u.time_min])))}</div>
        <div class="card"><div class="hd"><h3>Activity log</h3><span class="row"><select class="inp" data-change="act-cat">${['', 'Authentication', 'Navigation', 'Campaign', 'Data sheet', 'Analysis', 'Hypothesis', 'Decision', 'Settings', 'Administration', 'Export'].map((c) => opt(c, c || 'All categories', c === (S.actCat || '')))}</select><a class="btn sm" href="/api/v1/admin/activity/export?months=1">⬇ CSV</a></span></div>
        ${table(['Time (UTC)', 'User', 'Role', 'Category', 'Event', 'Campaign', 'Outcome', 'IP'], ev.items.map((e) => [when(e.at), e.email, e.role, e.category, e.event, e.campaign_id || '', e.outcome, e.ip]))}
        <div class="row mt"><span class="muted small">${fmt(ev.total)} events · page ${ev.page}</span><span class="grow"></span>${ev.page > 1 ? btn('‹ Newer', 'act-page', { d: '-1' }, 'sm') : ''}${ev.page * ev.page_size < ev.total ? btn('Older ›', 'act-page', { d: '1' }, 'sm') : ''}</div></div>`;
    }
    if (t === 'sources') {
      const ds = (await api('/admin/data-sources')).data;
      body = html`<div class="card"><div class="hd"><h3>Data sheets</h3>${btn('↻ Sync all now', 'sync-all', {}, 'sm')}</div>${table(['Practice', 'User', 'Sheet', 'Template', 'Status', 'Last sync', 'Rows', 'Rejected'], ds.map((s) => { const c = (s.last_run || {}).counts || {}; return [prChip(s.practice), s.user_name, X.ext(s.sheet_url, 'Open ↗'), s.template_version, html`<span class="chip ${s.status === 'Active' ? 'c-green' : 'c-amber'}">${s.status}</span>`, when(s.last_synced_at), fmt(c.read || 0), c.rejected ? html`<span class="chip c-red">${fmt(c.rejected)}</span>` : '0']; }))}</div>`;
    }
    if (t === 'ai' || t === 'delivery') {
      const all = (await api('/settings')).data;
      S.settingsCache = all;
      if (t === 'ai') {
        body = html`${await costPanel(true)}<div class="mt">${settingForm('ai_budget', all.ai_budget, true, 'Bulk jobs stop at the budget when hard stop is on; you can approve them one by one')}</div>
          <div class="card mb"><div class="hd"><h3>Model prices (USD per million tokens / per audio minute)</h3></div><form data-form="prices"><textarea class="inp mono" name="prices" rows="8" spellcheck="false">${JSON.stringify(all.model_prices, null, 2)}</textarea><div class="right mt"><button class="btn pri" type="submit">Save prices</button></div><div class="err"></div></form></div>
          ${settingForm('retention', all.retention, true, 'Months to keep telemetry, link snapshots and recordings')}`;
      } else body = html`${settingForm('notification_delivery', all.notification_delivery, true, 'Holidays: one ISO date per line (YYYY-MM-DD); a Friday holiday moves the reminder to Thursday')}${btn('Send me a test Friday reminder', 'test-mail', { kind: 'friday' }, 'sm')}`;
    }
    if (t === 'audit') {
      const a = await api(`/admin/audit?page=${S.auditPage || 1}`);
      body = html`<div class="callout info mb">Sign-in is Google OAuth for invited users only. Sessions expire after inactivity and are revoked when a user's role, practices or status change. Every change to data, settings and access is recorded here and cannot be edited.</div>
        ${card('Audit log', html`${table(['Time (UTC)', 'User', 'Action', 'Entity', 'ID'], a.data.map((r) => [when(r.at), r.user_id, r.action, r.entity, r.entity_id]))}<div class="row mt"><span class="muted small">${fmt(a.meta.total)} entries</span><span class="grow"></span>${(S.auditPage || 1) > 1 ? btn('‹ Newer', 'audit-page', { d: '-1' }, 'sm') : ''}${(S.auditPage || 1) * 100 < a.meta.total ? btn('Older ›', 'audit-page', { d: '1' }, 'sm') : ''}</div>`)}`;
    }
    return html`${head('Administration', 'Platform settings: users and access, telemetry, data sources, AI budget, notification delivery and audit.')}${tabs('admin', tabList)}${body}`;
  };
  const userForm = (u = {}) => {
    const ps = S.practiceList || [];
    const all = u.practices === 'ALL';
    const mine = all ? ps.map((p) => p.code) : u.practices || [];
    return html`<form data-form="user-save" data-id="${u.user_id || ''}">
      <div class="grid g2"><label class="fl-lb">Work email<input class="inp" type="email" name="email" value="${u.email || ''}" required maxlength="120" ${u.user_id ? raw('disabled') : ''}></label><label class="fl-lb">Name<input class="inp" name="name" value="${u.name || ''}" maxlength="80"></label>
      <label class="fl-lb">Role<select class="inp" name="role">${ROLES.map((r) => opt(r, r, r === (u.role || 'Sales')))}</select></label><label class="fl-lb">Team<input class="inp" name="team" value="${u.team || ''}" maxlength="60"></label></div>
      <fieldset class="card mt"><legend>Practices <span class="muted small">Sales: exactly one · Marketing: one or more · P2M, Sales / Business Head, Administrator: all</span></legend><div class="grid g3">${ps.map((p) => html`<label class="row"><input type="checkbox" name="pr_${p.code}" value="1" ${mine.includes(p.code) ? raw('checked') : ''}> ${p.name} (${p.code})</label>`)}</div></fieldset>
      <label class="row mt"><input type="checkbox" name="team_lead" value="1" ${u.team_lead ? raw('checked') : ''}> Team lead</label>
      <label class="row"><input type="checkbox" name="sensitive" value="1" ${u.sensitive ? raw('checked') : ''}> Can see sensitive fields (contact emails, deal values)</label>
      ${u.user_id ? html`<label class="fl-lb mt">Status<select class="inp" name="status">${(u.status === 'Invited' ? ['Invited', 'Deactivated'] : ['Active', 'Deactivated']).map((s) => opt(s, s, s === u.status))}</select></label>` : ''}
      <div class="right mt">${btn('Cancel', 'close-modal')} <button class="btn pri" type="submit">${u.user_id ? 'Save' : 'Send invitation'}</button></div><div class="err"></div></form>`;
  };
  ACT.invite = (el) => modal(html`<h3>Invite user</h3><p class="muted small">They sign in with Google using this email. A welcome email is sent and their data sheets are created.</p>${userForm({ email: el.dataset.email || '', name: el.dataset.name || '' })}`);
  ACT['user-edit'] = (el) => modal(html`<h3>Edit user</h3><p class="muted small">Changing role, practices or status signs the user out. Deactivating also removes their access to their data sheets.</p>${userForm(S.userCache[el.dataset.id])}`);
  FORM['user-save'] = async (f, d) => {
    let practices = Object.keys(d).filter((k) => k.startsWith('pr_')).map((k) => k.slice(3));
    if (['P2M', 'Administrator'].includes(d.role) || (d.role === 'Sales / Business Head' && practices.length === (S.practiceList || []).length)) practices = 'ALL';
    const body = { name: d.name || '', role: d.role, practices, team: d.team || '', team_lead: !!d.team_lead, sensitive: !!d.sensitive };
    if (f.dataset.id) { if (d.status && d.status !== S.userCache[f.dataset.id].status) body.status = d.status; await api(`/admin/users/${encodeURIComponent(f.dataset.id)}`, { method: 'PUT', body }); } else { body.email = d.email; await api('/admin/users', { method: 'POST', body }); }
    modal(''); toast(f.dataset.id ? 'User saved' : 'Invitation sent'); render();
  };
  ACT['req-dismiss'] = async (el) => { await api(`/admin/access-requests/${encodeURIComponent(el.dataset.id)}/dismiss`, { method: 'POST' }); render(); };
  ACT.provision = async (el) => { await api(`/admin/data-sources/provision/${encodeURIComponent(el.dataset.id)}`, { method: 'POST' }); toast('Sheet provisioning queued'); };
  ACT['sync-all'] = async () => { await api('/admin/data-sources/sync-all', { method: 'POST' }); toast('Sync of all sheets queued'); };
  ACT['act-page'] = (el) => { S.actPage = Math.max(1, (S.actPage || 1) + Number(el.dataset.d)); return render(); };
  ACT['audit-page'] = (el) => { S.auditPage = Math.max(1, (S.auditPage || 1) + Number(el.dataset.d)); return render(); };
  CHANGE['act-cat'] = (el) => { S.actCat = el.value; S.actPage = 1; return render(); };
  FORM.prices = async (f, d) => {
    let v;
    try { v = JSON.parse(d.prices); } catch (_) { throw new Error('Prices must be valid JSON'); }
    await api('/settings/model_prices', { method: 'PUT', body: { value: v } }); toast('Prices saved'); render();
  };
  void reasonField;
};
