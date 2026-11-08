import {listConnections, getActive, setActiveId} from '../lib/storage.js';
import {call} from '../lib/odoo.js';

const view = document.getElementById('view');
const errBox = document.getElementById('error');
let conn = null, tab = 'projects', userId = null;

const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const strip = (h) => { const d = new DOMParser().parseFromString(h || '', 'text/html'); return d.body.textContent; };

function showError(e) { errBox.hidden = !e; errBox.textContent = e ? (e.message || String(e)) : ''; }

async function init() {
  const all = await listConnections();
  const sel = document.getElementById('conn');
  conn = await getActive();
  sel.innerHTML = all.map((c) => `<option value="${esc(c.id)}" ${conn && c.id === conn.id ? 'selected' : ''}>${esc(c.name)}</option>`).join('');
  sel.onchange = async () => { await setActiveId(sel.value); location.reload(); };
  document.getElementById('opts').onclick = (e) => { e.preventDefault(); chrome.runtime.openOptionsPage(); };
  document.querySelectorAll('nav button').forEach((b) => b.onclick = () => {
    document.querySelectorAll('nav button').forEach((x) => x.classList.toggle('active', x === b));
    tab = b.dataset.tab; render();
  });
  if (!conn) { view.innerHTML = '<p class="muted">No connection yet. Open Settings to add one.</p>'; return; }
  try {
    const me = await call(conn, 'res.users', 'search_read', [], {domain: [['login', '=', conn.login]], fields: ['id'], limit: 1});
    userId = me[0]?.id;
  } catch (e) { showError(e); }
  render();
}

async function render() {
  showError(null);
  view.textContent = 'Loading…';
  try {
    await ({projects, tasks, discuss}[tab])();
  } catch (e) { view.textContent = ''; showError(e); }
}

async function projects() {
  const ps = await call(conn, 'project.project', 'search_read', [], {domain: [], fields: ['name', 'task_count'], limit: 80});
  view.innerHTML = ps.map((p) => `<div class="row"><span class="grow">${esc(p.name)}</span><span class="badge">${p.task_count ?? 0}</span></div>`).join('') || '<p class="muted">No projects.</p>';
}

async function tasks() {
  const [ts, stages, ps] = await Promise.all([
    call(conn, 'project.task', 'search_read', [], {domain: [['user_ids', 'in', [userId]], ['state', 'not in', ['1_done', '1_canceled']]], fields: ['name', 'project_id', 'stage_id'], limit: 50, order: 'priority desc, id desc'}),
    call(conn, 'project.task.type', 'search_read', [], {domain: [], fields: ['name'], limit: 50}),
    call(conn, 'project.project', 'search_read', [], {domain: [], fields: ['name'], limit: 80}),
  ]);
  view.innerHTML = `<form id="nt"><input name="name" placeholder="New task…" required>
    <select name="project">${ps.map((p) => `<option value="${p.id}">${esc(p.name)}</option>`).join('')}</select><button>Add</button></form>` +
    ts.map((t) => `<div class="row"><span class="grow">${esc(t.name)}<br><small class="muted">${esc(t.project_id?.[1] || t.project_id?.display_name || '')}</small></span>
      <select data-task="${t.id}">${stages.map((s) => `<option value="${s.id}" ${s.id === (t.stage_id?.id ?? t.stage_id?.[0] ?? t.stage_id) ? 'selected' : ''}>${esc(s.name)}</option>`).join('')}</select></div>`).join('');
  view.querySelector('#nt').onsubmit = async (ev) => {
    ev.preventDefault();
    const f = ev.target;
    try {
      await call(conn, 'project.task', 'create', [[{name: f.name.value, project_id: Number(f.project.value), user_ids: [[4, userId]]}]]);
      render();
    } catch (e) { showError(e); }
  };
  view.querySelectorAll('select[data-task]').forEach((s) => s.onchange = async () => {
    try { await call(conn, 'project.task', 'write', [[Number(s.dataset.task)], {stage_id: Number(s.value)}]); } catch (e) { showError(e); }
  });
}

async function discuss() {
  const members = await call(conn, 'discuss.channel.member', 'search_read', [], {domain: [['is_self', '=', true]], fields: ['channel_id', 'message_unread_counter'], limit: 50});
  const chs = members.map((m) => ({
    id: m.channel_id?.id ?? m.channel_id?.[0] ?? m.channel_id,
    name: m.channel_id?.display_name ?? m.channel_id?.[1] ?? 'Channel',
    message_unread_counter: m.message_unread_counter,
  }));
  view.innerHTML = chs.map((c) => `<div class="row" data-ch="${c.id}" style="cursor:pointer"><span class="grow">${esc(c.name)}</span>${c.message_unread_counter ? `<span class="badge">${c.message_unread_counter}</span>` : ''}</div>`).join('') || '<p class="muted">No channels.</p>';
  view.querySelectorAll('[data-ch]').forEach((r) => r.onclick = () => openChannel(Number(r.dataset.ch)));
}

async function openChannel(id) {
  const msgs = await call(conn, 'mail.message', 'search_read', [], {domain: [['model', '=', 'discuss.channel'], ['res_id', '=', id]], fields: ['body', 'author_id', 'date'], limit: 30, order: 'id desc'});
  view.innerHTML = `<a href="#" id="back">← Channels</a>` +
    msgs.reverse().map((m) => `<div class="msg"><small>${esc(m.author_id?.[1] || m.author_id?.display_name || '')} · ${esc(m.date)}</small><br>${esc(strip(m.body))}</div>`).join('') +
    `<form id="post"><input name="body" placeholder="Message…" required><button>Send</button></form>`;
  view.querySelector('#back').onclick = (e) => { e.preventDefault(); render(); };
  view.querySelector('#post').onsubmit = async (ev) => {
    ev.preventDefault();
    try {
      await call(conn, 'discuss.channel', 'message_post', [[id]], {body: ev.target.body.value, message_type: 'comment', subtype_xmlid: 'mail.mt_comment'});
      openChannel(id);
    } catch (e) { showError(e); }
  };
}

init();
