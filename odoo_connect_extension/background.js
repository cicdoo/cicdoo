import {listConnections} from './lib/storage.js';
import {call} from './lib/odoo.js';

const ALARM = 'odoo-poll';
chrome.runtime.onInstalled.addListener(() => chrome.alarms.create(ALARM, {periodInMinutes: 1}));
chrome.runtime.onStartup.addListener(() => chrome.alarms.create(ALARM, {periodInMinutes: 1}));

async function pollOne(conn, state) {
  const members = await call(conn, 'discuss.channel.member', 'search_read', [],
    {domain: [['is_self', '=', true]], fields: ['channel_id', 'message_unread_counter'], limit: 100});
  // many2one comes back as [id, name] (call_kw) or {id, display_name} (JSON-2)
  const channels = members.map((m) => ({
    id: m.channel_id?.id ?? m.channel_id?.[0] ?? m.channel_id,
    name: m.channel_id?.display_name ?? m.channel_id?.[1] ?? 'Discuss',
    message_unread_counter: m.message_unread_counter,
  }));
  const counts = {};
  let total = 0;
  for (const c of channels) {
    counts[c.id] = c.message_unread_counter || 0;
    total += counts[c.id];
    const prev = state[conn.id]?.[c.id] ?? counts[c.id];
    if (counts[c.id] > prev) {
      chrome.notifications.create(`${conn.id}:${c.id}:${Date.now()}`, {
        type: 'basic', iconUrl: 'icons/icon128.png',
        title: `${conn.name} · ${c.name}`,
        message: `${counts[c.id] - prev} new message(s)`,
      });
    }
  }
  state[conn.id] = counts;
  return total;
}

async function poll() {
  const state = (await chrome.storage.session.get('pollState')).pollState || {};
  let total = 0;
  for (const conn of await listConnections()) {
    try { total += await pollOne(conn, state); } catch (e) { /* offline / no access */ }
  }
  await chrome.storage.session.set({pollState: state});
  await chrome.action.setBadgeText({text: total ? String(total) : ''});
}

chrome.alarms.onAlarm.addListener((a) => { if (a.name === ALARM) poll(); });
