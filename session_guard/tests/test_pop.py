import base64
import json
import secrets

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from odoo.tests import HttpCase, tagged

from .common import GuardCase
from .. import pop


class Client:
    """ The browser side of the proof, played by ``cryptography``. """

    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.spki = base64.b64encode(self.key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()

    def sign(self, message):
        r, s = decode_dss_signature(self.key.sign(message, ec.ECDSA(hashes.SHA256())))
        return base64.b64encode(r.to_bytes(32, 'big') + s.to_bytes(32, 'big')).decode()

    def header(self, identifier, ts_ms, method='POST', target='/web/x', body=b'{}', nonce=None, corrupt=False):
        nonce = nonce or secrets.token_hex(16)
        sig = self.sign(pop.canonical(identifier, nonce, ts_ms, method, target, b'other' if corrupt else body))
        return f'v1.{ts_ms}.{nonce}.{sig}', nonce


@tagged('post_install', '-at_install', 'session_guard')
class TestPop(GuardCase):

    def setUp(self):
        super().setUp()
        self.client = Client()
        self.user = self.make_user('sg_pop')
        self.binding = self.make_binding(self.user, pop_spki=self.client.spki)
        self.identifier = self.binding.session_identifier
        self.env.cr.execute("SELECT extract(epoch FROM now()) * 1000")
        self.now_ms = int(self.env.cr.fetchone()[0])

    def check(self, header):
        return self.env['session_guard.binding']._check_proof(
            self.env.registry, self.identifier, self.client.spki, None,
            method='POST', target='/web/x', body=b'{}', header=header)

    def test_two_nonces_succeed_and_replay_fails(self):
        h1, _ = self.client.header(self.identifier, self.now_ms)
        h2, _ = self.client.header(self.identifier, self.now_ms)
        self.assertEqual(self.check(h1), 'ok')
        self.assertEqual(self.check(h2), 'ok')
        self.assertEqual(self.check(h1), 'replay')

    def test_missing_and_unsafe(self):
        self.assertEqual(self.check(None), 'missing')
        self.assertEqual(self.env['session_guard.binding']._check_proof(
            self.env.registry, self.identifier, self.client.spki, None, method='GET', target='/', body=b'',
            header=''), 'ok')

    def test_third_bad_signature_revokes(self):
        Binding = self.env['session_guard.binding']
        for expected in ('refused', 'refused', 'revoked'):
            header, _ = self.client.header(self.identifier, self.now_ms, corrupt=True)
            result = self.check(header)
            self.assertEqual(result, 'bad')
            outcome = Binding._proof_failed(self.identifier, self.user.id, self.binding.id, result, {'ip': '1.2.3.4'})
            self.assertEqual(outcome, expected)
        self.assertEqual(self.state_of(self.identifier), 'revoked')
        self.assertEqual(self.env['session_guard.alert'].search([('reason', '=', 'pop_failed'),
                                                                 ('user_id', '=', self.user.id)]).mapped('reason'),
                         ['pop_failed'])

    def test_clock_skew_is_not_a_failure(self):
        Binding = self.env['session_guard.binding']
        for skew in (121_000, -121_000):
            header, _ = self.client.header(self.identifier, self.now_ms + skew)
            result = self.check(header)
            self.assertEqual(result, 'clock')
            self.assertEqual(Binding._proof_failed(self.identifier, self.user.id, self.binding.id, result, {}),
                             'clock')
        self.env.cr.execute("SELECT count(*) FROM session_guard_nonce WHERE session_identifier=%s AND kind='failure'",
                            (self.identifier,))
        self.assertEqual(self.env.cr.fetchone()[0], 0)
        self.assertEqual(self.state_of(self.identifier), 'protected')

    def test_other_session_identifier_fails(self):
        header, _ = self.client.header('x' * 42, self.now_ms)
        self.assertEqual(self.check(header), 'bad')


@tagged('post_install', '-at_install', 'session_guard')
class TestPopLogin(HttpCase):

    def rpc_login(self, login, password):
        response = self.url_open('/web/session/authenticate', data=json.dumps({
            'jsonrpc': '2.0', 'method': 'call',
            'params': {'db': self.env.cr.dbname, 'login': login, 'password': password}}),
            headers={'Content-Type': 'application/json'})
        return response.json()

    def test_required_group_is_refused_without_proof(self):
        group = self.env.ref('base.group_portal')
        self.env['ir.config_parameter'].sudo().set_param('session_guard.pop_group_ids', str(group.id))
        self.env['res.users'].create({'name': 'p', 'login': 'sg_portal_pop', 'password': 'Passw0rd!x1',
                                      'group_ids': [(6, 0, [group.id])]})
        self.env['res.users'].create({'name': 'i', 'login': 'sg_internal_ok', 'password': 'Passw0rd!x1',
                                      'group_ids': [(6, 0, [self.env.ref('base.group_user').id])]})
        refused = self.rpc_login('sg_portal_pop', 'Passw0rd!x1')
        self.assertIn('error', refused)
        allowed = self.rpc_login('sg_internal_ok', 'Passw0rd!x1')
        self.assertNotIn('error', allowed)
        self.assertTrue(allowed['result']['uid'])
