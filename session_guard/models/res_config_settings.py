from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    session_guard_legacy_grace_hours = fields.Integer(
        string='Legacy session grace (hours)', config_parameter='session_guard.legacy_grace_hours', default=24)
    session_guard_alert_threshold = fields.Integer(
        string='Alert threshold', config_parameter='session_guard.alert_threshold', default=40)
    session_guard_revoke_threshold = fields.Integer(
        string='Revoke threshold', config_parameter='session_guard.revoke_threshold', default=80)
    session_guard_pop_group_ids = fields.Char(
        string='Proof of possession group ids', config_parameter='session_guard.pop_group_ids',
        help='Comma-separated ids of groups whose members must prove possession of a browser key. '
             'Clients that cannot sign (mobile app, raw RPC) can no longer log in.')
