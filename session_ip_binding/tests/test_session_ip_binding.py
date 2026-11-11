from odoo.http import root
from odoo.tests import HttpCase, TransactionCase, tagged

from ..models.ir_http import _network_key


@tagged('post_install', '-at_install')
class TestNetworkKey(TransactionCase):

    def test_exact(self):
        self.assertEqual(_network_key('10.1.2.3', 'exact'), '10.1.2.3')

    def test_subnet_v4(self):
        self.assertEqual(_network_key('10.1.2.3', 'subnet'), '10.1.2.0/24')

    def test_subnet_v6(self):
        self.assertEqual(_network_key('2001:db8:1:2:3:4:5:6', 'subnet'), '2001:db8:1:2::/64')

    def test_invalid(self):
        self.assertEqual(_network_key('not-an-ip', 'subnet'), 'not-an-ip')


@tagged('post_install', '-at_install')
class TestSessionIpBinding(HttpCase):

    def test_ip_change_revokes_session(self):
        icp = self.env['ir.config_parameter']
        icp.set_param('session_ip_binding.enabled', 'True')
        icp.set_param('session_ip_binding.mode', 'exact')
        self.env.cr.flush()
        self.authenticate('admin', 'admin')
        sid = self.opener.cookies['session_id']
        # first request binds the session to the client IP
        res = self.url_open('/odoo', allow_redirects=False)
        self.assertEqual(res.status_code, 200)
        session = root.session_store.get(sid)
        self.assertTrue(session.get('bound_ip'))
        # simulate a request coming from another IP
        session['bound_ip'] = '203.0.113.99'
        root.session_store.save(session)
        res = self.url_open('/odoo', allow_redirects=False)
        self.assertEqual(res.status_code, 303)
        self.assertIn('/web/login', res.headers['Location'])
