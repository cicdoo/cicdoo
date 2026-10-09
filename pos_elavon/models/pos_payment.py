from odoo import fields, models


class PosPayment(models.Model):
    _inherit = 'pos.payment'

    elavon_reference = fields.Char(string="Elavon Reference", copy=False, readonly=True,
        help="Reference number (1-8 digits) of the CPI transaction.")
    elavon_trans_id = fields.Char(string="Elavon Transaction ID", copy=False, readonly=True)
    elavon_message_id = fields.Char(string="Elavon Message ID", copy=False, readonly=True)
    elavon_return_compliance_data = fields.Char(string="Elavon Return Compliance Data", copy=False, readonly=True,
        help="Credential-on-file data of the original response; required to refund Mastercard cards.")
