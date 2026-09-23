import datetime

from odoo import api, fields, models, _
from odoo.addons.base.models.res_users import check_identity
from odoo.exceptions import AccessError


class McpApiKeyWizard(models.TransientModel):
    """Generates a 'mcp' scoped API key for the current user.

    Odoo's stock "New API Key" wizard (res.users.apikeys.description) always
    mints a scope-less key with full RPC access. A leaked MCP key must not
    grant that, so this wizard exists purely to call _generate_mcp_key()
    instead, reusing the stock res.users.apikeys.show model/view to display
    the plaintext key once.
    """
    _name = 'mcp.api.key.wizard'
    _description = 'Generate MCP API Key'

    def _selection_duration(self):
        durations = [
            ('1', "1 Day"),
            ('7', "1 Week"),
            ('30', "1 Month"),
            ('90', "3 Months"),
            ('180', "6 Months"),
            ('365', "1 Year"),
        ]
        if self.env.is_system():
            durations += [('0', "Persistent Key"), ('-1', "Custom Date")]
        else:
            max_duration = max(g.api_key_duration for g in self.env.user.groups_id) or 1.0
            durations = [d for d in durations if int(d[0]) <= max_duration] + [('-1', "Custom Date")]
        return durations

    name = fields.Char("Description", required=True)
    duration = fields.Selection(
        selection='_selection_duration', required=True,
        default=lambda self: self._selection_duration()[0][0],
    )
    expiration_date = fields.Datetime(compute='_compute_expiration_date', store=True, readonly=False)

    @api.depends('duration')
    def _compute_expiration_date(self):
        for wizard in self:
            duration = int(wizard.duration)
            wizard.expiration_date = (
                fields.Date.today() + datetime.timedelta(days=duration) if duration else None
            )

    def _check_access_make_key(self):
        if not self.env.user._is_internal():
            raise AccessError(_("Only internal users can create API keys."))

    @check_identity
    def make_key(self):
        self._check_access_make_key()
        key = self.env['res.users.apikeys']._generate_mcp_key(self.name, self.expiration_date)
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'res.users.apikeys.show',
            'name': _("MCP API Key Ready"),
            'views': [(False, 'form')],
            'target': 'new',
            'context': {'default_key': key},
        }
