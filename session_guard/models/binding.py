import hashlib
import ipaddress
import logging
import random
import time

from odoo import api, fields, models, SUPERUSER_ID
from odoo.http import STORED_SESSION_BYTES, GeoIP, SessionExpiredException, get_session_max_inactivity, root

from odoo.addons.base.models.res_users import check_identity

from .. import pop

try:
    from odoo.service.model import PG_CONCURRENCY_EXCEPTIONS_TO_RETRY
except ImportError:  # pragma: no cover
    import psycopg2.errors
    PG_CONCURRENCY_EXCEPTIONS_TO_RETRY = (psycopg2.errors.SerializationFailure, psycopg2.errors.DeadlockDetected)

EVALUATE_ATTEMPTS = 5

_logger = logging.getLogger(__name__)

UTC_NOW = "(now() at time zone 'utc')"

# risk weights
W_BROWSER = 40
W_PLATFORM = 40
W_UA = 10
W_NETWORK = 25
W_COUNTRY = 30
W_COUNTRY_RECENT = 50      # previous good request < 2 h ago
W_COUNTRY_IMPOSSIBLE = 80  # previous good request < 15 min ago
W_ADMIN = 15
T_RECENT = 2 * 3600
T_IMPOSSIBLE = 15 * 60

PARAM_DEFAULTS = {
    'session_guard.legacy_grace_hours': '24',
    'session_guard.alert_threshold': '40',
    'session_guard.revoke_threshold': '80',
    'session_guard.pop_group_ids': '',
}
PROOF_TOLERANCE_MS = 120 * 1000


def subnet_of(ip):
    """ /24 for IPv4, /64 for IPv6, '' when the address is unusable. """
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ''
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    prefix = 24 if addr.version == 4 else 64
    return str(ipaddress.ip_network(f'{addr}/{prefix}', strict=False))


def _parse_ip(value):
    try:
        return ipaddress.ip_address((value or '').strip())
    except ValueError:
        return None


def client_ip(httprequest):
    """ The visitor's address. Forwarded headers are consulted only when the
    direct peer is a private/loopback/link-local address (our own proxy), so a
    public client can never spoof its IP. """
    peer = httprequest.remote_addr or ''
    peer_addr = _parse_ip(peer)
    if peer_addr is None or not peer_addr.is_private:
        return peer
    headers = httprequest.headers
    for part in reversed((headers.get('X-Forwarded-For') or '').split(',')):
        addr = _parse_ip(part)
        if addr is not None and not addr.is_private:
            return str(addr)
    for name in ('X-Real-IP', 'CF-Connecting-IP'):
        addr = _parse_ip(headers.get(name))
        if addr is not None and not addr.is_private:
            return str(addr)
    return peer


_INTERNAL_NETS = [ipaddress.ip_network(n) for n in (
    '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '127.0.0.0/8', '169.254.0.0/16',
    'fc00::/7', 'fe80::/10', '::1/128')]


def _is_private_subnet(subnet):
    """ Internal (proxy) networks only; documentation ranges do not count. """
    try:
        net = ipaddress.ip_network(subnet, strict=False)
    except ValueError:
        return False
    return any(net.version == n.version and net.subnet_of(n) for n in _INTERNAL_NETS)


def observe(httprequest):
    """ The risk-relevant attributes of an HTTP request. """
    agent = httprequest.user_agent
    ip = client_ip(httprequest)
    return {
        'browser': (agent.browser or '').casefold(),
        'platform': (agent.platform or '').casefold(),
        'ua_hash': hashlib.sha256((agent.string or '').encode()).hexdigest()[:32],
        'ua': (agent.string or '')[:160],
        'ip': ip,
        'subnet': subnet_of(ip),
        'country': (GeoIP(ip).get('country_code') or '') if ip else '',
    }


class SessionGuardBinding(models.Model):
    _name = 'session_guard.binding'
    _description = 'Session Binding'
    _order = 'last_seen desc, id desc'

    session_identifier = fields.Char(required=True, index=True, readonly=True)
    user_id = fields.Many2one('res.users', required=True, index=True, ondelete='cascade', readonly=True)
    state = fields.Selection([
        ('legacy', 'Legacy'), ('pending', 'Re-login required'),
        ('protected', 'Protected'), ('revoked', 'Revoked'),
    ], required=True, default='legacy', index=True, readonly=True)
    established_at = fields.Datetime(required=True, readonly=True)
    last_seen = fields.Datetime(readonly=True)
    expire_at = fields.Datetime(index=True, readonly=True)
    revoked_at = fields.Datetime(readonly=True)
    auth_ip = fields.Char(readonly=True)
    auth_subnet = fields.Char(readonly=True)
    auth_browser = fields.Char(readonly=True)
    auth_platform = fields.Char(readonly=True)
    auth_ua_hash = fields.Char(readonly=True)
    auth_country = fields.Char(readonly=True)
    last_ip = fields.Char(readonly=True)
    last_country = fields.Char(readonly=True)
    pop_state = fields.Selection([('none', 'None'), ('enrolled', 'Enrolled')], default='none', readonly=True)
    pop_spki = fields.Text(readonly=True)
    alert_ids = fields.One2many('session_guard.alert', 'binding_id')
    alert_count = fields.Integer(compute='_compute_alert_count')

    _identifier_uniq = models.Constraint('UNIQUE(session_identifier)', 'One binding per session.')

    # ------------------------------------------------------------------
    # settings
    # ------------------------------------------------------------------
    @api.model
    def _param(self, name, cast=int):
        key = 'session_guard.' + name
        value = self.env['ir.config_parameter'].sudo().get_param(key, PARAM_DEFAULTS.get(key, ''))
        try:
            return cast(value)
        except (TypeError, ValueError):
            return cast(PARAM_DEFAULTS[key]) if PARAM_DEFAULTS.get(key) else cast(0)

    @api.model
    def _pop_group_ids(self):
        return {int(x) for x in (self._param('pop_group_ids', str) or '').split(',') if x.strip().isdigit()}

    @api.model
    def _pop_required_for(self, uid):
        groups = self._pop_group_ids()
        if not groups or not uid:
            return False
        return bool(groups & set(self.env['res.users'].sudo().browse(uid).all_group_ids.ids))

    # ------------------------------------------------------------------
    # scoring
    # ------------------------------------------------------------------
    @api.model
    def _score_observation(self, base, obs, seen_age=None, admin_unsafe=False):
        """ Pure function. ``base`` / ``obs`` are dicts with browser,
        platform, ua_hash, subnet, country. ``seen_age`` is the number of
        seconds since the last allowed request. Returns (score, reasons). """
        score, reasons = 0, []
        browser_changed = base['browser'] != obs['browser']
        platform_changed = base['platform'] != obs['platform']
        if browser_changed:
            score += W_BROWSER
            reasons.append('browser')
        if platform_changed:
            score += W_PLATFORM
            reasons.append('platform')
        if not browser_changed and not platform_changed and base['ua_hash'] != obs['ua_hash']:
            score += W_UA
            reasons.append('ua')
        # bindings made before client_ip() hold the proxy's private subnet: no signal
        subnet_changed = bool(base['subnet'] and obs['subnet'] and base['subnet'] != obs['subnet']
                              and not _is_private_subnet(base['subnet']))
        if subnet_changed:
            score += W_NETWORK
            reasons.append('network')
        if base['country'] and obs['country'] and base['country'] != obs['country']:
            if seen_age is not None and seen_age < T_IMPOSSIBLE:
                score += W_COUNTRY_IMPOSSIBLE
            elif seen_age is not None and seen_age < T_RECENT:
                score += W_COUNTRY_RECENT
            else:
                score += W_COUNTRY
            reasons.append('country')
        if admin_unsafe and subnet_changed:
            score += W_ADMIN
            reasons.append('admin')
        return score, reasons

    # ------------------------------------------------------------------
    # state reads (no lock; used by websockets and read-only paths)
    # ------------------------------------------------------------------
    @api.model
    def _read_state(self, cr, identifier, uid):
        """ -> (state or None, tombstoned). Raises on database errors. """
        cr.execute(f"""
            SELECT b.state,
                   (u.session_guard_invalid_before IS NOT NULL
                    AND b.established_at < u.session_guard_invalid_before),
                   EXISTS (SELECT 1 FROM session_guard_tombstone t
                            WHERE t.session_identifier = b.session_identifier
                              AND t.expire_at > {UTC_NOW})
              FROM session_guard_binding b JOIN res_users u ON u.id = %s
             WHERE b.session_identifier = %s
        """, (uid, identifier))
        row = cr.fetchone()
        if not row:
            cr.execute(
                f"SELECT 1 FROM session_guard_tombstone WHERE session_identifier = %s AND expire_at > {UTC_NOW}",
                (identifier,))
            return (None, bool(cr.fetchone()))
        state, invalid, tomb = row
        if invalid:
            state = 'revoked'
        return (state, tomb)

    @api.model
    def _is_usable(self, cr, identifier, uid):
        state, tomb = self._read_state(cr, identifier, uid)
        return not tomb and state not in ('revoked', 'pending')

    # ------------------------------------------------------------------
    # request evaluation
    # ------------------------------------------------------------------
    @api.model
    def _evaluate_request(self, env, session, request):
        """ Decide about one authenticated HTTP request.

        Runs in its own short transaction so that the verdict is committed
        independently from the request transaction. Returns a dict with
        ``action`` in ``ok``, ``deny`` (log the session out), ``revoke``
        (just revoked, expire the session) or ``refuse`` (HTTP 403).
        """
        uid = session.uid
        identifier = session.sid[:STORED_SESSION_BYTES]
        registry = env.registry
        grace = self._param('legacy_grace_hours')
        alert_threshold = self._param('alert_threshold')
        revoke_threshold = self._param('revoke_threshold')
        pop_required = self._pop_required_for(uid)
        httprequest = request.httprequest
        obs = observe(httprequest)
        path = httprequest.path
        unsafe = httprequest.method not in ('GET', 'HEAD', 'OPTIONS')
        admin_unsafe = False
        if unsafe and (path.startswith('/web') or path.startswith('/odoo')):
            admin_unsafe = env['res.users'].sudo().browse(uid).has_group('base.group_erp_manager') or \
                env['res.users'].sudo().browse(uid).has_group('base.group_system')
        inactivity = get_session_max_inactivity(env)

        # the binding row lock can lose a race against a parallel request of
        # the same session; retry on a fresh cursor (fresh snapshot)
        for attempt in range(EVALUATE_ATTEMPTS):
            try:
                return self._evaluate_request_locked(
                    env, identifier, uid, obs, httprequest, grace, alert_threshold,
                    revoke_threshold, pop_required, admin_unsafe, inactivity)
            except PG_CONCURRENCY_EXCEPTIONS_TO_RETRY:
                if attempt == EVALUATE_ATTEMPTS - 1:
                    raise
                _logger.info("session_guard: binding lock conflict, retry %s", attempt + 1)
                time.sleep(random.uniform(0.01, 0.05) * (attempt + 1))

    @api.model
    def _evaluate_request_locked(self, env, identifier, uid, obs, httprequest, grace, alert_threshold,
                                 revoke_threshold, pop_required, admin_unsafe, inactivity):
        registry = env.registry
        verdict = {'action': 'ok', 'obs': obs}
        with registry.cursor() as cr:
            cr.execute(f"""
                SELECT b.id, b.state, b.established_at < {UTC_NOW} - %s * interval '1 hour',
                       u.session_guard_invalid_before IS NOT NULL
                         AND b.established_at < u.session_guard_invalid_before,
                       b.auth_browser, b.auth_platform, b.auth_ua_hash, b.auth_subnet, b.auth_country,
                       extract(epoch FROM {UTC_NOW} - coalesce(b.last_seen, b.established_at)),
                       b.pop_state, b.pop_spki, b.auth_ip,
                       EXISTS (SELECT 1 FROM session_guard_tombstone t
                                WHERE t.session_identifier = b.session_identifier
                                  AND t.expire_at > {UTC_NOW})
                  FROM session_guard_binding b JOIN res_users u ON u.id = %s
                 WHERE b.session_identifier = %s
                   FOR UPDATE OF b
            """, (grace, uid, identifier))
            row = cr.fetchone()
            if row is None:
                cr.execute(f"""
                    SELECT EXISTS (SELECT 1 FROM session_guard_tombstone
                                    WHERE session_identifier = %s AND expire_at > {UTC_NOW})
                """, (identifier,))
                if cr.fetchone()[0]:
                    return {'action': 'deny', 'state': 'revoked'}
                # a session that predates the module (or lost its row)
                cr.execute(f"""
                    INSERT INTO session_guard_binding
                           (session_identifier, user_id, state, established_at, last_seen,
                            expire_at, create_date, write_date)
                    VALUES (%s, %s, 'legacy', {UTC_NOW}, {UTC_NOW},
                            {UTC_NOW} + %s * interval '1 second', {UTC_NOW}, {UTC_NOW})
                    ON CONFLICT (session_identifier) DO NOTHING
                """, (identifier, uid, inactivity))
                return verdict
            (bid, state, grace_over, invalid, a_browser, a_platform, a_ua, a_subnet, a_country,
             seen_age, pop_state, pop_spki, auth_ip, tomb) = row
            verdict['binding_id'] = bid
            if tomb or invalid or state == 'revoked':
                if state != 'revoked':
                    cr.execute(f"UPDATE session_guard_binding SET state='revoked', revoked_at={UTC_NOW}, "
                               "write_date=now() at time zone 'utc' WHERE id=%s", (bid,))
                return {'action': 'deny', 'state': 'revoked'}
            if state == 'pending':
                return {'action': 'deny', 'state': 'pending'}
            if state == 'legacy':
                if grace_over or pop_required:
                    cr.execute(f"UPDATE session_guard_binding SET state='pending', write_date={UTC_NOW} "
                               "WHERE id=%s", (bid,))
                    return {'action': 'deny', 'state': 'pending'}
                self._touch(cr, bid, obs, inactivity)
                return verdict
            # protected
            if pop_required and pop_state != 'enrolled':
                cr.execute(f"UPDATE session_guard_binding SET state='pending', write_date={UTC_NOW} "
                           "WHERE id=%s", (bid,))
                return {'action': 'deny', 'state': 'pending'}
            base = {'browser': a_browser or '', 'platform': a_platform or '', 'ua_hash': a_ua or '',
                    'subnet': a_subnet or '', 'country': a_country or ''}
            score, reasons = self._score_observation(base, obs, seen_age, admin_unsafe)
            verdict.update(score=score, reasons=reasons, auth_ip=auth_ip or '')
            if score >= revoke_threshold:
                cr.execute(f"UPDATE session_guard_binding SET state='revoked', revoked_at={UTC_NOW}, "
                           "write_date=now() at time zone 'utc' WHERE id=%s", (bid,))
                verdict['action'] = 'revoke'
                return verdict
            if score >= alert_threshold:
                verdict['alert'] = True
            if pop_state == 'enrolled':
                proof = self._check_proof(registry, identifier, pop_spki, httprequest, cr)
                if proof != 'ok':
                    verdict['proof'] = proof
                    verdict['action'] = 'proof_failed'
                    return verdict
            self._touch(cr, bid, obs, inactivity)
        return verdict

    @api.model
    def _touch(self, cr, bid, obs, inactivity):
        cr.execute(f"""
            UPDATE session_guard_binding
               SET last_seen = {UTC_NOW}, last_ip = %s, last_country = %s,
                   expire_at = {UTC_NOW} + %s * interval '1 second'
             WHERE id = %s
               AND (last_seen IS NULL OR last_seen < {UTC_NOW} - interval '5 seconds'
                    OR last_ip IS DISTINCT FROM %s OR last_country IS DISTINCT FROM %s)
        """, (obs['ip'], obs['country'], inactivity, bid, obs['ip'], obs['country']))

    @api.model
    def _check_proof(self, registry, identifier, spki, httprequest, cr=None, method=None, target=None, body=None,
                     header=None):
        """ -> 'ok', 'missing', 'bad', 'replay' or 'clock'. Safe methods are
        exempt. ``cr`` is the cursor holding the binding lock, used only for
        the database clock. """
        method = method or httprequest.method
        if method in ('GET', 'HEAD', 'OPTIONS'):
            return 'ok'
        if header is None and httprequest is not None:
            header = httprequest.headers.get(pop.HEADER)
            if not header and (httprequest.mimetype or '') in ('application/x-www-form-urlencoded',
                                                                'multipart/form-data'):
                header = httprequest.form.get('session_guard_proof')
        parsed = pop.parse_header(header)
        if not parsed:
            return 'missing'
        ts_ms, nonce, sig = parsed
        if target is None:
            target = httprequest.full_path.rstrip('?')
        if body is None:
            ctype = (httprequest.mimetype or '')
            if ctype in ('application/x-www-form-urlencoded', 'multipart/form-data'):
                body = b''
            else:
                body = httprequest.get_data(cache=True)
        if not pop.verify(spki, pop.canonical(identifier, nonce, ts_ms, method, target, body), sig):
            return 'bad'
        with registry.cursor() as clock_cr:
            clock_cr.execute("SELECT extract(epoch FROM now()) * 1000")
            now_ms = float(clock_cr.fetchone()[0])
        if abs(now_ms - ts_ms) > PROOF_TOLERANCE_MS:
            return 'clock'
        if not self.env['session_guard.nonce']._consume(registry, identifier, nonce):
            return 'replay'
        return 'ok'

    # ------------------------------------------------------------------
    # creation after login
    # ------------------------------------------------------------------
    @api.model
    def _create_protected(self, registry, session, request, env):
        """ Called after the hard rotation that follows a login. """
        if not session.uid or session.get('_trace_disable'):
            return
        identifier = session.sid[:STORED_SESSION_BYTES]
        obs = observe(request.httprequest)
        spki = session.pop('sg_pop_spki', None)
        inactivity = get_session_max_inactivity(env)
        with registry.cursor() as cr:
            cr.execute(f"""
                INSERT INTO session_guard_binding
                       (session_identifier, user_id, state, established_at, last_seen, expire_at,
                        auth_ip, auth_subnet, auth_browser, auth_platform, auth_ua_hash, auth_country,
                        last_ip, last_country, pop_state, pop_spki, create_date, write_date)
                VALUES (%s, %s, 'protected', {UTC_NOW}, {UTC_NOW}, {UTC_NOW} + %s * interval '1 second',
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, {UTC_NOW}, {UTC_NOW})
                ON CONFLICT (session_identifier) DO NOTHING
            """, (identifier, session.uid, inactivity, obs['ip'], obs['subnet'], obs['browser'],
                  obs['platform'], obs['ua_hash'], obs['country'], obs['ip'], obs['country'],
                  'enrolled' if spki else 'none', spki))

    # ------------------------------------------------------------------
    # termination
    # ------------------------------------------------------------------
    @api.model
    def _terminate(self, identifiers, reason='manual', include_bus=True):
        """ Revoke sessions. Idempotent. Order matters: the row and the
        tombstone are committed while the files still exist, the bus
        notification then wakes the sockets (which can still load a uid),
        and only then are the files deleted. """
        identifiers = [i for i in dict.fromkeys(identifiers) if i]
        if not identifiers:
            return
        registry = self.env.registry
        inactivity = get_session_max_inactivity(self.env)
        partners = set()
        with registry.cursor() as cr:
            for identifier in identifiers:
                cr.execute(f"""
                    UPDATE session_guard_binding
                       SET state = 'revoked', revoked_at = coalesce(revoked_at, {UTC_NOW}),
                           write_date = {UTC_NOW}
                     WHERE session_identifier = %s
                 RETURNING user_id
                """, (identifier,))
                for (user_id,) in cr.fetchall():
                    partners.add(user_id)
                cr.execute(f"""
                    INSERT INTO session_guard_tombstone (session_identifier, expire_at, create_date)
                    VALUES (%s, {UTC_NOW} + %s * interval '1 second', {UTC_NOW})
                    ON CONFLICT (session_identifier)
                    DO UPDATE SET expire_at = EXCLUDED.expire_at
                """, (identifier, inactivity))
        if include_bus and partners:
            with registry.cursor() as cr:
                env = api.Environment(cr, SUPERUSER_ID, {})
                for user in env['res.users'].browse(partners).exists():
                    env['bus.bus']._sendone(user.partner_id, 'session_guard/revoked', {'reason': reason})
        root.session_store.delete_from_identifiers(identifiers)
        self.env['res.device.log'].sudo().search([('session_identifier', 'in', identifiers)]).write({'revoked': True})
        # the revoking request must not be rolled back by its own revoke
        from odoo.http import request
        if request and request.session and request.session.sid[:STORED_SESSION_BYTES] in identifiers:
            request.sg_self_revoked = True
        _logger.info("session_guard: %d session(s) revoked (%s)", len(identifiers), reason)

    @api.model
    def _active_identifiers(self, user_ids):
        self.env.cr.execute(
            "SELECT session_identifier FROM session_guard_binding "
            "WHERE user_id IN %s AND state != 'revoked'", (tuple(user_ids) or (0,),))
        return [r[0] for r in self.env.cr.fetchall()]

    def _compute_alert_count(self):
        groups = self.env['session_guard.alert'].sudo()._read_group(
            [('binding_id', 'in', self.ids)], ['binding_id'], ['__count'])
        counts = {binding.id: count for binding, count in groups}
        for binding in self:
            binding.alert_count = counts.get(binding.id, 0)

    def action_open_alerts(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._("Session alerts"),
            'res_model': 'session_guard.alert',
            'view_mode': 'list,form',
            'domain': [('binding_id', '=', self.id)],
            'context': {'search_default_to_review': 0},
        }

    @check_identity
    def action_revoke_session(self):
        self._terminate(self.mapped('session_identifier'), 'manual')
        return True

    @check_identity
    def action_revoke_user_sessions(self):
        self.user_id.sudo()._session_guard_revoke_all('manual')
        return True

    # ------------------------------------------------------------------
    # login challenge / proof at login
    # ------------------------------------------------------------------
    @api.model
    def get_login_challenge(self):
        """ One-time challenge for the login form; empty when proof of
        possession is not configured. """
        from odoo.http import request
        import secrets
        if not request or not self._pop_group_ids():
            return ''
        challenge = secrets.token_hex(16)
        request.session['sg_challenge'] = challenge
        return challenge

    # ------------------------------------------------------------------
    # maintenance
    # ------------------------------------------------------------------
    @api.model
    def _cron_maintenance(self):
        grace = self._param('legacy_grace_hours')
        cr = self.env.cr
        cr.execute(f"""
            UPDATE session_guard_binding SET state = 'pending', write_date = {UTC_NOW}
             WHERE state = 'legacy' AND established_at < {UTC_NOW} - %s * interval '1 hour'
        """, (grace,))
        cr.execute(f"DELETE FROM session_guard_binding WHERE expire_at < {UTC_NOW}")
        self.env['session_guard.nonce']._gc_nonces()
        self.env['session_guard.tombstone']._gc_tombstones()

    @api.model
    def _proof_failed(self, identifier, uid, binding_id, result, obs):
        """ Count a failed proof (clock misses are not failures). Revokes on
        the third failure in five minutes. -> 'revoked', 'clock' or 'refused'. """
        if result == 'clock':
            return 'clock'
        registry = self.env.registry
        count = self.env['session_guard.nonce']._register_failure(registry, identifier)
        if count >= 3:
            self.env['session_guard.alert']._record(
                uid, identifier, 'pop_failed', 100, obs, ('proof',), binding_id=binding_id)
            self._terminate([identifier], 'pop_failed')
            return 'revoked'
        return 'refused'
