// Connections CRUD in chrome.storage.local.
const KEY = 'connections';
const ACTIVE = 'activeConnection';

export async function listConnections() {
  return (await chrome.storage.local.get(KEY))[KEY] || [];
}

export async function saveConnection(conn) {
  const all = await listConnections();
  if (!conn.id) conn.id = crypto.randomUUID();
  const i = all.findIndex((c) => c.id === conn.id);
  if (i >= 0) all[i] = conn; else all.push(conn);
  await chrome.storage.local.set({[KEY]: all});
  return conn;
}

export async function deleteConnection(id) {
  const all = (await listConnections()).filter((c) => c.id !== id);
  await chrome.storage.local.set({[KEY]: all});
  if ((await getActiveId()) === id) await setActiveId(all[0] ? all[0].id : null);
}

export async function getActiveId() {
  return (await chrome.storage.local.get(ACTIVE))[ACTIVE] || null;
}

export async function setActiveId(id) {
  await chrome.storage.local.set({[ACTIVE]: id});
}

export async function getActive() {
  const all = await listConnections();
  const id = await getActiveId();
  return all.find((c) => c.id === id) || all[0] || null;
}
