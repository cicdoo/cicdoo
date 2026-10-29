import os
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from odoo.http import root
from odoo.tests import tagged

from .common import GuardCase


@tagged('post_install', '-at_install', 'session_guard')
class TestRevoke(GuardCase):

    def test_tombstone_makes_save_drop_the_file(self):
        user = self.make_user('sg_tomb')
        binding = self.make_binding(user)
        session = self.make_session(user, binding.session_identifier)
        env = self.env

        class Cnx:
            @contextmanager
            def cursor(self_):
                yield env.cr

        root.session_store.save(session)
        path = root.session_store.get_session_filename(session.sid)
        self.assertTrue(os.path.exists(path))
        self.env['session_guard.binding']._terminate([binding.session_identifier], 'test')
        self.assertFalse(os.path.exists(path))
        with patch('odoo.sql_db.db_connect', return_value=Cnx()):
            session['x'] = 1
            root.session_store.save(session)
        self.assertFalse(os.path.exists(path))

    def test_account_wide_revoke_keeps_current(self):
        user = self.make_user('sg_all')
        current = self.make_binding(user)
        other = self.make_binding(user)
        fake = SimpleNamespace(session=SimpleNamespace(sid=current.session_identifier + 'x' * 6))
        with patch('odoo.addons.session_guard.models.res_users.request', fake):
            user._session_guard_revoke_all('test', keep_current=True)
        Binding = self.env['session_guard.binding']
        self.assertTrue(Binding._is_usable(self.env.cr, current.session_identifier, user.id))
        self.assertFalse(Binding._is_usable(self.env.cr, other.session_identifier, user.id))

    def test_account_wide_revoke_everything(self):
        user = self.make_user('sg_all2')
        a, b = self.make_binding(user), self.make_binding(user)
        user._session_guard_revoke_all('test')
        Binding = self.env['session_guard.binding']
        for binding in (a, b):
            self.assertFalse(Binding._is_usable(self.env.cr, binding.session_identifier, user.id))

    def test_password_change_revokes_other_sessions(self):
        user = self.make_user('sg_pwd')
        other = self.make_binding(user)
        user._change_password('Sup3r-secret-pw!')
        self.assertEqual(self.state_of(other.session_identifier), 'revoked')

    def test_terminate_is_idempotent(self):
        user = self.make_user('sg_idem')
        binding = self.make_binding(user)
        Binding = self.env['session_guard.binding']
        Binding._terminate([binding.session_identifier], 'test')
        Binding._terminate([binding.session_identifier], 'test')
        self.assertEqual(self.state_of(binding.session_identifier), 'revoked')

    def test_alert_count_and_open_alerts(self):
        user = self.make_user('sg_cnt')
        binding = self.make_binding(user)
        other = self.make_binding(user)
        obs = {'ip': '203.0.113.5', 'browser': 'chrome', 'platform': 'windows', 'country': '', 'ua': 'UA'}
        self.env['session_guard.alert']._record(
            user.id, binding.session_identifier, 'hijack', 80, obs, binding_id=binding.id)
        self.assertEqual(binding.alert_count, 1)
        self.assertEqual(other.alert_count, 0)
        action = binding.action_open_alerts()
        self.assertEqual(action['domain'], [('binding_id', '=', binding.id)])
