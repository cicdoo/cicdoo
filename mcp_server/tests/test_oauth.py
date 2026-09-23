import base64
import hashlib
import json
import re
import secrets
from urllib.parse import parse_qs, urlencode, urlsplit

from odoo.tests import HttpCase, tagged

REDIRECT_URI = 'http://localhost:9999/callback'


def _pkce_pair():
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b'=').decode()
    return verifier, challenge


@tagged('post_install', '-at_install')
class TestMcpOAuth(HttpCase):

    def setUp(self):
        super().setUp()
        self.authenticate('admin', 'admin')

    def _register_client(self, redirect_uri=REDIRECT_URI):
        response = self.url_open(
            '/mcp/oauth/register',
            data=json.dumps({
                'client_name': "Test MCP Client",
                'redirect_uris': [redirect_uri],
                'application_type': 'native',
                'token_endpoint_auth_method': 'none',
            }),
            headers={'Content-Type': 'application/json'},
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    @staticmethod
    def _extract_csrf(html):
        match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
        assert match, "csrf_token not found in consent page"
        return match.group(1)

    def _authorize(self, client_id, redirect_uri, code_challenge, state='xyz', resource=None, action='allow'):
        params = {
            'response_type': 'code',
            'client_id': client_id,
            'redirect_uri': redirect_uri,
            'code_challenge': code_challenge,
            'code_challenge_method': 'S256',
            'state': state,
        }
        if resource:
            params['resource'] = resource
        get_resp = self.url_open('/mcp/oauth/authorize?%s' % urlencode(params))
        self.assertEqual(get_resp.status_code, 200, get_resp.text)
        form = dict(params)
        form['csrf_token'] = self._extract_csrf(get_resp.text)
        form['action'] = action
        post_resp = self.url_open('/mcp/oauth/authorize', data=form, allow_redirects=False)
        self.assertIn(post_resp.status_code, (302, 303), post_resp.text)
        return parse_qs(urlsplit(post_resp.headers['Location']).query)

    def _exchange_token(self, code, redirect_uri, client_id, code_verifier, resource=None):
        data = {
            'grant_type': 'authorization_code',
            'code': code,
            'redirect_uri': redirect_uri,
            'client_id': client_id,
            'code_verifier': code_verifier,
        }
        if resource:
            data['resource'] = resource
        return self.url_open('/mcp/oauth/token', data=data)

    def test_full_flow_and_replay_protection(self):
        client = self._register_client()
        client_id = client['client_id']
        resource = self.base_url() + '/mcp'

        verifier, challenge = _pkce_pair()
        callback_params = self._authorize(client_id, REDIRECT_URI, challenge, resource=resource)
        self.assertEqual(callback_params['state'], ['xyz'])
        code = callback_params['code'][0]

        token_resp = self._exchange_token(code, REDIRECT_URI, client_id, verifier, resource=resource)
        self.assertEqual(token_resp.status_code, 200, token_resp.text)
        access_token = token_resp.json()['access_token']
        self.assertEqual(token_resp.json()['token_type'], 'Bearer')

        mcp_resp = self.url_open('/mcp', data=json.dumps({
            'jsonrpc': '2.0', 'id': 1, 'method': 'server/discover',
            'params': {'_meta': {
                'io.modelcontextprotocol/protocolVersion': '2026-07-28',
                'io.modelcontextprotocol/clientCapabilities': {},
            }},
        }), headers={
            'Authorization': 'Bearer %s' % access_token,
            'Content-Type': 'application/json',
            'MCP-Protocol-Version': '2026-07-28',
            'Mcp-Method': 'server/discover',
        })
        self.assertEqual(mcp_resp.status_code, 200, mcp_resp.text)
        self.assertNotIn('error', mcp_resp.json())

        # Replaying the same authorization code must fail.
        replay_resp = self._exchange_token(code, REDIRECT_URI, client_id, verifier, resource=resource)
        self.assertEqual(replay_resp.status_code, 400)
        self.assertEqual(replay_resp.json()['error'], 'invalid_grant')

    def test_mismatched_code_verifier_rejected(self):
        client = self._register_client()
        client_id = client['client_id']
        resource = self.base_url() + '/mcp'
        _verifier, challenge = _pkce_pair()
        callback_params = self._authorize(client_id, REDIRECT_URI, challenge, resource=resource)
        code = callback_params['code'][0]

        wrong_verifier, _ = _pkce_pair()
        resp = self._exchange_token(code, REDIRECT_URI, client_id, wrong_verifier, resource=resource)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['error'], 'invalid_grant')

    def test_mismatched_redirect_uri_rejected(self):
        client = self._register_client()
        client_id = client['client_id']
        resource = self.base_url() + '/mcp'
        verifier, challenge = _pkce_pair()
        callback_params = self._authorize(client_id, REDIRECT_URI, challenge, resource=resource)
        code = callback_params['code'][0]

        resp = self._exchange_token(code, REDIRECT_URI + '-other', client_id, verifier, resource=resource)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['error'], 'invalid_grant')

    def test_resource_for_different_host_rejected(self):
        client = self._register_client()
        client_id = client['client_id']
        _verifier, challenge = _pkce_pair()
        params = {
            'response_type': 'code',
            'client_id': client_id,
            'redirect_uri': REDIRECT_URI,
            'code_challenge': challenge,
            'code_challenge_method': 'S256',
            'state': 'xyz',
            'resource': 'https://evil.example.com/mcp',
        }
        # The GET handler rejects a resource for a different host before ever
        # rendering consent, so it redirects immediately without following it.
        get_resp = self.url_open(
            '/mcp/oauth/authorize?%s' % urlencode(params), allow_redirects=False)
        self.assertIn(get_resp.status_code, (302, 303))
        callback_params = parse_qs(urlsplit(get_resp.headers['Location']).query)
        self.assertNotIn('code', callback_params)
        self.assertEqual(callback_params['error'], ['invalid_target'])

    def test_dynamic_registration_can_be_disabled(self):
        self.env['ir.config_parameter'].sudo().set_param(
            'mcp_server.oauth_dynamic_registration_enabled', 'False')
        response = self.url_open(
            '/mcp/oauth/register',
            data=json.dumps({'client_name': "Blocked", 'redirect_uris': [REDIRECT_URI]}),
            headers={'Content-Type': 'application/json'},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()['error'], 'invalid_client_metadata')
