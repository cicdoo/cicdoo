from odoo import api, fields, models
from odoo.addons.base.models.res_users import check_identity
from odoo.http import STORED_SESSION_BYTES, request

UTC_NOW = "(now() at time zone 'utc')"


class ResUsers(models.Model):
    _inherit = 'res.users'

    # deliberately NOT in _get_session_token_fields: that would change every
    # session token and sign everybody out at install time
    session_guard_invalid_before = fields.Datetime(copy=False, readonly=True)

    def _current_identifier(self):
        if request and request.session and request.session.sid:
            return request.session.sid[:STORED_SESSION_BYTES]
        return None

    def _session_guard_revoke_all(self, reason='manual', keep_current=False):
        """ Revoke every session of the users in ``self``. """
        Binding = self.env['session_guard.binding'].sudo()
        current = self._current_identifier()
        self.env.cr.execute("SELECT " + UTC_NOW)
        now = self.env.cr.fetchone()[0]
        for user in self:
            user.sudo().write({'session_guard_invalid_before': now})
        identifiers = Binding._active_identifiers(self.ids)
        if keep_current and current:
            identifiers = [i for i in identifiers if i != current]
            self.env.cr.execute(
                "UPDATE session_guard_binding SET established_at = %s WHERE session_identifier = %s",
                (now, current))
        Binding._terminate(identifiers, reason)

    def _session_guard_open(self, model, name):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': name,
            'res_model': model,
            'view_mode': 'list,form',
            'domain': [('user_id', '=', self.id)],
            'context': {'search_default_to_review': 0, 'search_default_active': 0},
        }

    def action_session_guard_open_sessions(self):
        return self._session_guard_open('session_guard.binding', self.env._("Sessions"))

    def action_session_guard_open_alerts(self):
        return self._session_guard_open('session_guard.alert', self.env._("Session alerts"))

    @check_identity
    def action_session_guard_revoke_all(self):
        self.ensure_one()
        if self.id != self.env.uid and not self.env.user._is_admin():
            return False
        self._session_guard_revoke_all('manual')
        if request and self.id == self.env.uid:
            request.session.logout(keep_db=True)
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    @check_identity
    def action_session_guard_revoke_current(self):
        self.ensure_one()
        identifier = self._current_identifier()
        if identifier and self.id == self.env.uid:
            self.env['session_guard.binding'].sudo()._terminate([identifier], 'manual')
            request.session.logout(keep_db=True)
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def _action_revoke_all_devices(self):
        # keeps the current device, as upstream does
        res = super()._action_revoke_all_devices()
        self._session_guard_revoke_all('manual', keep_current=True)
        return res

    def _change_password(self, new_passwd):
        res = super()._change_password(new_passwd)
        # other sessions already die with the session token; this records it
        # and tombstones them. The current session stays.
        current = self._current_identifier() if self.id == self.env.uid else None
        Binding = self.env['session_guard.binding'].sudo()
        identifiers = [i for i in Binding._active_identifiers(self.ids) if i != current]
        Binding._terminate(identifiers, 'password')
        return res
