import logging
import re

from odoo import models
from odoo.http import STORED_SESSION_BYTES, SessionExpiredException, request

from ..patches import ensure_patches

_logger = logging.getLogger(__name__)

_COOKIE_RE = re.compile(r'^session_id=')


def _harden_cookies(response):
    """ SameSite=Lax and Secure (on https) for the session cookie of a
    plain werkzeug response (the error paths set it directly). """
    headers = getattr(response, 'headers', None)
    if headers is None:
        return
    cookies = headers.getlist('Set-Cookie')
    changed = False
    for i, value in enumerate(cookies):
        if _COOKIE_RE.match(value):
            if 'samesite' not in value.lower():
                value += '; SameSite=Lax'
                changed = True
            if request.httprequest.scheme == 'https' and not re.search(r';\s*secure', value, re.I):
                value += '; Secure'
                changed = True
            cookies[i] = value
    if changed:
        headers.remove('Set-Cookie')
        for value in cookies:
            headers.add('Set-Cookie', value)


class IrHttp(models.AbstractModel):
    _inherit = 'ir.http'

    @classmethod
    def _authenticate(cls, endpoint):
        ensure_patches()
        super()._authenticate(endpoint)
        session = request.session
        if session.uid and session.get('db') and not session.get('_trace_disable') \
                and 'session_guard.binding' in request.env.registry:
            cls._session_guard_register_precommit(session.sid[:STORED_SESSION_BYTES], session.uid)

    @classmethod
    def _session_guard_register_precommit(cls, identifier, uid):
        """ Lock the binding row right before commit and refuse to commit a
        request whose session was revoked while it ran. """
        req = request._get_current_object()
        cr = request.env.cr

        def check():
            if getattr(req, 'sg_self_revoked', False):
                return
            cr.execute("""
                SELECT b.state,
                       (u.session_guard_invalid_before IS NOT NULL
                        AND b.established_at < u.session_guard_invalid_before)
                  FROM session_guard_binding b JOIN res_users u ON u.id = %s
                 WHERE b.session_identifier = %s
            """ + ("" if cr.readonly else " FOR UPDATE OF b"), (uid, identifier))
            row = cr.fetchone()
            if row and (row[1] or row[0] in ('revoked', 'pending')):
                raise SessionExpiredException("Session revoked")

        cr.precommit.add(check)

    @classmethod
    def _handle_error(cls, exception):
        notice = getattr(request, 'sg_notice', False)
        response = super()._handle_error(exception)
        try:
            _harden_cookies(response)
            if notice and isinstance(exception, SessionExpiredException) \
                    and getattr(response, 'status_code', None) in (301, 302, 303, 307, 308):
                location = response.headers.get('Location', '')
                if '/web/login' in location and 'session_guard=' not in location:
                    sep = '&' if '?' in location else '?'
                    response.headers['Location'] = f'{location}{sep}session_guard=1'
        except Exception:
            _logger.debug("session_guard: could not adjust error response", exc_info=True)
        return response

    def _session_guard_info(self):
        cr = self.env.cr
        info = {'pop_required': False, 'legacy': False, 'server_time': None}
        try:
            cr.execute("SELECT extract(epoch FROM now())")
            info['server_time'] = float(cr.fetchone()[0])
            if request.session.uid:
                cr.execute("SELECT state, pop_state FROM session_guard_binding WHERE session_identifier = %s",
                           (request.session.sid[:STORED_SESSION_BYTES],))
                row = cr.fetchone()
                if row:
                    info['legacy'] = row[0] == 'legacy'
                    info['pop_required'] = row[1] == 'enrolled'
                    if info['pop_required']:
                        info['identifier'] = request.session.sid[:STORED_SESSION_BYTES]
        except Exception:
            _logger.debug("session_guard: session info failed", exc_info=True)
        return info

    def session_info(self):
        result = super().session_info()
        result['session_guard'] = self._session_guard_info()
        return result

    def get_frontend_session_info(self):
        result = super().get_frontend_session_info()
        result['session_guard'] = self._session_guard_info()
        return result
