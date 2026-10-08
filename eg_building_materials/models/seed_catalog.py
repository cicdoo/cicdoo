from odoo import api, models

CATEGORIES = [
    ('cat_cement', 'Cement'),
    ('cat_steel', 'Steel & Rebar'),
    ('cat_bricks', 'Bricks & Blocks'),
    ('cat_aggregates', 'Sand & Aggregates'),
    ('cat_tiles', 'Ceramic & Porcelain Tiles'),
    ('cat_paints', 'Paints & Coatings'),
    ('cat_plumbing', 'Plumbing & Electrical'),
    ('cat_wood', 'Wood & Gypsum'),
]

# key, name, category, uom, sale price, cost, tracking, manufactured?, barcode suffix
PRODUCTS = [
    ('cem_opc425', 'Portland Cement CEM I 42.5N (bulk)', 'cat_cement', 'Ton', 2650, 2150, 'none', False),
    ('cem_opc425_bag', 'Portland Cement CEM I 42.5N - Bag 50 kg', 'cat_cement', 'Bag 50 kg', 135, 109, 'lot', False),
    ('cem_325_bag', 'Portland Cement CEM II 32.5R - Bag 50 kg', 'cat_cement', 'Bag 50 kg', 118, 95, 'lot', False),
    ('cem_src', 'Sulphate Resistant Cement - Bag 50 kg', 'cat_cement', 'Bag 50 kg', 148, 121, 'lot', False),
    ('cem_white', 'White Cement - Bag 25 kg', 'cat_cement', 'Bag 25 kg', 160, 120, 'none', False),
    ('reb_8', 'Steel Rebar 8 mm (B500)', 'cat_steel', 'Ton', 41500, 37800, 'none', False),
    ('reb_10', 'Steel Rebar 10 mm (B500)', 'cat_steel', 'Ton', 40800, 37200, 'none', False),
    ('reb_12', 'Steel Rebar 12 mm (B500)', 'cat_steel', 'Ton', 40500, 36900, 'none', False),
    ('reb_16', 'Steel Rebar 16 mm (B500)', 'cat_steel', 'Ton', 40300, 36700, 'none', False),
    ('reb_20', 'Steel Rebar 20 mm (B500)', 'cat_steel', 'Ton', 40300, 36700, 'none', False),
    ('steel_mesh', 'Welded Steel Mesh 6 mm 15x15 cm', 'cat_steel', 'Units', 1650, 1380, 'none', False),
    ('bind_wire', 'Steel Binding Wire', 'cat_steel', 'kg', 52, 44, 'none', False),
    ('brick_red', 'Red Clay Brick 25x12x6 cm', 'cat_bricks', 'Units', 3.2, 2.5, 'none', False),
    ('block_20', 'Hollow Concrete Block 20x20x40 cm', 'cat_bricks', 'Units', 21, 16, 'none', False),
    ('block_aac', 'Autoclaved Aerated Concrete (AAC) Block 10 cm', 'cat_bricks', 'Units', 38, 30, 'none', False),
    ('sand_coarse', 'Coarse Sand (Concrete Grade)', 'cat_aggregates', 'm³', 330, 245, 'none', False),
    ('sand_fine', 'Fine Sand (Plastering)', 'cat_aggregates', 'm³', 360, 270, 'none', False),
    ('gravel_1', 'Gravel 1 (Dolomite 10-20 mm)', 'cat_aggregates', 'm³', 520, 410, 'none', False),
    ('gravel_2', 'Gravel 2 (Dolomite 20-40 mm)', 'cat_aggregates', 'm³', 480, 380, 'none', False),
    ('tile_cer_40', 'Ceramic Floor Tile 40x40 cm - Grade 1', 'cat_tiles', 'm²', 245, 185, 'lot', False),
    ('tile_cer_wall', 'Ceramic Wall Tile 25x40 cm - Grade 1', 'cat_tiles', 'm²', 230, 172, 'lot', False),
    ('tile_por_60', 'Porcelain Tile 60x60 cm Polished', 'cat_tiles', 'm²', 520, 395, 'lot', False),
    ('tile_por_80', 'Porcelain Tile 80x80 cm Matt', 'cat_tiles', 'm²', 690, 540, 'lot', False),
    ('paint_plastic', 'Plastic Emulsion Paint White - 18 L Pail', 'cat_paints', 'Units', 1450, 1100, 'none', False),
    ('paint_primer', 'Water-based Primer - 18 L Pail', 'cat_paints', 'Units', 980, 740, 'none', False),
    ('paint_ext', 'Exterior Acrylic Paint - 9 L Pail', 'cat_paints', 'Units', 1320, 990, 'none', False),
    ('pvc_4', 'PVC Drain Pipe 4" x 6 m', 'cat_plumbing', 'Units', 340, 255, 'none', False),
    ('ppr_25', 'PPR Pipe 25 mm x 4 m (PN20)', 'cat_plumbing', 'Units', 120, 88, 'none', False),
    ('cable_25', 'Copper Cable 3x2.5 mm² - Roll 100 m', 'cat_plumbing', 'Units', 4150, 3500, 'none', False),
    ('breaker_32', 'Circuit Breaker 32 A', 'cat_plumbing', 'Units', 185, 135, 'none', False),
    ('gyp_board', 'Gypsum Board 12.5 mm (1.2 x 2.4 m)', 'cat_wood', 'Units', 215, 160, 'none', False),
    ('plywood_18', 'Plywood 18 mm (1.22 x 2.44 m)', 'cat_wood', 'Units', 1250, 980, 'none', False),
    ('wood_beam', 'Imported Wood Beams (Construction Grade)', 'cat_wood', 'm³', 21500, 17800, 'none', False),
    ('mortar_rm', 'Ready-Mix Mortar - Bag 25 kg', 'cat_cement', 'Bag 25 kg', 95, 62, 'none', True),
    ('adhesive', 'Tile Adhesive C2 - Bag 25 kg', 'cat_tiles', 'Bag 25 kg', 140, 92, 'none', True),
    ('plaster_bag', 'Gypsum Plaster - Bag 25 kg', 'cat_wood', 'Bag 25 kg', 88, 58, 'none', True),
]

SERVICES = [
    ('svc_delivery', 'Delivery to Site (Truck)', 'cat_cement', 1800, 0),
    ('svc_consult', 'Technical Consultation (per visit)', 'cat_cement', 2500, 0),
]

# key, name, tax id, registry, gov state xmlid suffix, city, street, kind, payment term key, phone
CUSTOMERS = [
    ('c_orascom', 'Nile Valley Contracting Co.', '212-345-678', 'CR 118923', 'c', 'Cairo', '45 Salah Salem Rd, Nasr City', 'b2b', 'pterm_60'),
    ('c_capital', 'Capital Gate Developments S.A.E.', '223-418-902', 'CR 340112', 'c', 'New Cairo', 'Plot 8, 5th Settlement', 'b2b', 'pterm_60'),
    ('c_alex', 'Mediterranean Builders', '234-512-770', 'CR 55831', 'alx', 'Alexandria', '12 Corniche Rd, Smouha', 'b2b', 'pterm_30'),
    ('c_delta', 'Delta Housing Projects', '245-100-364', 'CR 70245', 'dk', 'Mansoura', '3 El Gomhoria St', 'b2b', 'pterm_30'),
    ('c_sinai', 'South Sinai Resorts Construction', '256-890-143', 'CR 91177', 'sin', 'Sharm El-Sheikh', 'Hadaba, Sharm El-Sheikh', 'b2b', 'pterm_50_50'),
    ('c_giza', 'Pyramids View Real Estate', '267-309-551', 'CR 204466', 'gz', 'Giza', '27 Pyramids Rd, Giza', 'b2b', 'pterm_30'),
    ('c_fayoum', 'Fayoum Modern Contractors', '278-614-209', 'CR 18532', 'fym', 'Fayoum', '9 Hassan Radwan St', 'b2b', 'pterm_30'),
    ('c_oct', '6th of October Industrial Builders', '289-775-018', 'CR 128834', 'gz', '6th of October City', 'Industrial Zone 3', 'b2b', 'pterm_60'),
    ('c_shop_maadi', 'Maadi Home Center (Retail)', '290-221-846', 'CR 66721', 'c', 'Cairo', '80 Road 9, Maadi', 'b2b', 'pterm_30'),
    ('c_shop_tanta', 'Tanta Hardware & Paints', '301-452-993', 'CR 30871', 'gh', 'Tanta', '14 El-Geish St', 'b2b', 'pterm_30'),
    ('c_ind_ali', 'Eng. Ali Mahmoud (Private Villa)', None, None, 'c', 'Cairo', '5 Mohamed Mazhar St, Zamalek', 'b2c', None),
    ('c_ind_sherif', 'Sherif El-Masry (Home Renovation)', None, None, 'alx', 'Alexandria', '21 Gleem St', 'b2c', None),
]

SUPPLIERS = [
    ('s_cement', 'Suez Cement Factory', '301-110-555', 'CR 1202', 'suz', 'Suez', 'Ain Sokhna Industrial Zone', 'pterm_30'),
    ('s_cement2', 'Upper Egypt Cement Co.', '302-220-661', 'CR 4410', 'mn', 'Minya', 'Beni Mazar Road', 'pterm_30'),
    ('s_steel', 'Delta Steel Mills', '303-330-772', 'CR 3377', 'dk', 'Mansoura', 'Gamasa Industrial Zone', 'pterm_30'),
    ('s_steel2', 'Egyptian Iron & Steel Works', '304-440-883', 'CR 2105', 'c', 'Helwan', 'Helwan Industrial Area', 'pterm_60'),
    ('s_tiles', 'Cleopatra Ceramics S.A.E.', '305-550-994', 'CR 5920', 'suz', 'Ain Sokhna', 'Ain Sokhna Industrial Zone', 'pterm_60'),
    ('s_tiles2', 'Royal Porcelain Egypt', '306-660-105', 'CR 6733', 'shr', '10th of Ramadan City', 'Industrial Zone A2', 'pterm_30'),
    ('s_paint', 'Pyramid Paints & Chemicals', '307-770-216', 'CR 7141', 'gz', '6th of October City', 'Industrial Zone 1', 'pterm_30'),
    ('s_aggr', 'Sinai Quarries & Aggregates', '308-880-327', 'CR 8056', 'sin', 'El-Tor', 'Quarry Rd km 12', 'pterm_30'),
]


class EgBmSeed(models.AbstractModel):
    _inherit = 'eg.bm.seed'

    @api.model
    def _uom(self, name):
        return self.env['uom.uom'].search([('name', '=', name)], limit=1)

    @api.model
    def _seed_catalog(self, company):
        env = self.env
        # features used by the sample data: lots, multi-locations, units of measure
        user_group = env.ref('base.group_user')
        for g in ('stock.group_production_lot', 'stock.group_stock_multi_locations', 'uom.group_uom'):
            grp = env.ref(g, raise_if_not_found=False)
            if grp and grp not in user_group.implied_ids:
                user_group.implied_ids = [(4, grp.id)]
        # units of measure
        kg = self._uom('kg')
        UoM = env['uom.uom']
        if not self._uom('Bag 50 kg'):
            UoM.create({'name': 'Bag 50 kg', 'relative_uom_id': kg.id, 'relative_factor': 50})
        if not self._uom('Bag 25 kg'):
            UoM.create({'name': 'Bag 25 kg', 'relative_uom_id': kg.id, 'relative_factor': 25})
        if not self._uom('m³'):
            UoM.create({'name': 'm³', 'rounding': 0.001})
        # categories
        parent = self._ensure('product.category', 'cat_building', {'name': 'Building Materials'})
        account = lambda code: self._acc(code, company).id
        cats = {}
        for key, name in CATEGORIES:
            cats[key] = self._ensure('product.category', key, {
                'name': name, 'parent_id': parent.id,
                'property_cost_method': 'average', 'property_valuation': 'real_time',
                'property_stock_valuation_account_id': account('132100'),
                'property_account_income_categ_id': account('500001'),
                'property_account_expense_categ_id': account('400001'),
            })
        sale_tax = self._tax('eg_standard_sale_14', company)
        buy_tax = self._tax('eg_standard_purchase_14', company)
        for key, name, ckey, uom, price, cost, tracking, manuf in PRODUCTS:
            u = self._uom(uom)
            vals = {
                'name': name, 'categ_id': cats[ckey].id, 'type': 'consu', 'is_storable': True,
                'uom_id': u.id, 'list_price': price, 'standard_price': cost,
                'tracking': tracking, 'sale_ok': True, 'purchase_ok': not manuf,
                'taxes_id': [(6, 0, sale_tax.ids)], 'supplier_taxes_id': [(6, 0, buy_tax.ids)],
                'available_in_pos': price < 3000,
                'company_id': company.id,
                'default_code': key.upper()[:12],
            }
            if uom == 'Ton':
                vals['uom_ids'] = [(6, 0, [self._uom('kg').id])]
            elif uom == 'Bag 50 kg' and 'bulk' not in name:
                pass
            self._ensure('product.template', f'prod_{key}', vals)
        for key, name, ckey, price, cost in SERVICES:
            self._ensure('product.template', f'prod_{key}', {
                'name': name, 'categ_id': cats[ckey].id, 'type': 'service', 'list_price': price,
                'uom_id': self._uom('Units').id,
                'taxes_id': [(6, 0, sale_tax.ids)], 'company_id': company.id})
        self._seed_partners(company)

    @api.model
    def _seed_partners(self, company):
        env = self.env
        egypt = env.ref('base.eg')
        fp_b2b = self._ref('fp_b2b')
        fp_b2c = self._ref('fp_b2c')
        for key, name, vat, reg, state, city, street, kind, pt in CUSTOMERS:
            vals = {
                'name': name, 'is_company': kind == 'b2b', 'company_type': 'company' if kind == 'b2b' else 'person',
                'street': street, 'city': city, 'country_id': egypt.id,
                'state_id': env.ref(f'base.state_eg_{state}').id,
                'vat': vat, 'company_registry': reg, 'customer_rank': 1,
                'email': key[2:] + '@customer.example.com', 'phone': '+20 2 %04d %04d' % (sum(map(ord, key)) * 7 % 9000 + 1000, sum(map(ord, key)) * 13 % 9000 + 1000),
                'property_account_position_id': (fp_b2b if kind == 'b2b' else fp_b2c).id,
            }
            if pt:
                vals['property_payment_term_id'] = self._ref(pt).id
            self._ensure('res.partner', key, vals)
        for key, name, vat, reg, state, city, street, pt in SUPPLIERS:
            self._ensure('res.partner', key, {
                'name': name, 'is_company': True, 'company_type': 'company', 'street': street, 'city': city,
                'country_id': egypt.id, 'state_id': env.ref(f'base.state_eg_{state}').id,
                'vat': vat, 'company_registry': reg, 'supplier_rank': 1,
                'email': key[2:] + '@supplier.example.com',
                'property_account_position_id': fp_b2b.id,
                'property_supplier_payment_term_id': self._ref(pt).id,
            })
