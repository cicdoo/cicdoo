from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    session_ip_binding_enabled = fields.Boolean(
        string="Bind sessions to IP",
        config_parameter='session_ip_binding.enabled',
        default=True,
    )
    session_ip_binding_mode = fields.Selection(
        [('exact', "Exact IP"), ('subnet', "Subnet (/24 IPv4, /64 IPv6)")],
        string="Binding mode",
        config_parameter='session_ip_binding.mode',
        default='exact',
    )
    session_ip_binding_connect_as_ttl_hours = fields.Integer(
        string="Connect As session lifetime (hours)",
        config_parameter='session_ip_binding.connect_as_ttl_hours',
        default=24,
        help="A CICDoo Connect As session is logged out this many hours after "
             "it was opened, whatever its activity. 0 = no limit.",
    )
