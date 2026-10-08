from datetime import timedelta

from odoo import Command, api, fields, models

# finished product, components (product key, quantity)
BOMS = [
    ('bom_mortar', 'mortar_rm', [('cem_325_bag', 0.2), ('sand_fine', 0.0095)]),
    ('bom_adhesive', 'adhesive', [('cem_white', 0.4), ('sand_fine', 0.008), ('cem_325_bag', 0.05)]),
    ('bom_plaster', 'plaster_bag', [('cem_white', 0.3), ('sand_fine', 0.006)]),
]

# key, bom, quantity, days ago
ORDERS = [
    ('mo_01', 'bom_mortar', 300, 60),
    ('mo_02', 'bom_adhesive', 200, 35),
    ('mo_03', 'bom_plaster', 250, 15),
    ('mo_04', 'bom_mortar', 200, 6),
]


class EgBmSeed(models.AbstractModel):
    _inherit = 'eg.bm.seed'

    @api.model
    def _seed_mrp(self, company):
        today = fields.Date.context_today(self)
        for key, product, comps in BOMS:
            tmpl = self._ref(f'prod_{product}', 'product.template')
            bom = self._ensure('mrp.bom', key, {
                'product_tmpl_id': tmpl.id, 'product_qty': 1, 'company_id': company.id,
                'type': 'normal', 'code': f'BOM-{product.upper()}',
                'bom_line_ids': [Command.create({
                    'product_id': self._prod(c).id, 'product_qty': q}) for c, q in comps]})
            # units of measure are not interchangeable with bags: keep the BoM in the product UoM
            if bom.product_uom_id != tmpl.uom_id:
                bom.product_uom_id = tmpl.uom_id
        for key, bom_key, qty, ago in ORDERS:
            if self._ref(key):
                continue
            bom = self._ref(bom_key)
            day = fields.Datetime.to_datetime(today - timedelta(days=ago)) + timedelta(hours=8)
            mo = self.env['mrp.production'].create({
                'product_id': bom.product_tmpl_id.product_variant_id.id, 'bom_id': bom.id,
                'product_qty': qty, 'product_uom_id': bom.product_tmpl_id.uom_id.id,
                'company_id': company.id, 'date_start': day,
            })
            mo.action_confirm()
            mo.action_assign()
            mo.qty_producing = qty
            mo._set_qty_producing()
            mo.with_context(skip_consumption=True, skip_backorder=True, mo_ids_to_backorder=[]).button_mark_done()
            mo.write({'date_finished': day + timedelta(hours=6)})
            mo.move_raw_ids.write({'date': day})
            mo.move_finished_ids.write({'date': day + timedelta(hours=6)})
            self._ensure_xmlid('mrp.production', key, mo)
