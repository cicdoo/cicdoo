import logging

from odoo import _, api, fields, models

_logger = logging.getLogger(__name__)


class SolidworksImportLine(models.Model):
    _name = 'solidworks.import.line'
    _description = 'SolidWorks BOM Import Line'
    _order = 'sequence, id'

    batch_id = fields.Many2one('solidworks.import.batch', required=True, ondelete='cascade')
    sequence = fields.Integer(default=10)

    part_number = fields.Char(required=True)
    parent_part_number = fields.Char()
    quantity = fields.Float(default=1.0)
    uom_name = fields.Char(string="UoM")
    length = fields.Float(string="Length (mm)")
    width = fields.Float(string="Width (mm)")
    height = fields.Float(string="Height (mm)")
    weight = fields.Float(string="Weight (kg)")
    material = fields.Char()

    product_id = fields.Many2one('product.product', readonly=True)
    parent_product_id = fields.Many2one('product.product', readonly=True)

    state = fields.Selection(
        [
            ('pending', 'Pending'),
            ('matched', 'Matched'),
            ('unmatched', 'Unmatched'),
            ('applied', 'Applied'),
            ('error', 'Error'),
        ],
        default='pending', required=True,
    )
    message = fields.Char()

    # ── Matching ─────────────────────────────────────────────────────────────
    def _find_product(self, part_number):
        if not part_number:
            return self.env['product.product']
        Product = self.env['product.product']
        product = Product.search([('product_tmpl_id.sw_part_number', '=', part_number)], limit=1)
        if not product:
            product = Product.search([('default_code', '=', part_number)], limit=1)
        return product

    def _match(self):
        for line in self:
            product = line._find_product(line.part_number)
            parent_product = line._find_product(line.parent_part_number) if line.parent_part_number else self.env['product.product']

            if not product:
                line.write({
                    'state': 'unmatched',
                    'product_id': False,
                    'parent_product_id': False,
                    'message': _("No product found for part number '%s'.", line.part_number),
                })
                continue

            if line.parent_part_number and not parent_product:
                line.write({
                    'state': 'unmatched',
                    'product_id': product.id,
                    'parent_product_id': False,
                    'message': _("No product found for parent part number '%s'.", line.parent_part_number),
                })
                continue

            line.write({
                'state': 'matched',
                'product_id': product.id,
                'parent_product_id': parent_product.id if parent_product else False,
                'message': False,
            })

    # ── Apply ────────────────────────────────────────────────────────────────
    def _apply(self):
        for line in self:
            if line.state != 'matched':
                continue
            try:
                with self.env.cr.savepoint():
                    line._apply_dimensions()
                    if line.parent_product_id:
                        line._apply_bom_line()
                line.write({'state': 'applied'})
            except Exception as e:
                _logger.warning('SolidWorks import line %s failed to apply', line.id, exc_info=True)
                line.write({'state': 'error', 'message': str(e)[:255]})

    def _apply_dimensions(self):
        self.ensure_one()
        template = self.product_id.product_tmpl_id
        vals = {
            'sw_last_batch_id': self.batch_id.id,
            'sw_last_import_date': fields.Datetime.now(),
        }
        if self.length:
            vals['sw_length'] = self.length
        if self.width:
            vals['sw_width'] = self.width
        if self.height:
            vals['sw_height'] = self.height
        if self.weight:
            vals['weight'] = self.weight
        if self.material:
            vals['sw_material'] = self.material
        template.write(vals)

    def _find_uom(self):
        self.ensure_one()
        if self.uom_name:
            uom = self.env['uom.uom'].search([('name', '=', self.uom_name)], limit=1)
            if uom:
                return uom
        return self.product_id.uom_id

    def _apply_bom_line(self):
        self.ensure_one()
        Bom = self.env['mrp.bom']
        parent_template = self.parent_product_id.product_tmpl_id
        bom = Bom.search([
            ('product_tmpl_id', '=', parent_template.id),
            ('type', '=', 'normal'),
        ], limit=1)
        if not bom:
            bom = Bom.create({
                'product_tmpl_id': parent_template.id,
                'type': 'normal',
            })

        bom_line = bom.bom_line_ids.filtered(lambda l: l.product_id == self.product_id)
        uom = self._find_uom()
        if bom_line:
            bom_line[0].write({
                'product_qty': self.quantity or 1.0,
                'product_uom_id': uom.id,
            })
        else:
            self.env['mrp.bom.line'].create({
                'bom_id': bom.id,
                'product_id': self.product_id.id,
                'product_qty': self.quantity or 1.0,
                'product_uom_id': uom.id,
            })
