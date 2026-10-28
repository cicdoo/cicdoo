"""Wrappers around upstream functions. Each is installed once; the mark lets
``ensure_patches`` re-apply one that a later module replaced."""
import functools
import logging

import werkzeug.exceptions

from odoo import http
from odoo.http import STORED_SESSION_BYTES, SessionExpiredException
from odoo.service import security

from . import pop

_logger = logging.getLogger(__name__)
_MARK = '_session_guard_wrapped'


def _wrap(owner, name, factory):
    current = getattr(owner, name)
    if getattr(current, _MARK, False):
        return
    wrapped = factory(current)
    setattr(wrapped, _MARK, True)
    setattr(owner, name, wrapped)


def _binding_model(env):
    if 'session_guard.binding' not in env.registry:
        return None
    return env['session_guard.binding'].sudo()


def _guard(session, env, req):
    """ The guard decision for a session whose Odoo checks passed. May raise
    SessionExpiredException (hijack just revoked) or an HTTP exception. """
    uid = session.uid
    if not uid or session.get('_trace_disable') or not session.get('db'):
        return True
    Binding = _binding_model(env)
    if Binding is None:
        return True
    identifier = session.sid[:STORED_SESSION_BYTES]
    try:
        if not isinstance(req, http.Request):
            with env.registry.cursor() as cr:
                return Binding._is_usable(cr, identifier, uid)
        verdict = Binding._evaluate_request(env, session, req)
    except (SessionExpiredException, werkzeug.exceptions.HTTPException):
        raise
    except Exception:
        # fail closed but never destroy the session because a query failed
        _logger.exception("session_guard: binding check failed")
        raise werkzeug.exceptions.ServiceUnavailable()

    action = verdict['action']
    if action == 'ok':
        if verdict.get('alert'):
            _alert_safely(Binding, uid, identifier, 'suspicious', verdict)
        return True
    if action == 'deny':
        req.sg_notice = True
        return False
    if action == 'revoke':
        req.sg_notice = True
        _alert_safely(Binding, uid, identifier, 'hijack', verdict)
        Binding._terminate([identifier], 'hijack')
        raise SessionExpiredException("Session revoked")
    if action == 'proof_failed':
        outcome = Binding._proof_failed(identifier, uid, verdict.get('binding_id'), verdict['proof'], verdict['obs'])
        if outcome == 'revoked':
            req.sg_notice = True
            raise SessionExpiredException("Session revoked")
        raise werkzeug.exceptions.Forbidden("Invalid session proof")
    return False


def _alert_safely(Binding, uid, identifier, reason, verdict):
    try:
        Binding.env['session_guard.alert']._record(
            uid, identifier, reason, verdict.get('score', 0), verdict['obs'],
            verdict.get('reasons', ()), verdict.get('auth_ip', ''), verdict.get('binding_id'))
    except Exception:
        _logger.exception("session_guard: could not record alert")


def _check_session_factory(original):
    @functools.wraps(original)
    def check_session(session, env, request=None):
        if not original(session, env, request):
            return False
        return _guard(session, env, request)
    return check_session


def _save_factory(original):
    @functools.wraps(original)
    def save(self, session):
        """ A tombstoned session must not be written back by a request that
        was already in flight when it was revoked. """
        if session.get('uid') and session.get('db'):
            try:
                from odoo import sql_db
                with sql_db.db_connect(session['db']).cursor() as cr:
                    cr.execute(
                        "SELECT 1 FROM session_guard_tombstone WHERE session_identifier = %s "
                        "AND expire_at > (now() at time zone 'utc')", (session.sid[:STORED_SESSION_BYTES],))
                    if cr.fetchone():
                        self.delete(session)
                        return
            except Exception:
                _logger.warning("session_guard: tombstone lookup failed", exc_info=True)
        return original(self, session)
    return save


def _rotate_factory(original):
    @functools.wraps(original)
    def rotate(self, session, env, soft=False):
        original(self, session, env, soft)
        req = http.request
        if soft or not session.uid or not isinstance(req, http.Request) or env is None:
            return
        try:
            Binding = _binding_model(env)
            if Binding is not None:
                Binding._create_protected(env.registry, session, req, env)
        except Exception:
            _logger.exception("session_guard: could not create binding after login")
    return rotate


def _authenticate_factory(original):
    @functools.wraps(original)
    def authenticate(self, env, credential):
        self.pop('sg_pop_spki', None)
        auth_info = original(self, env, credential)
        uid = self.uid or self.get('pre_uid')
        Binding = _binding_model(env)
        if Binding is None or not uid or not Binding._pop_required_for(uid):
            self.pop('sg_challenge', None)
            return auth_info
        req = http.request
        params = {}
        if req:
            params = dict(req.params or {})
            for key, header in (('sg_pop_spki', 'X-Odoo-Session-Key'), ('sg_pop_sig', 'X-Odoo-Session-Challenge')):
                params.setdefault(key, req.httprequest.headers.get(header))
        challenge = self.pop('sg_challenge', None)
        spki, sig = params.get('sg_pop_spki'), params.get('sg_pop_sig')
        if challenge and spki and sig and pop.verify(spki, pop.login_message(challenge), sig):
            self['sg_pop_spki'] = spki
            return auth_info
        self.logout(keep_db=True)
        from odoo.exceptions import AccessDenied
        raise AccessDenied("This account requires a browser that supports session proofs.")
    return authenticate


def _dispatch_factory(original):
    @functools.wraps(original)
    def _dispatch_bus_notifications(self):
        session = self._session
        if session is not None and session.uid and session.db and not session.get('_trace_disable'):
            from odoo.modules.registry import Registry
            registry = Registry(session.db)
            if 'session_guard.binding' in registry:
                with registry.cursor() as cr:
                    from odoo import api, SUPERUSER_ID
                    env = api.Environment(cr, SUPERUSER_ID, {})
                    usable = env['session_guard.binding']._is_usable(
                        cr, session.sid[:STORED_SESSION_BYTES], session.uid)
                if not usable:
                    raise SessionExpiredException()
        return original(self)
    return _dispatch_bus_notifications


def _cookie_factory(original):
    @functools.wraps(original)
    def set_cookie(self, key, value='', *args, **kwargs):
        if key == 'session_id':
            if kwargs.get('samesite') is None:
                kwargs['samesite'] = 'Lax'
            if http.request and http.request.httprequest.scheme == 'https':
                kwargs['secure'] = True
        return original(self, key, value, *args, **kwargs)
    return set_cookie


def ensure_patches():
    from odoo.addons.bus import websocket
    _wrap(security, 'check_session', _check_session_factory)
    # modules that imported the function by name
    if not getattr(websocket.check_session, _MARK, False):
        websocket.check_session = security.check_session
    _wrap(http.FilesystemSessionStore, 'save', _save_factory)
    _wrap(http.FilesystemSessionStore, 'rotate', _rotate_factory)
    _wrap(http.Session, 'authenticate', _authenticate_factory)
    _wrap(websocket.Websocket, '_dispatch_bus_notifications', _dispatch_factory)
    _wrap(http.FutureResponse, 'set_cookie', _cookie_factory)
