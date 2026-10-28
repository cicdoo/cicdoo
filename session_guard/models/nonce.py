import secrets

from odoo import api, fields, models

UTC_NOW = "(now() at time zone 'utc')"
FAILURE_WINDOW = 300
FAILURE_LIMIT = 3


class SessionGuardNonce(models.Model):
    _name = 'session_guard.nonce'
    _description = 'Used proof nonce / proof failure'

    session_identifier = fields.Char(required=True, index=True)
    nonce = fields.Char(required=True)
    kind = fields.Selection([('nonce', 'Nonce'), ('failure', 'Failure')], default='nonce', required=True)

    _nonce_uniq = models.Constraint('UNIQUE(session_identifier, nonce)', 'Nonce already used.')

    @api.model
    def _consume(self, registry, identifier, nonce, kind='nonce'):
        """ Insert in an autocommit transaction (a later rollback of the
        request cannot free the nonce). Returns False on a replay. """
        with registry.cursor() as cr:
            cr.execute(f"""
                INSERT INTO session_guard_nonce (session_identifier, nonce, kind, create_date)
                VALUES (%s, %s, %s, {UTC_NOW}) ON CONFLICT DO NOTHING
            """, (identifier, nonce, kind))
            return cr.rowcount == 1

    @api.model
    def _register_failure(self, registry, identifier):
        """ Record one proof failure; returns the failures in the window. """
        self._consume(registry, identifier, secrets.token_hex(16), 'failure')
        with registry.cursor() as cr:
            cr.execute(f"""
                SELECT count(*) FROM session_guard_nonce
                 WHERE session_identifier = %s AND kind = 'failure'
                   AND create_date > {UTC_NOW} - %s * interval '1 second'
            """, (identifier, FAILURE_WINDOW))
            return cr.fetchone()[0]

    @api.model
    def _gc_nonces(self):
        self.env.cr.execute(
            f"DELETE FROM session_guard_nonce WHERE create_date < {UTC_NOW} - interval '10 minutes'")
