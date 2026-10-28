import secrets
from types import SimpleNamespace

from werkzeug.test import EnvironBuilder

from odoo.http import HTTPRequest, STORED_SESSION_BYTES, root
from odoo.tests import TransactionCase

CHROME_WIN = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/120.0.0.0 Safari/537.36')
CHROME_WIN_NEW = CHROME_WIN.replace('120.0', '121.0')
FIREFOX_LINUX = 'Mozilla/5.0 (X11; Linux x86_64; rv:121.0) Gecko/20100101 Firefox/121.0'
UTC_NOW = "(now() at time zone 'utc')"


def fake_request(ua=CHROME_WIN, ip='203.0.113.10', method='GET', path='/web/x', headers=None, data=None):
    builder = EnvironBuilder(method=method, path=path, headers={'User-Agent': ua, **(headers or {})},
                             environ_base={'REMOTE_ADDR': ip}, data=data)
    return SimpleNamespace(httprequest=HTTPRequest(builder.get_environ()))


class GuardCase(TransactionCase):

    def setUp(self):
        super().setUp()
        # new registry cursors reuse the test cursor (the guard works through its own cursors)
        self.registry_enter_test_mode()


    def make_user(self, login):
        return self.env['res.users'].create({
            'name': login, 'login': login, 'email': f'{login}@example.com',
            'group_ids': [(6, 0, [self.env.ref('base.group_user').id])],
        })

    def make_sid(self):
        return secrets.token_urlsafe(48)[:48]

    def make_binding(self, user, identifier=None, state='protected', ua=CHROME_WIN, ip='203.0.113.10',
                     established='now', country='', pop_spki=None):
        identifier = identifier or self.make_sid()[:STORED_SESSION_BYTES]
        obs = __import__('odoo.addons.session_guard.models.binding', fromlist=['observe']).observe(
            fake_request(ua, ip).httprequest)
        established_sql = UTC_NOW if established == 'now' else f"{UTC_NOW} - interval '{established}'"
        self.env.cr.execute(f"""
            INSERT INTO session_guard_binding
                   (session_identifier, user_id, state, established_at, last_seen, expire_at,
                    auth_ip, auth_subnet, auth_browser, auth_platform, auth_ua_hash, auth_country,
                    pop_state, pop_spki, create_date, write_date)
            VALUES (%s, %s, %s, {established_sql}, {established_sql}, {UTC_NOW} + interval '7 days',
                    %s, %s, %s, %s, %s, %s, %s, %s, {UTC_NOW}, {UTC_NOW}) RETURNING id
        """, (identifier, user.id, state, obs['ip'], obs['subnet'], obs['browser'], obs['platform'],
              obs['ua_hash'], country, 'enrolled' if pop_spki else 'none', pop_spki))
        return self.env['session_guard.binding'].browse(self.env.cr.fetchone()[0])

    def make_session(self, user, identifier=None):
        session = root.session_store.new()
        if identifier:
            session.sid = identifier + session.sid[len(identifier):]
        session.update(db=self.env.cr.dbname, uid=user.id, login=user.login)
        return session

    def state_of(self, identifier):
        self.env.cr.execute("SELECT state FROM session_guard_binding WHERE session_identifier = %s", (identifier,))
        return self.env.cr.fetchone()[0]
