import logging

from odoo import models
from odoo.exceptions import AccessError

_logger = logging.getLogger(__name__)


class ResUsers(models.Model):
    _inherit = 'res.users'

    def action_revoke_internal_sessions(self):
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(self.env._("Only administrators can revoke sessions."))
        users = self.filtered(lambda u: u._is_internal())
        sessions = self.env['res.session'].sudo().search([('user_id', 'in', users.ids)])
        # keep the caller's own session so the admin is not logged out
        sessions = sessions.filtered(lambda s: not s.is_current)
        count = len(sessions)
        sessions._revoke()
        _logger.info("User %s revoked %s session(s) of %s internal user(s)",
                     self.env.uid, count, len(users))
        if users:
            message = self.env._("%(sessions)s session(s) revoked for %(users)s internal user(s).",
                                 sessions=count, users=len(users))
        else:
            message = self.env._("No internal users in the selection.")
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': self.env._("Revoke sessions"),
                'message': message,
                'type': 'success' if users else 'warning',
                'sticky': False,
            },
        }
