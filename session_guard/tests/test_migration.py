from odoo.tests import tagged

from .common import FIREFOX_LINUX, GuardCase, fake_request


@tagged('post_install', '-at_install', 'session_guard')
class TestMigration(GuardCase):

    def test_legacy_ignores_hostile_user_agent(self):
        user = self.make_user('sg_legacy')
        binding = self.make_binding(user, state='legacy')
        session = self.make_session(user, binding.session_identifier)
        verdict = self.env['session_guard.binding']._evaluate_request(
            self.env, session, fake_request(FIREFOX_LINUX, '198.51.100.9'))
        self.assertEqual(verdict['action'], 'ok')
        self.assertEqual(self.state_of(binding.session_identifier), 'legacy')

    def test_grace_end_makes_pending_without_alert(self):
        user = self.make_user('sg_grace')
        binding = self.make_binding(user, state='legacy', established='25 hours')
        session = self.make_session(user, binding.session_identifier)
        verdict = self.env['session_guard.binding']._evaluate_request(self.env, session, fake_request())
        self.assertEqual((verdict['action'], verdict['state']), ('deny', 'pending'))
        self.assertEqual(self.state_of(binding.session_identifier), 'pending')
        self.assertEqual(self.env['session_guard.alert'].search_count([('user_id', '=', user.id)]), 0)

    def test_missing_row_is_created_as_legacy(self):
        user = self.make_user('sg_norow')
        session = self.make_session(user)
        verdict = self.env['session_guard.binding']._evaluate_request(self.env, session, fake_request())
        self.assertEqual(verdict['action'], 'ok')
        self.assertEqual(self.state_of(session.sid[:42]), 'legacy')

    def test_protected_hostile_request_revokes(self):
        user = self.make_user('sg_hijack')
        binding = self.make_binding(user)
        session = self.make_session(user, binding.session_identifier)
        verdict = self.env['session_guard.binding']._evaluate_request(
            self.env, session, fake_request(FIREFOX_LINUX, '198.51.100.9'))
        self.assertEqual(verdict['action'], 'revoke')
        self.assertEqual(self.state_of(binding.session_identifier), 'revoked')
