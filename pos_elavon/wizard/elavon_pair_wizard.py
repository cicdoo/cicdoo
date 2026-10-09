from odoo import _, fields, models
from odoo.exceptions import UserError

from ..models.elavon_request import ElavonClient, ElavonError


class ElavonPairWizard(models.TransientModel):
    _name = 'elavon.pair.wizard'
    _description = "Pair an Elavon device"

    payment_method_id = fields.Many2one('pos.payment.method', required=True, ondelete='cascade')
    pairing_code = fields.Char(required=True, help="Code shown on the PIN pad (valid for 5 minutes).")
    device_friendly_name = fields.Char(required=True, size=12, default="POS")

    def action_pair(self):
        self.ensure_one()
        code = (self.pairing_code or '').strip()
        if len(code) != 6 or not code.isalnum():
            raise UserError(_("The pairing code must have 6 alphanumeric characters."))
        try:
            body = ElavonClient(self.payment_method_id).pair_device(code, self.device_friendly_name)
        except ElavonError as e:
            raise UserError(str(e))
        device_id = (body.get('deviceIdentifiers') or {}).get('deviceId')
        if not device_id:
            raise UserError(_("Elavon did not return a device ID."))
        self.payment_method_id.sudo().write({
            'elavon_device_id': device_id,
            'elavon_device_name': self.device_friendly_name,
        })
        return {'type': 'ir.actions.act_window_close'}
