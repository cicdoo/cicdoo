from datetime import date

from odoo import api, fields, models

# product key -> (main warehouse qty, alexandria qty)
OPENING_STOCK = {
    'cem_opc425': (180, 0), 'cem_opc425_bag': (2400, 600), 'cem_325_bag': (1800, 400),
    'cem_src': (500, 150), 'cem_white': (300, 80),
    'reb_8': (35, 0), 'reb_10': (60, 12), 'reb_12': (80, 15), 'reb_16': (70, 10), 'reb_20': (50, 0),
    'steel_mesh': (400, 60), 'bind_wire': (2500, 400),
    'brick_red': (150000, 20000), 'block_20': (25000, 4000), 'block_aac': (9000, 0),
    'sand_coarse': (600, 80), 'sand_fine': (450, 60), 'gravel_1': (500, 50), 'gravel_2': (420, 40),
    'tile_cer_40': (3200, 700), 'tile_cer_wall': (2800, 500), 'tile_por_60': (1800, 400),
    'tile_por_80': (900, 200),
    'paint_plastic': (320, 90), 'paint_primer': (210, 60), 'paint_ext': (180, 40),
    'pvc_4': (900, 150), 'ppr_25': (2400, 300), 'cable_25': (120, 20), 'breaker_32': (600, 80),
    'gyp_board': (1500, 250), 'plywood_18': (400, 60), 'wood_beam': (40, 6),
    'mortar_rm': (500, 0), 'adhesive': (700, 100), 'plaster_bag': (600, 0),
}


class EgBmSeed(models.AbstractModel):
    _inherit = 'eg.bm.seed'

    @api.model
    def _seed_stock(self, company):
        env = self.env
        Warehouse = env['stock.warehouse']
        main = Warehouse.search([('company_id', '=', company.id)], order='id', limit=1)
        if main.name != 'Main Warehouse - 10th of Ramadan':
            main.write({'name': 'Main Warehouse - 10th of Ramadan', 'code': 'MAIN'})
        self._ensure_xmlid('stock.warehouse', 'wh_main', main)
        alx = self._ref('wh_alex', 'stock.warehouse')
        if not alx:
            alx = self._ensure('stock.warehouse', 'wh_alex', {
                'name': 'Alexandria Branch Warehouse', 'code': 'ALX', 'company_id': company.id,
                'reception_steps': 'one_step', 'delivery_steps': 'ship_only'})
        # extra locations in the main warehouse
        Loc = env['stock.location']
        for key, name in (('loc_cement', 'Cement Shed'), ('loc_steel', 'Steel Yard'),
                          ('loc_tiles', 'Tiles Hall'), ('loc_open', 'Open Yard (Aggregates)')):
            self._ensure('stock.location', key, {
                'name': name, 'location_id': main.lot_stock_id.id, 'usage': 'internal',
                'company_id': company.id})
        # accounting counterpart of inventory adjustments and manufacturing
        env['stock.location'].search([('usage', '=', 'inventory'), ('company_id', '=', company.id)], limit=1).with_company(company).valuation_account_id = self._acc('301003', company)
        env['stock.location'].search([('usage', '=', 'production'), ('company_id', '=', company.id)], limit=1).with_company(company).valuation_account_id = self._acc('132101', company)
        # --- opening stock -------------------------------------------------------
        if self._ref('opening_stock_done'):
            return
        Quant = env['stock.quant'].with_context(inventory_mode=True)
        placement = {'cat_cement': 'loc_cement', 'cat_steel': 'loc_steel', 'cat_tiles': 'loc_tiles',
                     'cat_aggregates': 'loc_open'}
        today = fields.Date.context_today(self)
        for key, (q_main, q_alx) in OPENING_STOCK.items():
            tmpl = self._ref(f'prod_{key}', 'product.template')
            prod = tmpl.product_variant_id
            cat_key = next((k for k in placement if self._ref(k) == tmpl.categ_id), None)
            loc_main = self._ref(placement[cat_key]) if cat_key else main.lot_stock_id
            for loc, qty, whcode in ((loc_main, q_main, 'M'), (alx.lot_stock_id, q_alx, 'A')):
                if not qty:
                    continue
                vals = {'product_id': prod.id, 'location_id': loc.id, 'inventory_quantity': qty,
                        'accounting_date': date(today.year, 1, 1)}
                if prod.tracking == 'lot':
                    lot = env['stock.lot'].create({
                        'name': 'LOT-%s-%s-%s' % (key.upper()[:10], today.strftime('%y%m'), whcode),
                        'product_id': prod.id, 'company_id': company.id})
                    vals['lot_id'] = lot.id
                Quant.create(vals)
        quants = env['stock.quant'].search([('inventory_quantity_set', '=', True)]) \
            if 'inventory_quantity_set' in env['stock.quant']._fields else env['stock.quant'].search([])
        quants.with_context(inventory_name='Opening stock', inventory_mode=True).action_apply_inventory()
        self._ensure('ir.config_parameter', 'opening_stock_done', {'key': 'eg_bm.opening_stock_done', 'value': '1'})
