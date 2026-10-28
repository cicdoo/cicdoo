import json
from types import SimpleNamespace
from unittest.mock import patch

from odoo import http
from odoo.tests import HttpCase, tagged

from .common import CHROME_WIN, FIREFOX_LINUX, GuardCase, fake_request


@tagged('post_install', '-at_install', 'session_guard')
class TestCookies(GuardCase):

    def cookie(self, scheme):
        future = http.FutureResponse()
        hr = fake_request().httprequest
        fake = SimpleNamespace(db=None, httprequest=SimpleNamespace(scheme=scheme))
        with patch('odoo.http.request', fake):
            future.set_cookie('session_id', 'abc', httponly=True)
        return future.headers.get('Set-Cookie')

    def test_https_cookie_flags(self):
        value = self.cookie('https')
        self.assertIn('HttpOnly', value)
        self.assertIn('SameSite=Lax', value)
        self.assertIn('Secure', value)

    def test_http_cookie_is_not_secure(self):
        value = self.cookie('http')
        self.assertIn('SameSite=Lax', value)
        self.assertNotIn('Secure', value)


@tagged('post_install', '-at_install', 'session_guard')
class TestHttpFlow(HttpCase):

    def rpc(self, path, params, headers=None):
        return self.url_open(path, data=json.dumps({'jsonrpc': '2.0', 'method': 'call', 'params': params}),
                             headers={'Content-Type': 'application/json', 'User-Agent': CHROME_WIN,
                                      **(headers or {})})

    def test_login_binds_session_and_hijack_is_revoked(self):
        self.env['res.users'].create({'name': 'f', 'login': 'sg_flow', 'password': 'Passw0rd!x1',
                                      'group_ids': [(6, 0, [self.env.ref('base.group_user').id,
                                                            self.env.ref('base.group_partner_manager').id])]})
        response = self.rpc('/web/session/authenticate',
                            {'db': self.env.cr.dbname, 'login': 'sg_flow', 'password': 'Passw0rd!x1'})
        self.assertTrue(response.json()['result']['uid'])
        cookie = response.headers['Set-Cookie']
        self.assertIn('HttpOnly', cookie)
        self.assertIn('SameSite=Lax', cookie)
        sid = response.cookies['session_id']
        self.env.cr.execute("SELECT state FROM session_guard_binding WHERE session_identifier = %s", (sid[:42],))
        self.assertEqual(self.env.cr.fetchone(), ('protected',))
        ok = self.rpc('/web/dataset/call_kw/res.partner/create',
                      {'model': 'res.partner', 'method': 'create', 'args': [[{'name': 'sg flow'}]], 'kwargs': {}})
        self.assertTrue(ok.json().get('result'), ok.text)
        # same cookie, other browser and operating system
        hijack = self.opener.post(self.base_url() + '/web/dataset/call_kw/res.partner/create',
                                  data=json.dumps({'jsonrpc': '2.0', 'method': 'call', 'params': {
                                      'model': 'res.partner', 'method': 'create',
                                      'args': [[{'name': 'sg evil'}]], 'kwargs': {}}}),
                                  headers={'Content-Type': 'application/json', 'User-Agent': FIREFOX_LINUX})
        self.assertEqual(hijack.json().get('error', {}).get('code'), 100, hijack.text)
        self.assertFalse(self.env['res.partner'].search([('name', '=', 'sg evil')]))
        # the revoked state itself is asserted in test_migration: in test mode every cursor shares one
        # transaction, so the failed request's rollback also undoes the guard's own commit
