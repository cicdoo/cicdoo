import {listConnections, saveConnection, deleteConnection, setActiveId} from '../lib/storage.js';
import {versionInfo, listDatabases, whoami, hostPattern} from '../lib/odoo.js';

const f = document.getElementById('f');
const status = (t, ok) => { const s = document.getElementById('status'); s.textContent = t; s.className = ok ? 'ok' : 'ko'; };
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const read = () => ({id: f.id.value || undefined, name: f.name.value, url: f.url.value.trim(), db: f.db.value.trim(), login: f.login.value.trim(), apiKey: f.apiKey.value.trim()});

async function ensureHost(url) {
  const ok = await chrome.permissions.request({origins: [hostPattern(url)]});
  if (!ok) throw new Error('Host permission denied');
}

async function refresh() {
  const all = await listConnections();
  const ul = document.getElementById('list');
  ul.innerHTML = all.map((c) => `<li class="conn"><span class="dot"></span><span class="grow">${esc(c.name)}<small>${esc(c.url)} · ${esc(c.db || '?')}</small></span>
    <button data-edit="${esc(c.id)}">Edit</button> <button data-use="${esc(c.id)}">Use</button> <button data-del="${esc(c.id)}">Delete</button></li>`).join('');
  ul.querySelectorAll('[data-edit]').forEach((b) => b.onclick = () => {
    const c = all.find((x) => x.id === b.dataset.edit);
    for (const k of ['id', 'name', 'url', 'db', 'login', 'apiKey']) f[k].value = c[k] || '';
  });
  ul.querySelectorAll('[data-use]').forEach((b) => b.onclick = () => setActiveId(b.dataset.use));
  ul.querySelectorAll('[data-del]').forEach((b) => b.onclick = async () => { await deleteConnection(b.dataset.del); refresh(); });
}

document.getElementById('detect').onclick = async () => {
  try {
    await ensureHost(f.url.value);
    const dbs = await listDatabases(f.url.value);
    document.getElementById('dbs').innerHTML = dbs.map((d) => `<option value="${esc(d)}">`).join('');
    if (dbs.length === 1) f.db.value = dbs[0];
    status(`${dbs.length} database(s) found`, true);
  } catch (e) { status(`${e.message} — type the database name manually.`, false); }
};

document.getElementById('test').onclick = async () => {
  try {
    const c = read();
    await ensureHost(c.url);
    const v = await versionInfo(c);
    const me = await whoami(c);
    status(`OK: Odoo ${v.server_version}, user ${me.name}`, true);
  } catch (e) { status(e.message, false); }
};

f.onsubmit = async (ev) => {
  ev.preventDefault();
  try {
    const c = read();
    await ensureHost(c.url);
    const saved = await saveConnection(c);
    if (!c.id) await setActiveId(saved.id);
    f.reset(); f.id.value = '';
    status('Saved', true); refresh();
  } catch (e) { status(e.message, false); }
};
refresh();
