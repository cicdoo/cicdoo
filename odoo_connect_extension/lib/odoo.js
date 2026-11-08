// Odoo API client: JSON-2 first, /web/dataset/call_kw fallback.
const TIMEOUT_MS = 20000;

export class OdooError extends Error {
  constructor(message, status) { super(message); this.status = status; }
}

export function baseUrl(conn) { return conn.url.replace(/\/+$/, ''); }

async function post(url, body, headers) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), TIMEOUT_MS);
  try {
    return await fetch(url, {
      method: 'POST', signal: ctl.signal,
      headers: {'Content-Type': 'application/json', ...headers},
      body: JSON.stringify(body),
    });
  } catch (e) {
    throw new OdooError(e.name === 'AbortError' ? 'Request timed out' : `Network error: ${e.message}`);
  } finally {
    clearTimeout(timer);
  }
}

async function errorFrom(resp) {
  let msg = `HTTP ${resp.status}`;
  try {
    const j = await resp.json();
    msg = j.message || (j.error && (j.error.data?.message || j.error.message)) || msg;
  } catch (_) { /* not json */ }
  return new OdooError(msg, resp.status);
}

// kwargs may contain positional args as `args` for call_kw fallback.
const ID_METHODS = new Set(['write', 'read', 'message_post']);
function checkIds(method, args) {
  if (!ID_METHODS.has(method) || !Array.isArray(args[0])) return;
  if (!args[0].length || args[0].some((i) => !i)) throw new OdooError('Invalid record id');
}

export async function call(conn, model, method, args = [], kwargs = {}) {
  checkIds(method, args);
  const base = baseUrl(conn);
  if (conn.useJson2 !== false) {
    const headers = {Authorization: `bearer ${conn.apiKey}`};
    if (conn.db) headers['X-Odoo-Database'] = conn.db;
    // JSON-2 takes named params only: map positional args for common methods.
    const body = {...kwargs, ...positionalToNamed(method, args)};
    const resp = await post(`${base}/json/2/${model}/${method}`, body, headers);
    if (resp.ok) return resp.json();
    if (resp.status !== 404) throw await errorFrom(resp);
  }
  return callKw(conn, model, method, args, kwargs);
}

// Fallback: uses the browser session cookie (user must be logged in).
export async function callKw(conn, model, method, args = [], kwargs = {}) {
  const resp = await post(`${baseUrl(conn)}/web/dataset/call_kw/${model}/${method}`,
    {jsonrpc: '2.0', method: 'call', params: {model, method, args, kwargs}}, {});
  if (!resp.ok) throw await errorFrom(resp);
  const j = await resp.json();
  if (j.error) throw new OdooError(j.error.data?.message || j.error.message);
  return j.result;
}

const POSITIONAL = {
  search_read: [], read: ['ids', 'fields'], create: ['vals_list'], write: ['ids', 'vals'],
  search_count: ['domain'], message_post: ['ids'], read_group: [],
};
function positionalToNamed(method, args) {
  const names = POSITIONAL[method];
  const out = {};
  if (!names) return out;
  names.forEach((n, i) => { if (i < args.length) out[n] = args[i]; });
  return out;
}

export async function versionInfo(conn) {
  const resp = await post(`${baseUrl(conn)}/web/webclient/version_info`,
    {jsonrpc: '2.0', method: 'call', params: {}}, {});
  if (!resp.ok) throw await errorFrom(resp);
  return (await resp.json()).result;
}

export async function listDatabases(url) {
  const resp = await post(`${url.replace(/\/+$/, '')}/web/database/list`,
    {jsonrpc: '2.0', method: 'call', params: {}}, {});
  if (!resp.ok) throw new OdooError('Database listing is disabled on this server', resp.status);
  const j = await resp.json();
  if (j.error) throw new OdooError('Database listing is disabled on this server');
  return j.result;
}

export async function whoami(conn) {
  const r = await call(conn, 'res.users', 'search_read', [],
    {domain: [['login', '=', conn.login]], fields: ['id', 'name'], limit: 1});
  if (!r.length) throw new OdooError('User not found for this login');
  return r[0];
}

export function hostPattern(url) {
  const u = new URL(url);
  return `${u.protocol}//${u.host}/*`;
}

export const m2oId = (v) => (v && typeof v === 'object') ? (Array.isArray(v) ? v[0] : v.id) : (v || null);
export const m2oName = (v) => (v && typeof v === 'object') ? (Array.isArray(v) ? v[1] : v.display_name) : '';
