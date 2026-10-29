import logging

from odoo import api, fields, models, SUPERUSER_ID
from odoo.exceptions import AccessError
from odoo.addons.base.models.res_users import check_identity

_logger = logging.getLogger(__name__)

UTC_NOW = "(now() at time zone 'utc')"
USER_CAP = 10
DB_CAP = 50

REASONS = [
    ('suspicious', 'Suspicious request'),
    ('hijack', 'Session revoked: hijack suspected'),
    ('pop_failed', 'Session revoked: proof of possession failed'),
]


class SessionGuardAlert(models.Model):
    _name = 'session_guard.alert'
    _description = 'Session Guard Alert'
    _order = 'id desc'

    user_id = fields.Many2one('res.users', required=True, index=True, ondelete='cascade', readonly=True)
    binding_id = fields.Many2one('session_guard.binding', ondelete='set null', readonly=True)
    session_identifier = fields.Char(index=True, readonly=True)
    reason = fields.Selection(REASONS, required=True, readonly=True)
    score = fields.Integer(readonly=True)
    signals = fields.Char(readonly=True)
    auth_ip = fields.Char(readonly=True)
    observed_ip = fields.Char(readonly=True)
    browser = fields.Char(readonly=True)
    platform = fields.Char(readonly=True)
    country = fields.Char(readonly=True)
    user_agent = fields.Char(readonly=True)
    mail_state = fields.Selection(
        [('pending', 'Pending'), ('queued', 'Queued'), ('suppressed', 'Suppressed')],
        default='pending', required=True, readonly=True)
    suppressed_count = fields.Integer(readonly=True)
    review_state = fields.Selection(
        [('new', 'New'), ('confirmed', 'Confirmed hijack'), ('dismissed', 'False positive')],
        default='new', required=True, index=True, readonly=True)
    reviewed_by = fields.Many2one('res.users', readonly=True)
    reviewed_at = fields.Datetime(readonly=True)
    binding_state = fields.Selection(related='binding_id.state', string='Session state')

    @api.model
    def _record(self, user_id, identifier, reason, score, obs, signals=(), auth_ip='', binding_id=None):
        """ Create (or fold into an existing) alert in its own transaction.
        Returns the new alert id, or False when it was suppressed. """
        registry = self.env.registry
        with registry.cursor() as cr:
            # Fail fast rather than hang a worker if a lock is ever contended.
            cr.execute("SET LOCAL lock_timeout = '3s'")
            # Advisory lock, not a res_users row lock: the request's own cursor
            # holds FOR KEY SHARE on that row (res_device_log FK) until commit,
            # so FOR UPDATE here would self-deadlock.
            cr.execute("SELECT pg_advisory_xact_lock(hashtext('session_guard.alert'), %s)", (user_id,))
            cr.execute(f"""
                SELECT id FROM session_guard_alert
                 WHERE user_id = %s AND session_identifier = %s AND reason = %s
                   AND create_date > {UTC_NOW} - interval '1 hour'
                 ORDER BY id DESC LIMIT 1
            """, (user_id, identifier, reason))
            row = cr.fetchone()
            if not row:
                cr.execute(f"""
                    SELECT count(*) FILTER (WHERE user_id = %s), count(*)
                      FROM session_guard_alert WHERE create_date > {UTC_NOW} - interval '1 hour'
                """, (user_id,))
                per_user, per_db = cr.fetchone()
                if per_user >= USER_CAP or per_db >= DB_CAP:
                    cr.execute(f"""
                        SELECT id FROM session_guard_alert
                         WHERE create_date > {UTC_NOW} - interval '1 hour'
                           AND (user_id = %s OR %s) ORDER BY id DESC LIMIT 1
                    """, (user_id, per_user < USER_CAP))
                    row = cr.fetchone()
            if row:
                cr.execute("UPDATE session_guard_alert SET suppressed_count = suppressed_count + 1 WHERE id = %s",
                           (row[0],))
                return False
            cr.execute(f"""
                INSERT INTO session_guard_alert
                       (user_id, binding_id, session_identifier, reason, score, signals, auth_ip,
                        observed_ip, browser, platform, country, user_agent, mail_state,
                        suppressed_count, create_date, write_date)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending', 0, {UTC_NOW}, {UTC_NOW})
                RETURNING id
            """, (user_id, binding_id, identifier, reason, score, ','.join(signals), auth_ip,
                  obs.get('ip'), obs.get('browser'), obs.get('platform'), obs.get('country'),
                  (obs.get('ua') or '')[:160]))
            alert_id = cr.fetchone()[0]
            self._notify(cr, user_id, alert_id, reason)
        return alert_id

    @api.model
    def _notify(self, cr, user_id, alert_id, reason):
        env = api.Environment(cr, SUPERUSER_ID, {})
        users = env['res.users'].browse(user_id) | env.ref('base.group_system').all_user_ids
        text = dict(REASONS)[reason]
        for user in users:
            env['bus.bus']._sendone(user.partner_id, 'simple_notification', {
                'title': env._('Session Guard'),
                'message': text,
                'type': 'warning',
                'sticky': True,
            })

    @api.model
    def _cron_dispatch_mail(self):
        """ Queue one mail.mail per pending alert; SMTP stays on the mail queue. """
        template = self.env.ref('session_guard.mail_template_alert', raise_if_not_found=False)
        alerts = self.search([('mail_state', '=', 'pending')], limit=200)
        if not template:
            return
        admins = self.env.ref('base.group_system').all_user_ids.partner_id
        for alert in alerts:
            partners = (alert.user_id.partner_id | admins).filtered('email')
            if partners:
                template.send_mail(alert.id, force_send=False,
                                   email_values={'recipient_ids': [(6, 0, partners.ids)]})
            alert.mail_state = 'queued'

    @check_identity
    def action_revoke_session(self):
        self.env['session_guard.binding'].sudo()._terminate(self.mapped('session_identifier'), 'manual')
        return True

    @check_identity
    def action_revoke_user_sessions(self):
        self.user_id.sudo()._session_guard_revoke_all('manual')
        return True

    def _check_reviewer(self):
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(self.env._("Only administrators can review session alerts."))

    def _mark_reviewed(self, state):
        self.sudo().write({
            'review_state': state,
            'reviewed_by': self.env.user.id,
            'reviewed_at': fields.Datetime.now(),
        })

    def action_dismiss(self):
        self._check_reviewer()
        self._mark_reviewed('dismissed')
        return True

    @check_identity
    def action_confirm(self):
        self._check_reviewer()
        self.env['session_guard.binding'].sudo()._terminate(self.mapped('session_identifier'), 'manual')
        self._mark_reviewed('confirmed')
        return True
