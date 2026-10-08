import logging
from datetime import timedelta

from odoo import Command, api, fields, models

_logger = logging.getLogger(__name__)

# key, supplier, days ago, [(product, qty, unit price)], paid share (1 = full, 0.5 = half, 0 = open), journal
PURCHASES = [
    ('po_01', 's_cement', 150, [('cem_opc425', 100, 2150), ('cem_325_bag', 600, 95)], 1, 'journal_cib'),
    ('po_02', 's_steel', 140, [('reb_12', 40, 36900), ('reb_16', 30, 36700)], 1, 'journal_cib'),
    ('po_03', 's_tiles', 130, [('tile_cer_40', 1500, 185), ('tile_por_60', 800, 395)], 1, 'journal_nbe'),
    ('po_04', 's_paint', 120, [('paint_plastic', 150, 1100), ('paint_primer', 100, 740)], 1, 'journal_cib'),
    ('po_05', 's_aggr', 110, [('sand_coarse', 300, 245), ('gravel_1', 250, 410)], 1, 'journal_nbe'),
    ('po_06', 's_cement2', 95, [('cem_opc425_bag', 1200, 109), ('cem_src', 200, 121)], 1, 'journal_cib'),
    ('po_07', 's_steel2', 85, [('reb_10', 30, 37200), ('reb_20', 25, 36700)], 0.5, 'journal_cib'),
    ('po_08', 's_tiles2', 70, [('tile_por_80', 400, 540), ('tile_cer_wall', 1000, 172)], 0.5, 'journal_nbe'),
    ('po_09', 's_cement', 55, [('cem_opc425_bag', 800, 109), ('cem_325_bag', 500, 95)], 1, 'journal_cib'),
    ('po_10', 's_steel', 40, [('reb_8', 20, 37800), ('reb_12', 30, 36900)], 0, None),
    ('po_11', 's_paint', 30, [('paint_ext', 100, 990), ('paint_plastic', 80, 1100)], 0.5, 'journal_nbe'),
    ('po_12', 's_aggr', 20, [('gravel_2', 200, 380), ('sand_fine', 150, 270)], 0, None),
    ('po_13', 's_tiles', 12, [('tile_cer_40', 800, 185)], 0, None),
    ('po_14', 's_cement2', 5, [('cem_opc425_bag', 600, 109)], 0, None),
]

# key, customer, days ago, lines [(product, qty, discount %)], site analytic, wht, state, paid share, journal
# state: 'quote' (draft quotation) | 'confirmed' (confirmed, not delivered) | 'delivered' | 'invoiced'
SALES = [
    ('so_01', 'c_capital', 148, [('reb_12', 12, 0), ('reb_16', 10, 0), ('cem_opc425', 40, 0)], 'aa_site_capital', True, 'invoiced', 1, 'journal_cib'),
    ('so_02', 'c_orascom', 140, [('cem_opc425_bag', 400, 0), ('block_20', 6000, 0), ('sand_coarse', 80, 0)], 'aa_site_newcairo', False, 'invoiced', 1, 'journal_cib'),
    ('so_03', 'c_alex', 132, [('tile_cer_40', 300, 0), ('tile_por_60', 150, 2)], 'aa_site_alex', False, 'invoiced', 1, 'journal_nbe'),
    ('so_04', 'c_shop_maadi', 125, [('paint_plastic', 40, 0), ('paint_primer', 30, 0), ('gyp_board', 120, 0)], None, False, 'invoiced', 1, 'journal_cib'),
    ('so_05', 'c_ind_ali', 118, [('tile_por_80', 90, 0), ('adhesive', 40, 0)], None, False, 'invoiced', 1, 'journal_cash'),
    ('so_06', 'c_giza', 110, [('brick_red', 30000, 0), ('cem_325_bag', 300, 0), ('sand_fine', 60, 0)], None, False, 'invoiced', 1, 'journal_cib'),
    ('so_07', 'c_capital', 100, [('reb_10', 15, 0), ('reb_20', 12, 0), ('gravel_1', 120, 0), ('svc_delivery', 4, 0)], 'aa_site_capital', True, 'invoiced', 1, 'journal_cib'),
    ('so_08', 'c_sinai', 92, [('tile_por_60', 300, 3), ('tile_cer_wall', 400, 0), ('svc_delivery', 2, 0)], None, False, 'invoiced', 0.5, 'journal_nbe'),
    ('so_09', 'c_delta', 85, [('cem_opc425_bag', 500, 0), ('reb_8', 8, 0), ('block_aac', 3000, 0)], None, False, 'invoiced', 1, 'journal_cib'),
    ('so_10', 'c_oct', 78, [('gyp_board', 300, 0), ('plywood_18', 60, 0), ('wood_beam', 5, 0)], None, False, 'invoiced', 1, 'journal_nbe'),
    ('so_11', 'c_shop_tanta', 70, [('paint_ext', 30, 0), ('paint_plastic', 25, 0), ('pvc_4', 100, 0), ('ppr_25', 300, 0)], None, False, 'invoiced', 1, 'journal_nbe'),
    ('so_12', 'c_fayoum', 64, [('cem_opc425_bag', 300, 0), ('mortar_rm', 150, 0), ('brick_red', 20000, 0)], None, False, 'invoiced', 1, 'journal_cib'),
    ('so_13', 'c_orascom', 58, [('cem_src', 150, 0), ('reb_16', 8, 0), ('gravel_2', 60, 0)], 'aa_site_newcairo', False, 'invoiced', 0.5, 'journal_cib'),
    ('so_14', 'c_ind_sherif', 50, [('tile_cer_40', 80, 0), ('adhesive', 30, 0), ('paint_plastic', 6, 0)], None, False, 'invoiced', 1, 'journal_cash'),
    ('so_15', 'c_capital', 45, [('reb_12', 14, 0), ('reb_16', 9, 0), ('steel_mesh', 80, 0), ('bind_wire', 400, 0)], 'aa_site_capital', True, 'invoiced', 1, 'journal_cib'),
    ('so_16', 'c_alex', 38, [('cem_325_bag', 400, 0), ('block_20', 5000, 0), ('sand_coarse', 40, 0)], 'aa_site_alex', False, 'invoiced', 0, None),
    ('so_17', 'c_giza', 33, [('tile_por_80', 120, 0), ('tile_cer_wall', 200, 0)], None, False, 'invoiced', 0, None),
    ('so_18', 'c_shop_maadi', 28, [('breaker_32', 100, 0), ('cable_25', 12, 0), ('paint_primer', 20, 0)], None, False, 'invoiced', 1, 'journal_nbe'),
    ('so_19', 'c_delta', 22, [('cem_opc425_bag', 350, 0), ('reb_10', 6, 0)], None, False, 'invoiced', 0, None),
    ('so_20', 'c_oct', 17, [('gyp_board', 150, 0), ('plaster_bag', 200, 0), ('adhesive', 80, 0)], None, False, 'invoiced', 0.5, 'journal_cib'),
    ('so_21', 'c_orascom', 11, [('cem_opc425_bag', 600, 0), ('block_aac', 2000, 0), ('svc_delivery', 3, 0)], 'aa_site_newcairo', False, 'invoiced', 0, None),
    ('so_22', 'c_sinai', 7, [('paint_ext', 40, 0), ('paint_plastic', 40, 0), ('tile_por_60', 100, 0)], None, False, 'invoiced', 0, None),
    ('so_23', 'c_capital', 4, [('reb_12', 10, 0), ('reb_20', 8, 0)], 'aa_site_capital', True, 'confirmed', 0, None),
    ('so_24', 'c_fayoum', 2, [('cem_opc425_bag', 250, 0), ('sand_fine', 30, 0)], None, False, 'quote', 0, None),
]


class EgBmSeed(models.AbstractModel):
    _inherit = 'eg.bm.seed'

    # -- helpers ---------------------------------------------------------
    @api.model
    def _prod(self, key):
        return self._ref(f'prod_{key}', 'product.template').product_variant_id

    @api.model
    def _backdate_picking(self, picking, day):
        dt = fields.Datetime.to_datetime(day) + timedelta(hours=10)
        picking.write({'date_done': dt})
        picking.move_ids.write({'date': dt})
        picking.move_line_ids.write({'date': dt})

    @api.model
    def _validate_picking(self, picking, day, lot_prefix=None):
        picking.action_confirm()
        picking.action_assign()
        for i, line in enumerate(picking.move_line_ids):
            if line.product_id.tracking == 'lot' and not line.lot_id and lot_prefix:
                line.lot_name = f'{lot_prefix}-{line.product_id.default_code[:8]}'
        for move in picking.move_ids:
            if not move.quantity:
                move.quantity = move.product_uom_qty
        picking.with_context(skip_backorder=True, skip_sms=True, skip_immediate=True).button_validate()
        self._backdate_picking(picking, day)

    @api.model
    def _register_payment(self, invoice, share, journal, day):
        if not share or not journal:
            return
        wizard = self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=invoice.ids).create({
                'payment_date': day, 'journal_id': journal.id,
                'amount': round(invoice.amount_residual * share, 2) if share < 1 else invoice.amount_residual,
            })
        wizard.action_create_payments()

    # -- main --------------------------------------------------------------
    @api.model
    def _seed_trade(self, company):
        today = fields.Date.context_today(self)
        self._seed_purchases(company, today)
        self._seed_sales(company, today)

    @api.model
    def _seed_purchases(self, company, today):
        for key, supplier, ago, lines, share, jkey in PURCHASES:
            if self._ref(key):
                continue
            day = today - timedelta(days=ago)
            po = self.env['purchase.order'].create({
                'partner_id': self._ref(supplier).id,
                'date_order': fields.Datetime.to_datetime(day) + timedelta(hours=9),
                'order_line': [Command.create({
                    'product_id': self._prod(p).id, 'product_qty': q, 'price_unit': price,
                    'tax_ids': [Command.set(self._prod(p).supplier_taxes_id.ids)],
                    'date_planned': fields.Datetime.to_datetime(day) + timedelta(days=3),
                }) for p, q, price in lines],
            })
            po.button_confirm()
            po.date_approve = fields.Datetime.to_datetime(day) + timedelta(hours=10)
            recv_day = min(day + timedelta(days=3), today)
            for picking in po.picking_ids:
                self._validate_picking(picking, recv_day, lot_prefix=f'{key.upper()}')
            po.action_create_invoice()
            bill = po.invoice_ids[:1]
            bill.write({'invoice_date': recv_day, 'date': recv_day, 'ref': f'SUP-{key[3:]}/{recv_day.year}'})
            bill.action_post()
            self._register_payment(bill, share, self._ref(jkey) if jkey else None, recv_day + timedelta(days=20))
            self._ensure_xmlid('purchase.order', key, po)

    @api.model
    def _seed_sales(self, company, today):
        wht = self._tax('eg_withholding_1_sale', company)
        for key, cust, ago, lines, site, with_wht, state, share, jkey in SALES:
            if self._ref(key):
                continue
            day = today - timedelta(days=ago)
            analytic = None
            if site:
                analytic = {str(self._ref(site).id): 100}
            so_lines = []
            for p, q, disc in lines:
                prod = self._prod(p)
                taxes = prod.taxes_id
                if with_wht and prod.type != 'service':
                    taxes |= wht
                vals = {'product_id': prod.id, 'product_uom_qty': q, 'discount': disc,
                        'tax_ids': [Command.set(taxes.ids)]}
                if analytic:
                    vals['analytic_distribution'] = analytic
                so_lines.append(Command.create(vals))
            partner = self._ref(cust)
            so = self.env['sale.order'].create({
                'partner_id': partner.id,
                'date_order': fields.Datetime.to_datetime(day) + timedelta(hours=9),
                'order_line': so_lines,
            })
            if state != 'quote':
                so.action_confirm()
                so.date_order = fields.Datetime.to_datetime(day) + timedelta(hours=9)
            if state in ('delivered', 'invoiced'):
                deliver_day = day + timedelta(days=2)
                for picking in so.picking_ids:
                    self._validate_picking(picking, deliver_day)
            if state == 'invoiced':
                inv_day = day + timedelta(days=2)
                invoice = so._create_invoices()
                invoice.write({'invoice_date': inv_day, 'date': inv_day})
                invoice.action_post()
                self._register_payment(invoice, share, self._ref(jkey) if jkey else None,
                                       min(inv_day + timedelta(days=25), today))
            self._ensure_xmlid('sale.order', key, so)
