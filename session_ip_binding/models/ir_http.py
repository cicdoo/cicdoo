import ipaddress
import logging

from odoo import http, models
from odoo.http import request

_logger = logging.getLogger(__name__)

PARAM_ENABLED = 'session_ip_binding.enabled'
PARAM_MODE = 'session_ip_binding.mode'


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
