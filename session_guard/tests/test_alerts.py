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
