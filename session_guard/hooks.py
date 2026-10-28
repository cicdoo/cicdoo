import glob
import logging
import os
import re

from odoo.http import STORED_SESSION_BYTES, get_session_max_inactivity, root

_logger = logging.getLogger(__name__)

_SID_RE = re.compile(r'^[A-Za-z0-9_-]{%s,}$' % STORED_SESSION_BYTES)


def post_init_hook(env):
    """Create one ``legacy`` binding for every existing logged-in session
    file. Session files are left untouched and no sid is logged."""
    store = root.session_store
    inactivity = get_session_max_inactivity(env)
    created = 0
    for path in glob.iglob(os.path.join(store.path, '*', '*')):
        sid = os.path.basename(path)
        if not _SID_RE.match(sid):
            continue
        try:
            session = store.get(sid)
        except Exception:  # unreadable file: not our business
            continue
        if not session.get('uid') or session.get('_trace_disable'):
            continue
        if session.get('db') != env.cr.dbname:
            continue
        env.cr.execute("""
            INSERT INTO session_guard_binding
                   (session_identifier, user_id, state, established_at, last_seen,
                    expire_at, create_date, write_date)
            SELECT %s, u.id, 'legacy', now() at time zone 'utc', now() at time zone 'utc',
                   (now() at time zone 'utc') + %s * interval '1 second',
                   now() at time zone 'utc', now() at time zone 'utc'
              FROM res_users u WHERE u.id = %s
            ON CONFLICT (session_identifier) DO NOTHING
        """, (sid[:STORED_SESSION_BYTES], inactivity, session['uid']))
        created += env.cr.rowcount
    _logger.info("session_guard: %d legacy binding(s) created", created)
