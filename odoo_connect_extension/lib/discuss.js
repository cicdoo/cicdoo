// Shared Discuss helpers (popup + background).
import {call, m2oId, m2oName} from './odoo.js';

const CHAT_TYPES = ['chat', 'group'];

// Returns [{id, type, title, unread, last, partnerIds}] sorted by last activity.
export async function listConversations(conn) {
  const members = await call(conn, 'discuss.channel.member', 'search_read', [],
    {domain: [['is_self', '=', true]], fields: ['channel_id', 'message_unread_counter', 'partner_id'], limit: 100});
  const unread = {};
  const selfPid = m2oId(members[0]?.partner_id);
  for (const m of members) unread[m2oId(m.channel_id)] = m.message_unread_counter || 0;
  const ids = Object.keys(unread).map(Number).filter(Boolean);
  if (!ids.length) return [];
  const chans = await call(conn, 'discuss.channel', 'search_read', [],
    {domain: [['id', 'in', ids]], fields: ['channel_type', 'name', 'display_name', 'last_interest_dt'], limit: 100});
  const chatIds = chans.filter((c) => CHAT_TYPES.includes(c.channel_type)).map((c) => c.id);
  const others = {};
  if (chatIds.length) {
    const ms = await call(conn, 'discuss.channel.member', 'search_read', [],
      {domain: [['channel_id', 'in', chatIds]], fields: ['channel_id', 'partner_id', 'guest_id'], limit: 500});
    for (const m of ms) {
      const cid = m2oId(m.channel_id);
      const pid = m2oId(m.partner_id);
      if (pid && pid === selfPid) continue; // is_self only supports 'in', so filter here
      (others[cid] ||= []).push({pid, name: m2oName(m.partner_id) || m2oName(m.guest_id) || ''});
    }
  }
  const out = chans.map((c) => {
    const o = others[c.id] || [];
    const isChat = CHAT_TYPES.includes(c.channel_type);
    const otherNames = o.map((x) => x.name).filter(Boolean).join(', ');
    // 1:1 chats get an auto name that includes self, so prefer the other member(s)
    const title = (c.channel_type === 'chat' && otherNames) || c.name || (isChat && otherNames) || c.display_name || 'Conversation';
    return {
      id: c.id, type: c.channel_type, isChat, title, unread: unread[c.id] || 0,
      last: c.last_interest_dt || '', avatarPartner: c.channel_type === 'chat' ? (o[0]?.pid || null) : null,
    };
  });
  out.sort((a, b) => b.last.localeCompare(a.last));
  return out;
}

export async function loadMessages(conn, channelId, limit = 40) {
  const msgs = await call(conn, 'mail.message', 'search_read', [], {
    domain: [['model', '=', 'discuss.channel'], ['res_id', '=', channelId], ['message_type', 'in', ['comment', 'email', 'email_outgoing']]],
    fields: ['body', 'author_id', 'date', 'attachment_ids', 'message_type'], limit, order: 'id desc'});
  const attIds = [...new Set(msgs.flatMap((m) => (m.attachment_ids || []).map((a) => m2oId(a))))].filter(Boolean);
  let names = {};
  if (attIds.length) {
    const atts = await call(conn, 'ir.attachment', 'search_read', [], {domain: [['id', 'in', attIds]], fields: ['name'], limit: 200});
    names = Object.fromEntries(atts.map((a) => [a.id, a.name]));
  }
  return msgs.reverse().map((m) => ({
    id: m.id, body: m.body, date: m.date, authorId: m2oId(m.author_id), author: m2oName(m.author_id),
    attachments: (m.attachment_ids || []).map((a) => names[m2oId(a)]).filter(Boolean),
  }));
}

export async function sendMessage(conn, channelId, body) {
  return call(conn, 'discuss.channel', 'message_post', [[channelId]],
    {body, message_type: 'comment', subtype_xmlid: 'mail.mt_comment'});
}

export async function myPartnerId(conn) {
  const r = await call(conn, 'res.users', 'search_read', [], {domain: [['login', '=', conn.login]], fields: ['partner_id'], limit: 1});
  return m2oId(r[0]?.partner_id);
}
