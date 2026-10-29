from odoo.tests import TransactionCase, tagged

from .common import fake_request
from ..models.binding import client_ip


@tagged('post_install', '-at_install', 'session_guard')
class TestClientIp(TransactionCase):

    def ip(self, peer, **headers):
        return client_ip(fake_request(ip=peer, headers=headers).httprequest)

    def test_private_peer_forwarded(self):
        self.assertEqual(self.ip('10.0.0.206', **{'X-Forwarded-For': '8.8.8.8'}), '8.8.8.8')

    def test_spoofed_chain(self):
        self.assertEqual(self.ip('10.0.0.206', **{'X-Forwarded-For': '1.1.1.1, 8.8.8.8, 10.0.0.5'}),
                         '8.8.8.8')

    def test_public_peer_ignores_headers(self):
        self.assertEqual(self.ip('9.9.9.9', **{'X-Forwarded-For': '1.1.1.1'}), '9.9.9.9')

    def test_no_headers(self):
        self.assertEqual(self.ip('10.0.0.206'), '10.0.0.206')

    def test_malformed(self):
        self.assertEqual(self.ip('10.0.0.206', **{'X-Forwarded-For': 'garbage'}), '10.0.0.206')
