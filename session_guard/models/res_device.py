from odoo import models
from odoo.tools import unique


class ResDevice(models.Model):
    _inherit = 'res.device'

    def _revoke(self):
        # mark and notify before upstream deletes the session files
        identifiers = list(unique(device.session_identifier for device in self))
        self.env['session_guard.binding'].sudo()._terminate(identifiers, 'device')
        return super()._revoke()
