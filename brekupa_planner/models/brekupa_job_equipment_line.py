from odoo import fields, models


class BrekupaJobEquipmentLine(models.Model):
    _name = 'brekupa.job.equipment.line'
    _description = 'Brekupa Job Equipment Line'
    _order = 'id'

    job_id = fields.Many2one('brekupa.job', required=True, ondelete='cascade')
    equipment_id = fields.Many2one('brekupa.equipment', required=True, string="Equipment")
    article_number = fields.Char(related='equipment_id.article_number', readonly=True)
    qty = fields.Float(default=1.0, string="Qty")
    confirmed_by_planner = fields.Boolean(string="Confirmed")
    picked = fields.Boolean(string="Picked")
