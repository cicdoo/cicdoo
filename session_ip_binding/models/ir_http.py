import copy
import ipaddress
import logging
import time

from odoo import http, models
from odoo.http import request
from odoo.service import security

_logger = logging.getLogger(__name__)

PARAM_ENABLED = 'session_ip_binding.enabled'
PARAM_MODE = 'session_ip_binding.mode'
PARAM_CONNECT_AS_TTL = 'session_ip_binding.connect_as_ttl_hours'

# Set by the CICDoo sessions script on the sessions it creates for Connect As.
# Each one is shared: every Connect As for that Odoo user receives the same sid
# until the script regenerates them, so it is never bound itself.
SHARED_MARKER = 'cicdoo_connect_as'
# Stamped on the session a shared one is exchanged for.
EXCHANGED_AT = 'cicdoo_connect_as_at'
# Keys of the shared session that are not copied into the exchanged one.
NOT_COPIED = (SHARED_MARKER, 'bound_ip', 'session_token')


def _network_key(ip, mode='exact'):
    """Return the value compared between requests: the IP itself, or its
    /24 (IPv4) / /64 (IPv6) network in ``subnet`` mode."""
    if mode != 'subnet':
        return ip
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    prefix = 24 if addr.version == 4 else 64
    return str(ipaddress.ip_network('%s/%s' % (ip, prefix), strict=False))


def _ttl_seconds(icp):
    try:
        hours = float(icp.get_param(PARAM_CONNECT_AS_TTL, '24') or 0)
    except ValueError:
        hours = 24
    return max(hours, 0) * 3600


class IrHttp(models.AbstractModel):
    _inherit = 'ir.http'

    @classmethod
    def _authenticate(cls, endpoint):
        auth = super()._authenticate(endpoint)
        if request.session.uid:
            cls._check_session_ip()
        return auth

    @classmethod
    def _check_session_ip(cls):
        icp = request.env['ir.config_parameter'].sudo()
        enabled = icp.get_param(PARAM_ENABLED, 'True')
        if (enabled or '').strip() in ('False', 'false', '0', ''):
            return
        mode = icp.get_param(PARAM_MODE, 'exact') or 'exact'
        ip = request.httprequest.remote_addr
        if not ip:
            return
        key = _network_key(ip, mode)
        session = request.session
        if session.get(SHARED_MARKER):
            cls._exchange_connect_as_session(session, key)
            return
        exchanged_at = session.get(EXCHANGED_AT)
        if exchanged_at:
            ttl = _ttl_seconds(icp)
            if ttl and time.time() - exchanged_at > ttl:
                _logger.info(
                    "Connect As session of user %s is older than %d h: logging out",
                    session.uid, ttl // 3600)
                # logout() sets rotate, so get_response deletes this session's file.
                session.logout(keep_db=True)
                raise http.SessionExpiredException("Connect As session expired")
        bound = session.get('bound_ip')
        if not bound:
            session['bound_ip'] = key
            return
        if _network_key(bound, mode) != key:
            _logger.warning(
                "Session of user %s bound to %s used from %s: logging out",
                session.uid, bound, ip)
            session.logout(keep_db=True)
            raise http.SessionExpiredException("Session bound to another IP")

    @classmethod
    def _exchange_connect_as_session(cls, shared, key):
        """Give this browser a session of its own in place of the shared one.

        The shared session is never written: other Connect As clicks for the
        same user still use it. The new session is bound to ``key`` and made
        the current one, so Root.get_response saves it and sets its cookie.
        """
        new = http.root.session_store.new()
        for k, v in shared.items():
            if k not in NOT_COPIED:
                new[k] = copy.deepcopy(v)
        new['bound_ip'] = key
        new[EXCHANGED_AT] = time.time()
        new['session_token'] = security.compute_session_token(new, request.env)
        request.httprequest.session = new
        # WebRequest.session is a lazy_property: replace the cached value too,
        # or the rest of this request (csrf_token included) keeps the shared one.
        request._get_current_object().__dict__['session'] = new
        _logger.info("Connect As session of user %s exchanged, bound to %s",
                     new.uid, key)
