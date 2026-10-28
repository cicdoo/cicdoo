from odoo import api, fields, models

UTC_NOW = "(now() at time zone 'utc')"


class SessionGuardTombstone(models.Model):
    _name = 'session_guard.tombstone'
    _description = 'Revoked session identifier'

    session_identifier = fields.Char(required=True, index=True)
    expire_at = fields.Datetime(required=True, index=True)

    _identifier_uniq = models.Constraint('UNIQUE(session_identifier)', 'One tombstone per session.')

    @api.model
    def _is_tombstoned(self, cr, identifier):
        cr.execute(
            f"SELECT 1 FROM session_guard_tombstone WHERE session_identifier = %s AND expire_at > {UTC_NOW}",
            (identifier,))
        return bool(cr.fetchone())

    @api.model
    def _gc_tombstones(self):
        self.env.cr.execute(f"DELETE FROM session_guard_tombstone WHERE expire_at < {UTC_NOW}")
