from odoo import fields, models


class BrekupaEquipment(models.Model):
    _name = 'brekupa.equipment'
    _description = 'Brekupa Equipment / Material'
    _order = 'name'

    name = fields.Char(required=True)
    article_number = fields.Char(string="Article Number")
    active = fields.Boolean(default=True)
