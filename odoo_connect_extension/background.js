import {listConnections} from './lib/storage.js';
import {listConversations, loadMessages} from './lib/discuss.js';

const ALARM = 'odoo-poll';
chrome.runtime.onInstalled.addListener(() => chrome.alarms.create(ALARM, {periodInMinutes: 1}));
chrome.runtime.onStartup.addListener(() => chrome.alarms.create(ALARM, {periodInMinutes: 1}));

const strip = (h) => (h || '').replace(/<[^>]*>/g, ' ').replace(/&nbsp;/g, ' ').replace(/\s+/g, ' ').trim();

async function pollOne(conn, state) {
  const convs = await listConversations(conn);
  const counts = {};
  let total = 0;
  for (const c of convs) {
    counts[c.id] = c.unread;
    total += c.unread;
    const prev = state[conn.id]?.[c.id] ?? c.unread;
    if (c.unread > prev) {
      let message = `${c.unread - prev} new message(s)`;
      if (c.isChat) {
        try {
          const last = (await loadMessages(conn, c.id, 1))[0];
          if (last) message = `${last.author ? last.author + ': ' : ''}${strip(last.body).slice(0, 120)}`;
        } catch (e) { /* keep generic text */ }
      }
      chrome.notifications.create(`${conn.id}:${c.id}:${Date.now()}`, {
        type: 'basic', iconUrl: 'icons/icon128.png',
        title: c.isChat ? `${conn.name} · ${c.title}` : `${conn.name} · #${c.title}`,
        message,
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
