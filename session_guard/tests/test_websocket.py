from odoo.addons.bus.models.bus import channel_with_db, hashable
from odoo.addons.bus.tests.common import WebsocketCase
from odoo.addons.bus.websocket import CloseCode
from odoo.addons.bus.models.bus import dispatch
from types import SimpleNamespace

from odoo.http import SessionExpiredException, root
from odoo.tests import HttpCase, new_test_user, tagged

from .common import UTC_NOW, GuardCase
from .test_pop import Client


@tagged('post_install', '-at_install', 'session_guard')
class TestGuardWebsocket(WebsocketCase):

    def assertCanOpenTestCursor(self):
        # the guard reads its own rows through a registry cursor
        return HttpCase.assertCanOpenTestCursor(self)

    def login_session(self, pop_spki=None):
        user = new_test_user(self.env, login='sg_ws_user', password='Password!1')
        session = self.authenticate('sg_ws_user', 'Password!1')
        # test sessions are flagged _trace_disable, which exempts them from the guard
        session.pop('_trace_disable', None)
        root.session_store.save(session)
        identifier = session.sid[:42]
        self.env.cr.execute(f"""
            INSERT INTO session_guard_binding (session_identifier, user_id, state, established_at, last_seen,
                   expire_at, pop_state, pop_spki, create_date, write_date)
            VALUES (%s, %s, 'protected', {UTC_NOW}, {UTC_NOW}, {UTC_NOW} + interval '7 days', %s, %s,
                    {UTC_NOW}, {UTC_NOW})
        """, (identifier, user.id, 'enrolled' if pop_spki else 'none', pop_spki))
        return user, session

    def test_revoke_closes_socket_with_4001(self):
        user, session = self.login_session()
        websocket = self.websocket_connect(cookie=f'session_id={session.sid};')
        self.subscribe(websocket, [], self.env['bus.bus']._bus_last_id())
        self.env['session_guard.binding']._terminate([session.sid[:42]], 'test')
        self.trigger_notification_dispatching([user.partner_id])
        self.assert_close_with_code(websocket, CloseCode.SESSION_EXPIRED)

    def test_subscribe_without_proof_is_refused(self):
        client = Client()
        user, session = self.login_session(pop_spki=client.spki)
        websocket = self.websocket_connect(cookie=f'session_id={session.sid};')
        self.subscribe(websocket, [], self.env['bus.bus']._bus_last_id(), wait_for_dispatch=False)
        self.assert_close_with_code(websocket, CloseCode.SESSION_EXPIRED)
        channel = hashable(channel_with_db(self.registry.db_name, user.partner_id))
        self.assertNotIn(channel, dispatch._channels_to_ws)


@tagged('post_install', '-at_install', 'session_guard')
class TestDispatchWrap(GuardCase):
    """ Runs without a websocket client: the wrapped dispatch refuses a
    revoked session from the socket's in-memory session, even when the
    session file is already gone. """

    def dispatch(self, session):
        from odoo.addons.bus.websocket import Websocket
        return Websocket._dispatch_bus_notifications(SimpleNamespace(_session=session))

    def test_revoked_session_closes_before_polling(self):
        user = self.make_user('sg_dispatch')
        binding = self.make_binding(user)
        session = self.make_session(user, binding.session_identifier)
        self.env['session_guard.binding']._terminate([binding.session_identifier], 'test')
        with self.assertRaises(SessionExpiredException):
            self.dispatch(session)

    def test_pending_session_closes(self):
        user = self.make_user('sg_dispatch2')
        binding = self.make_binding(user, state='pending')
        session = self.make_session(user, binding.session_identifier)
        with self.assertRaises(SessionExpiredException):
            self.dispatch(session)
