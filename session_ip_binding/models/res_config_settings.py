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
