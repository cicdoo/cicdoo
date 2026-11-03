from unittest import TestCase
from unittest.mock import MagicMock, patch

from psycopg2.pool import PoolError

from odoo import http

from .. import session_store


class _FakeCursor:
    def __init__(self, rows):
        self._cnx = MagicMock()
        self.description = rows is not None
        self._rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query, params=()):
        pass

    def fetchall(self):
        return self._rows


class TestSessionStorePool(TestCase):
    """Pool exhaustion must be retried and never turn into a logged-out session."""

    def setUp(self):
        self.store = http.FilesystemSessionStore('/nonexistent', session_class=http.Session)
        self.sid = http.FilesystemSessionStore.generate_key(None)
        session_store._cache.clear()
        for target, value in [('_get_dbname', lambda: 'db'), ('time.sleep', lambda s: None)]:
            p = patch.object(session_store, target, value) if '.' not in target \
                else patch(f'{session_store.__name__}.{target}', value)
            p.start()
            self.addCleanup(p.stop)

    def _connect(self, outcomes):
        """db_connect whose cursor() raises PoolError or yields rows, in order."""
        outcomes = list(outcomes)

        def cursor():
            outcome = outcomes.pop(0)
            if outcome is PoolError:
                raise PoolError('The Connection Pool Is Full')
            return _FakeCursor(outcome)
        connect = MagicMock()
        connect.return_value.cursor.side_effect = cursor
        return patch.object(session_store.sql_db, 'db_connect', connect)

    def test_pool_full_is_retried(self):
        with self._connect([PoolError, PoolError, [({'uid': 7},)]]) as connect:
            session = session_store._db_get(self.store, self.sid)
        self.assertEqual(session['uid'], 7)
        self.assertEqual(connect.return_value.cursor.call_count, 3)

    def test_pool_full_is_raised_not_logged_out(self):
        tries = session_store.MAX_TRY_ON_POOL_ERROR
        with self._connect([PoolError] * tries) as connect, \
                self.assertRaises(PoolError):
            session_store._db_get(self.store, self.sid)
        self.assertEqual(connect.return_value.cursor.call_count, tries)

    def test_gevent_process_caches_reads(self):
        with patch.object(session_store.odoo, 'evented', True), \
                self._connect([[({'uid': 7},)], [({'uid': 8},)]]) as connect:
            self.assertEqual(session_store._db_get(self.store, self.sid)['uid'], 7)
            self.assertEqual(session_store._db_get(self.store, self.sid)['uid'], 7)
            self.assertEqual(connect.return_value.cursor.call_count, 1)
            session_store._cache.pop(session_store._hash(self.sid))  # what save/delete do
            self.assertEqual(session_store._db_get(self.store, self.sid)['uid'], 8)

    def test_prefork_workers_do_not_cache(self):
        with patch.object(session_store.odoo, 'evented', False), \
                self._connect([[({'uid': 7},)], [({'uid': 8},)]]):
            self.assertEqual(session_store._db_get(self.store, self.sid)['uid'], 7)
            self.assertEqual(session_store._db_get(self.store, self.sid)['uid'], 8)

    def test_save_invalidates_cache(self):
        with patch.object(session_store.odoo, 'evented', True), \
                self._connect([[({'uid': 7},)], [], [({'uid': 9},)]]):
            session = session_store._db_get(self.store, self.sid)
            session_store._db_save(self.store, session)
            self.assertEqual(session_store._db_get(self.store, self.sid)['uid'], 9)
