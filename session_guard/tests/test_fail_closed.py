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
