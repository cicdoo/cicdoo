import psycopg2
import werkzeug.exceptions
from unittest.mock import patch

from odoo import http
from odoo.tests import tagged

from .common import GuardCase, fake_request
from .. import patches


@tagged('post_install', '-at_install', 'session_guard')
class TestFailClosed(GuardCase):

    def test_database_error_is_503_and_keeps_the_session(self):
        user = self.make_user('sg_fail')
        binding = self.make_binding(user)
        session = self.make_session(user, binding.session_identifier)
        sid = session.sid
        req = http.Request(fake_request().httprequest)
        with patch.object(type(self.env['session_guard.binding']), '_evaluate_request',
                          side_effect=psycopg2.OperationalError('boom')):
            with self.assertRaises(werkzeug.exceptions.ServiceUnavailable):
                patches._guard(session, self.env, req)
        self.assertEqual(session.sid, sid)
        self.assertEqual(session.uid, user.id)
        self.assertEqual(self.state_of(binding.session_identifier), 'protected')

    def _guard_with_failures(self, user, binding, side_effects):
        session = self.make_session(user, binding.session_identifier)
        req = http.Request(fake_request().httprequest)
        Binding = type(self.env['session_guard.binding'])
        with patch.object(Binding, '_evaluate_request_locked', side_effect=side_effects) as locked, \
                patch('odoo.addons.session_guard.models.binding.time.sleep'):
            try:
                return patches._guard(session, self.env, req), locked
            finally:
                self.calls = locked.call_count

    def test_lock_conflict_is_retried(self):
        user = self.make_user('sg_retry')
        binding = self.make_binding(user)
        failure = psycopg2.errors.SerializationFailure('concurrent update')
        Binding = self.env['session_guard.binding']
        session = self.make_session(user, binding.session_identifier)
        req = http.Request(fake_request().httprequest)
        with patch.object(type(Binding), '_evaluate_request_locked',
                          side_effect=[failure, failure, {'action': 'ok', 'obs': {}}]) as locked, \
                patch('odoo.addons.session_guard.models.binding.time.sleep'):
            verdict = Binding._evaluate_request(self.env, session, req)
        self.assertEqual(verdict['action'], 'ok')
        self.assertEqual(locked.call_count, 3)

    def test_persistent_lock_conflict_stays_fail_closed(self):
        user = self.make_user('sg_retry_fail')
        binding = self.make_binding(user)
        failure = psycopg2.errors.SerializationFailure('concurrent update')
        with self.assertRaises(werkzeug.exceptions.ServiceUnavailable):
            self._guard_with_failures(user, binding, failure)
        self.assertEqual(self.calls, 5)
        self.assertEqual(self.state_of(binding.session_identifier), 'protected')
