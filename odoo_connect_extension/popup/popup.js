import {listConnections, getActive, setActiveId} from '../lib/storage.js';
import {call, m2oId, m2oName} from '../lib/odoo.js';
import {createCombo} from '../lib/combo.js';
import {listConversations, loadMessages, sendMessage, myPartnerId} from '../lib/discuss.js';

const view = document.getElementById('view');
const errBox = document.getElementById('error');
let conn = null, tab = 'projects', userId = null, partnerId = null, chatTab = 'channels';
const filters = {stage: null, project: null}; // {id, name} or null

const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const strip = (h) => { const d = new DOMParser().parseFromString(h || '', 'text/html'); return d.body.textContent.trim(); };
const initials = (n) => (String(n || '?').replace(/[^\p{L}\p{N} ]/gu, '').trim().split(/\s+/).slice(0, 2).map((w) => w[0]).join('') || '?').toUpperCase();
const when = (dt) => {
  if (!dt) return '';
  const d = new Date(dt.replace(' ', 'T') + 'Z');
  if (isNaN(d)) return '';
  return d.toDateString() === new Date().toDateString() ? d.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'}) : d.toLocaleDateString([], {month: 'short', day: 'numeric'});
};
const avatar = (name, partner) => `<span class="avatar">${esc(initials(name))}${partner ? `<img alt="" src="${esc(conn.url.replace(/\/+$/, ''))}/web/image/res.partner/${partner}/avatar_128" onerror="this.remove()">` : ''}</span>`;
const empty = (msg) => `<div class="empty"><svg viewBox="0 0 24 24" width="40" height="40" fill="none" stroke="currentColor" stroke-width="1.5"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18"/></svg><div>${esc(msg)}</div></div>`;

function showError(e) { errBox.hidden = !e; errBox.textContent = e ? (e.message || String(e)) : ''; }

async function init() {
  const all = await listConnections();
  const sel = document.getElementById('conn');
  conn = await getActive();
  sel.innerHTML = all.map((c) => `<option value="${esc(c.id)}" ${conn && c.id === conn.id ? 'selected' : ''}>${esc(c.name)}${c.db ? ' · ' + esc(c.db) : ''}</option>`).join('');
  sel.onchange = async () => { await setActiveId(sel.value); location.reload(); };
  document.getElementById('opts').onclick = (e) => { e.preventDefault(); chrome.runtime.openOptionsPage(); };
  document.querySelectorAll('nav button').forEach((b) => b.onclick = () => {
    document.querySelectorAll('nav button').forEach((x) => x.classList.toggle('active', x === b));
    tab = b.dataset.tab; render();
  });
  if (!conn) { view.innerHTML = empty('No connection yet. Open Settings (gear icon) to add one.'); return; }
  try {
    const me = await call(conn, 'res.users', 'search_read', [], {domain: [['login', '=', conn.login]], fields: ['id', 'partner_id'], limit: 1});
    userId = me[0]?.id;
    partnerId = m2oId(me[0]?.partner_id);
  } catch (e) { showError(e); }
  render();
}

async function render() {
  showError(null);
  view.innerHTML = '<div class="skel"></div><div class="skel"></div><div class="skel"></div>';
  try {
    await ({projects, tasks, discuss}[tab])();
  } catch (e) { view.innerHTML = empty('Could not load data.'); showError(e); }
}

async function projects() {
  const ps = await call(conn, 'project.project', 'search_read', [], {domain: [], fields: ['name', 'task_count'], limit: 80});
  view.innerHTML = ps.map((p) => `<div class="row"><span class="grow t">${esc(p.name)}</span><span class="badge ${p.task_count ? '' : 'zero'}" title="Tasks">${p.task_count ?? 0}</span></div>`).join('') || empty('No projects.');
}

async function tasks() {
  const domain = [['state', 'not in', ['1_done', '1_canceled']]];
  if (userId) domain.push(['user_ids', 'in', [userId]]);
  if (filters.stage) domain.push(['stage_id', '=', filters.stage.id]);
  if (filters.project) domain.push(['project_id', '=', filters.project.id]);
  const ts = await call(conn, 'project.task', 'search_read', [], {domain, fields: ['name', 'project_id', 'stage_id', 'priority'], limit: 50, order: 'priority desc, id desc'});
  view.innerHTML = `<details class="quick"><summary>+ New task</summary><form class="add" id="nt" style="margin-top:6px"><input name="name" placeholder="Task name…" required>
    <div class="field" data-slot="project"></div><div class="field" data-slot="users"></div><div class="field" data-slot="tags"></div><button>Add</button></form></details>
    <div class="filters"><div data-slot="fs"></div><div data-slot="fp"></div></div>` +
    (ts.map((t) => `<div class="row"><span class="star ${t.priority === '1' ? 'on' : ''}">${t.priority === '1' ? '★' : '☆'}</span><span class="grow"><span class="t">${esc(t.name)}</span>
      ${m2oName(t.project_id) ? `<span class="chip">${esc(m2oName(t.project_id))}</span>` : '<span class="chip">Private</span>'}</span>
      <div class="stage-slot" data-task="${t.id}"></div></div>`).join('') || empty('No tasks.'));
  const mount = (slot, combo) => view.querySelector(`[data-slot="${slot}"]`).append(combo.el);

  // Filters
  mount('fs', createCombo({conn, model: 'project.task.type', placeholder: 'All stages', allowClear: true, value: filters.stage,
    domain: filters.project ? [['project_ids', 'in', [filters.project.id]]] : [],
    onChange: (id, rec) => { filters.stage = id ? rec : null; render(); }}));
  mount('fp', createCombo({conn, model: 'project.project', placeholder: 'All projects', allowClear: true, value: filters.project,
    onChange: (id, rec) => { filters.project = id ? rec : null; render(); }}));

  // Quick add
  const projectCombo = createCombo({conn, model: 'project.project', placeholder: 'No project (private)', allowClear: true});
  const usersCombo = createCombo({conn, model: 'res.users', multiple: true, placeholder: 'Assignees…', domain: [['share', '=', false]]});
  const tagsCombo = createCombo({conn, model: 'project.tags', multiple: true, placeholder: 'Tags…'});
  mount('project', projectCombo); mount('users', usersCombo); mount('tags', tagsCombo);
  if (userId) {
    call(conn, 'res.users', 'read', [[userId], ['name']]).then((r) => {
      if (r[0] && !usersCombo.getValue().length) usersCombo.setValue([{id: userId, name: r[0].name}]);
    }).catch(() => usersCombo.setValue([{id: userId, name: 'Me'}]));
  }
  view.querySelector('#nt').onsubmit = async (ev) => {
    ev.preventDefault();
    const f = ev.target, btn = f.querySelector('button[type=submit], button:not([type])');
    if (btn.disabled) return;
    btn.disabled = true;
    try {
      const vals = {name: f.name.value.trim()};
      if (!vals.name) throw new Error('Task name is required');
      const pid = projectCombo.getValue();
      if (pid) vals.project_id = pid;
      const uids = usersCombo.getValue();
      if (uids.length) vals.user_ids = [[6, 0, uids]];
      const tids = tagsCombo.getValue();
      if (tids.length) vals.tag_ids = [[6, 0, tids]];
      await call(conn, 'project.task', 'create', [[vals]]);
      render();
    } catch (e) { showError(e); btn.disabled = false; }
  };

  // Per-task stage
  ts.forEach((t) => {
    const slot = view.querySelector(`.stage-slot[data-task="${t.id}"]`);
    const cur = m2oId(t.stage_id) ? {id: m2oId(t.stage_id), name: m2oName(t.stage_id)} : null;
    let prev = cur;
    const c = createCombo({conn, model: 'project.task.type', placeholder: 'Stage', allowClear: true, value: cur,
      domain: m2oId(t.project_id) ? [['project_ids', 'in', [m2oId(t.project_id)]]] : [],
      onChange: async (id, rec) => {
        try {
          await call(conn, 'project.task', 'write', [[t.id], {stage_id: id || false}]);
          prev = id ? rec : null;
        } catch (e) { showError(e); c.setValue(prev); }
      }});
    c.el.classList.add('compact');
    slot.append(c.el);
  });
}

async function discuss() {
  const convs = await listConversations(conn);
  const groups = {channels: convs.filter((c) => !c.isChat), chats: convs.filter((c) => c.isChat)};
  const sum = (a) => a.reduce((n, c) => n + c.unread, 0);
  const tabBtn = (k, label) => `<button data-sub="${k}" class="${chatTab === k ? 'active' : ''}">${label}${sum(groups[k]) ? `<span class="badge">${sum(groups[k])}</span>` : ''}</button>`;
  const list = groups[chatTab];
  view.innerHTML = `<div class="subtabs">${tabBtn('channels', 'Channels')}${tabBtn('chats', 'Chats')}</div>` +
    (list.map((c) => `<div class="row click" data-ch="${c.id}">${c.isChat ? avatar(c.title, c.avatarPartner) : `<span class="avatar">#</span>`}
      <span class="grow"><div class="t">${esc(c.title)}</div><small class="muted">${esc(when(c.last))}</small></span>
      ${c.unread ? `<span class="badge hot">${c.unread}</span>` : ''}</div>`).join('') || empty(chatTab === 'chats' ? 'No chats yet.' : 'No channels.'));
  view.querySelectorAll('[data-sub]').forEach((b) => b.onclick = () => { chatTab = b.dataset.sub; discuss(); });
  view.querySelectorAll('[data-ch]').forEach((r) => r.onclick = () => openChannel(convs.find((c) => c.id === Number(r.dataset.ch))));
}

async function openChannel(c) {
  showError(null);
  try {
    const msgs = await loadMessages(conn, c.id);
    view.innerHTML = `<div class="chat"><div class="top"><a href="#" id="back">←</a><b>${esc(c.title)}</b></div>
      <div class="bubbles" id="bub">${msgs.map((m) => `<div class="bubble ${m.authorId && m.authorId === partnerId ? 'mine' : ''}"><small>${esc(m.author)} · ${esc(when(m.date))}</small>${esc(strip(m.body))}${m.attachments.map((a) => `<span class="att">📎 ${esc(a)}</span>`).join('')}</div>`).join('') || empty('No messages yet.')}</div>
      <form class="composer" id="post"><textarea name="body" placeholder="Message… (Enter to send)" required></textarea><button class="primary">Send</button></form></div>`;
    const bub = view.querySelector('#bub');
    bub.scrollTop = bub.scrollHeight;
    view.querySelector('#back').onclick = (e) => { e.preventDefault(); render(); };
    const form = view.querySelector('#post'), ta = form.body;
    ta.onkeydown = (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); } };
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      const body = ta.value.trim();
      const btn = form.querySelector('button');
      if (!body || btn.disabled) return;
      btn.disabled = true;
      try { await sendMessage(conn, c.id, body); openChannel(c); }
      catch (e) { showError(e); btn.disabled = false; }
    };
    ta.focus();
  } catch (e) { showError(e); }
}

init();
