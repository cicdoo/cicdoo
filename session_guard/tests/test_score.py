from odoo.tests import tagged

from .common import CHROME_WIN, CHROME_WIN_NEW, FIREFOX_LINUX, GuardCase, fake_request
from ..models.binding import observe


@tagged('post_install', '-at_install', 'session_guard')
class TestScore(GuardCase):

    def score(self, auth_ua, req_ua, auth_ip='203.0.113.10', req_ip='203.0.113.77', auth_country='',
              country='', age=None, admin=False):
        base = observe(fake_request(auth_ua, auth_ip).httprequest)
        base['country'] = auth_country
        obs = observe(fake_request(req_ua, req_ip).httprequest)
        obs['country'] = country
        return self.env['session_guard.binding']._score_observation(base, obs, age, admin)

    def test_copied_user_agent_same_subnet_scores_zero(self):
        self.assertEqual(self.score(CHROME_WIN, CHROME_WIN)[0], 0)

    def test_browser_upgrade_is_small(self):
        score, reasons = self.score(CHROME_WIN, CHROME_WIN_NEW)
        self.assertEqual((score, reasons), (10, ['ua']))

    def test_other_browser_and_platform_reach_revoke(self):
        score, _reasons = self.score(CHROME_WIN, FIREFOX_LINUX)
        self.assertGreaterEqual(score, 80)

    def test_subnet_change_is_a_signal_only(self):
        self.assertEqual(self.score(CHROME_WIN, CHROME_WIN, req_ip='198.51.100.1')[0], 25)

    def test_country_change_fifteen_minutes_revokes(self):
        score, _ = self.score(CHROME_WIN, CHROME_WIN, auth_country='DE', country='FR', age=60)
        self.assertGreaterEqual(score, 80)

    def test_country_weights_do_not_stack(self):
        same = '203.0.113.20'
        self.assertEqual(self.score(CHROME_WIN, CHROME_WIN, req_ip=same, auth_country='DE', country='FR', age=3600)[0], 50)
        self.assertEqual(self.score(CHROME_WIN, CHROME_WIN, req_ip=same, auth_country='DE', country='FR', age=86400)[0], 30)
        self.assertEqual(self.score(CHROME_WIN, CHROME_WIN, req_ip=same, auth_country='', country='FR', age=60)[0], 0)

    def test_admin_signal_needs_changed_subnet(self):
        self.assertEqual(self.score(CHROME_WIN, CHROME_WIN, admin=True)[0], 0)
        self.assertEqual(self.score(CHROME_WIN, CHROME_WIN, req_ip='198.51.100.1', admin=True)[0], 40)
