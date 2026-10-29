import time
from types import SimpleNamespace
from unittest.mock import patch

from odoo.exceptions import AccessError
from odoo.tests import tagged

from .common import GuardCase

OBS = {'ip': '203.0.113.5', 'browser': 'chrome', 'platform': 'windows', 'country': '', 'ua': 'UA'}


@tagged('post_install', '-at_install', 'session_guard')
class TestAlerts(GuardCase):

    def test_same_reason_same_hour_is_folded(self):
        user = self.make_user('sg_alert')
        Alert = self.env['session_guard.alert']
        sid = self.make_sid()[:42]
        self.assertTrue(Alert._record(user.id, sid, 'hijack', 80, OBS))
        self.assertFalse(Alert._record(user.id, sid, 'hijack', 80, OBS))
        alerts = Alert.search([('user_id', '=', user.id)])
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts.suppressed_count, 1)

    def test_user_cap_per_hour(self):
        user = self.make_user('sg_cap')
        Alert = self.env['session_guard.alert']
        for _i in range(10):
            self.assertTrue(Alert._record(user.id, self.make_sid()[:42], 'hijack', 80, OBS))
        self.assertFalse(Alert._record(user.id, self.make_sid()[:42], 'hijack', 80, OBS))
        alerts = Alert.search([('user_id', '=', user.id)])
        self.assertEqual(len(alerts), 10)
        self.assertEqual(sum(alerts.mapped('suppressed_count')), 1)

    def test_mail_is_queued_not_sent(self):
        user = self.make_user('sg_mail')
        Alert = self.env['session_guard.alert']
        alert = Alert.browse(Alert._record(user.id, self.make_sid()[:42], 'hijack', 80, OBS))
        Alert._cron_dispatch_mail()
        alert.invalidate_recordset()
        self.assertEqual(alert.mail_state, 'queued')
        self.assertTrue(self.env['mail.mail'].search([('model', '=', 'session_guard.alert'), ('res_id', '=', alert.id)]))

    def _alert(self, login):
        user = self.make_user(login)
        binding = self.make_binding(user)
        alert = self.env['session_guard.alert'].browse(
            self.env['session_guard.alert']._record(
                user.id, binding.session_identifier, 'hijack', 80, OBS, binding_id=binding.id))
        return user, binding, alert

    def _admin_env(self, alert):
        return alert.with_user(self.env.ref('base.user_admin'))

    def test_new_alert_is_unreviewed(self):
        _user, _binding, alert = self._alert('sg_rev_new')
        self.assertEqual(alert.review_state, 'new')

    def test_dismiss_does_not_revoke(self):
        _user, binding, alert = self._alert('sg_rev_dismiss')
        self._admin_env(alert).action_dismiss()
        alert.invalidate_recordset()
        self.assertEqual(alert.review_state, 'dismissed')
        self.assertEqual(alert.reviewed_by, self.env.ref('base.user_admin'))
        self.assertTrue(alert.reviewed_at)
        self.assertEqual(self.state_of(binding.session_identifier), 'protected')

    def test_confirm_revokes_session(self):
        _user, binding, alert = self._alert('sg_rev_confirm')
        fake = SimpleNamespace(session={'identity-check-last': time.time()})
        with patch('odoo.addons.base.models.res_users.request', fake):
            self._admin_env(alert).action_confirm()
        alert.invalidate_recordset()
        self.assertEqual(alert.review_state, 'confirmed')
        self.assertEqual(self.state_of(binding.session_identifier), 'revoked')
        self.env.cr.execute("SELECT 1 FROM session_guard_tombstone WHERE session_identifier = %s",
                            (binding.session_identifier,))
        self.assertTrue(self.env.cr.fetchone())

    def test_non_admin_cannot_review(self):
        user, _binding, alert = self._alert('sg_rev_denied')
        fake = SimpleNamespace(session={'identity-check-last': time.time()})
        with patch('odoo.addons.base.models.res_users.request', fake):
            with self.assertRaises(AccessError):
                alert.with_user(user).action_dismiss()
            with self.assertRaises(AccessError):
                alert.with_user(user).action_confirm()
