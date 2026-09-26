from odoo import fields, models


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    sw_part_number = fields.Char(
        string="SolidWorks Part Number",
        help="Matching key used by SolidWorks BOM imports. Falls back to the "
             "Internal Reference (default_code) when left empty.",
    )
    sw_length = fields.Float(string="Length (mm)")
    sw_width = fields.Float(string="Width (mm)")
    sw_height = fields.Float(string="Height (mm)")
    sw_material = fields.Char(string="Material")
    sw_last_batch_id = fields.Many2one(
        'solidworks.import.batch', string="Last SolidWorks Import", readonly=True,
    )
    sw_last_import_date = fields.Datetime(string="Last SolidWorks Import Date", readonly=True)
