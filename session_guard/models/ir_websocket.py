from odoo import models
from odoo.addons.bus.websocket import wsrequest
from .binding import client_ip
from odoo.http import STORED_SESSION_BYTES, SessionExpiredException


class IrWebsocket(models.AbstractModel):
    _inherit = 'ir.websocket'

    def _subscribe(self, og_data):
        self._session_guard_accept_proof(og_data)
        return super()._subscribe(og_data)

    def _session_guard_accept_proof(self, data):
        """ A socket of a session bound to a browser key must present a
        proof once, on subscribe. """
        session = wsrequest.session
        ws = wsrequest.ws
        if not session or not session.uid or session.get('_trace_disable') or getattr(ws, '_sg_pop_ok', False):
            return
        registry = self.env.registry
        identifier = session.sid[:STORED_SESSION_BYTES]
        Binding = self.env['session_guard.binding'].sudo()
        with registry.cursor() as cr:
            cr.execute("SELECT id, pop_state, pop_spki FROM session_guard_binding WHERE session_identifier = %s",
                       (identifier,))
            row = cr.fetchone()
        if not row or row[1] != 'enrolled':
            return
        bid, _state, spki = row
        proof = (data or {}).get('session_guard_proof')
        result = Binding._check_proof(registry, identifier, spki, None, method='WS', target='/websocket',
                                      body=b'', header=proof)
        if result == 'ok':
            ws._sg_pop_ok = True
            return
        Binding._proof_failed(identifier, session.uid, bid, result, {'ip': client_ip(wsrequest.httprequest)})
        raise SessionExpiredException("Missing session proof")
