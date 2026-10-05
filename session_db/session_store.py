import hashlib
import json
import logging
import threading
import time

import psycopg2

from odoo import sql_db
import importlib
http_session = importlib.import_module("odoo.http.session")
SessionStore = http_session.SessionStore
STORED_SESSION_BYTES = http_session.STORED_SESSION_BYTES
_session_identifier_re = http_session._session_identifier_re
from odoo.modules.db import list_dbs
from odoo.tools import config

_logger = logging.getLogger(__name__)

REFRESH_INTERVAL = 60  # seconds between write_date refreshes of unchanged sessions

_lock = threading.Lock()
_dbname = None   # resolved database name
_resolved = False
_original = {}


def _hash(sid):
    return hashlib.sha256(sid.encode()).hexdigest()


def _get_dbname():
    """ The database holding the sessions, or None to keep the file store. """
    global _dbname, _resolved
    if _resolved:
        return _dbname
    with _lock:
        if _resolved:
            return _dbname
        names = config['db_name']
        if isinstance(names, str):
            names = [n.strip() for n in names.split(',') if n.strip()]
        if not names:
            names = list_dbs(force=True)
        if len(names) != 1:
            _logger.warning("session_db: %d candidate databases (%s), keeping the file session store",
                            len(names), names)
            _dbname = None
        else:
            _dbname = names[0]
            _ensure_table(_dbname)
        _resolved = True
        return _dbname


def _ensure_table(dbname):
    cnx = sql_db.db_connect(dbname)
    with cnx.cursor() as cr:
        cr._cnx.autocommit = True
        cr.execute("""
            CREATE TABLE IF NOT EXISTS http_session (
                sid_hash char(64) PRIMARY KEY,
                sid_prefix char(42) NOT NULL,
                data jsonb NOT NULL,
                write_date timestamptz NOT NULL DEFAULT now()
            )""")
        cr.execute("CREATE INDEX IF NOT EXISTS http_session_sid_prefix_idx ON http_session (sid_prefix)")
        cr.execute("CREATE INDEX IF NOT EXISTS http_session_write_date_idx ON http_session (write_date)")


def _execute(query, params=()):
    """ Run a statement outside any request transaction.
    Returns the fetched rows, or None when the store is unavailable. """
    dbname = _get_dbname()
    if dbname is None:
        return None
    with sql_db.db_connect(dbname).cursor() as cr:
        cr._cnx.autocommit = True
        cr.execute(query, params)
        return cr.fetchall() if cr.description else []


def _db_get(self, sid, *, keep_sid=False):
    if not self.is_valid_session_id(sid):
        return self.new()
    try:
        rows = _execute("SELECT data FROM http_session WHERE sid_hash = %s", (_hash(sid),))
    except psycopg2.Error:
        _logger.exception("session_db: could not read session")
        return self.new()
    if rows is None:
        return _original['get'](self, sid, keep_sid=keep_sid)
    if rows:
        data = rows[0][0]
        if not isinstance(data, dict):
            data = {}
        return self.session_cls(data, sid, new=False)
    return self.session_cls({}, sid, new=False) if keep_sid else self.new()


def _db_save(self, session):
    if _get_dbname() is None:
        return _original['save'](self, session)
    try:
        _execute("""
            INSERT INTO http_session (sid_hash, sid_prefix, data, write_date)
                 VALUES (%s, %s, %s::jsonb, now())
            ON CONFLICT (sid_hash) DO UPDATE
                    SET data = EXCLUDED.data, write_date = now()
                  WHERE http_session.data IS DISTINCT FROM EXCLUDED.data
                     OR http_session.write_date < now() - make_interval(secs => %s)
        """, (_hash(session.sid), session.sid[:STORED_SESSION_BYTES],
              json.dumps(dict(session)), REFRESH_INTERVAL))
    except (psycopg2.Error, ValueError, TypeError):
        _logger.exception("session_db: could not save session")


def _db_delete(self, session):
    if _get_dbname() is None:
        return _original['delete'](self, session)
    if not self.is_valid_session_id(session.sid):
        raise ValueError(f'Invalid session id {session.sid!r}')
    try:
        _execute("DELETE FROM http_session WHERE sid_hash = %s", (_hash(session.sid),))
    except psycopg2.Error:
        _logger.exception("session_db: could not delete session")


def _db_vacuum(self, max_lifetime=http_session.SESSION_LIFETIME):
    if _get_dbname() is None:
        return _original['vacuum'](self, max_lifetime)
    _execute("DELETE FROM http_session WHERE write_date < now() - make_interval(secs => %s)",
             (max_lifetime,))
    # also drop leftovers of the former file store
    _original['vacuum'](self, max_lifetime)


def _db_get_missing(self, identifiers):
    identifiers = set(identifiers)
    if _get_dbname() is None:
        return _original['get_missing_session_identifiers'](self, identifiers)
    valid = [i for i in identifiers if _session_identifier_re.match(i)]
    found = set()
    if valid:
        try:
            rows = _execute("SELECT DISTINCT sid_prefix FROM http_session WHERE sid_prefix = ANY(%s)",
                            (valid,))
        except psycopg2.Error:
            _logger.exception("session_db: could not check sessions")
            return set()  # do not revoke devices because of a database hiccup
        found = {r[0] for r in rows}
    return identifiers - found


def _db_delete_from_identifiers(self, identifiers):
    if _get_dbname() is None:
        return _original['delete_from_identifiers'](self, identifiers)
    valid = [i for i in set(identifiers) if _session_identifier_re.match(i)]
    if valid:
        try:
            _execute("DELETE FROM http_session WHERE sid_prefix = ANY(%s)", (valid,))
        except psycopg2.Error:
            _logger.exception("session_db: could not delete sessions")


def apply_patch():
    if _original:
        return
    for name, func in [
        ('get', _db_get), ('save', _db_save), ('delete', _db_delete), ('vacuum', _db_vacuum),
        ('get_missing_session_identifiers', _db_get_missing),
        ('delete_from_identifiers', _db_delete_from_identifiers),
    ]:
        _original[name] = getattr(SessionStore, name)
        setattr(SessionStore, name, func)
