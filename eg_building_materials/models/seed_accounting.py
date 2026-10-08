from odoo import api, models


class EgBmSeed(models.AbstractModel):
    _inherit = 'eg.bm.seed'

    @api.model
    def _tax(self, name, company):
        return self.env['account.chart.template'].with_company(company).ref(name)

    @api.model
    def _acc(self, code, company):
        return self.env['account.account'].with_company(company).search(
            [('code', '=', code), ('company_ids', 'in', company.id)], limit=1)

    @api.model
    def _seed_accounting(self, company):
        env = self.env
        Account = env['account.account']
        # --- additional accounts missing from the standard chart -------------------
        extra = [
            ('301001', 'Share Capital', 'equity'),
            ('301002', 'Retained Earnings', 'equity'),
            ('301003', 'Opening Stock Equity', 'equity'),
            ('132101', 'Work in Process (Production Clearing)', 'asset_current'),
            ('101011', 'NBE Bank - EGP', 'asset_cash'),
            ('202004', 'Long-term Bank Loan', 'liability_non_current'),
            ('106020', 'Accumulated Depreciation of Machines & Tools', 'asset_fixed'),
            ('106021', 'Accumulated Depreciation of Construction', 'asset_fixed'),
            ('500015', 'Sales Returns & Allowances', 'income'),
        ]
        for code, name, atype in extra:
            if not self._acc(code, company):
                self._ensure('account.account', f'account_{code}', {
                    'code': code, 'name': name, 'account_type': atype,
                    'company_ids': [(4, company.id)]})
        # --- banks ------------------------------------------------------------
        cib = self._ensure('res.bank', 'bank_cib', {
            'name': 'Commercial International Bank (CIB)', 'bic': 'CIBEEGCX',
            'city': 'Cairo', 'country': env.ref('base.eg').id})
        nbe = self._ensure('res.bank', 'bank_nbe', {
            'name': 'National Bank of Egypt (NBE)', 'bic': 'NBEGEGCX',
            'city': 'Cairo', 'country': env.ref('base.eg').id})
        pb_cib = self._ensure('res.partner.bank', 'partner_bank_cib', {
            'acc_number': 'EG380019000500000000263180002', 'bank_id': cib.id,
            'partner_id': company.partner_id.id, 'company_id': company.id})
        pb_nbe = self._ensure('res.partner.bank', 'partner_bank_nbe', {
            'acc_number': 'EG550003000100000000012345678', 'bank_id': nbe.id,
            'partner_id': company.partner_id.id, 'company_id': company.id})
        # --- journals -----------------------------------------------------------
        Journal = env['account.journal']
        bank1 = Journal.search([('company_id', '=', company.id), ('code', '=', 'BNK1')], limit=1)
        if bank1:
            bank1.write({'name': 'CIB Bank - EGP', 'code': 'CIB', 'bank_account_id': pb_cib.id})
            self._ensure_xmlid('account.journal', 'journal_cib', bank1)
        else:
            self._ref('journal_cib', 'account.journal')
        if not self._ref('journal_nbe'):
            self._ensure('account.journal', 'journal_nbe', {
                'name': 'NBE Bank - EGP', 'code': 'NBE', 'type': 'bank', 'company_id': company.id,
                'bank_account_id': pb_nbe.id,
                'default_account_id': self._acc('101011', company).id})
        if not self._ref('journal_cash'):
            self._ensure('account.journal', 'journal_cash', {
                'name': 'Cash - Main Safe', 'code': 'CSH', 'type': 'cash', 'company_id': company.id,
                'default_account_id': self._acc('101005', company).id})
        salary = Journal.search([('company_id', '=', company.id), ('code', '=', 'SLR')], limit=1)
        salary.write({'name': 'Payroll - Salaries'})
        # --- payment terms --------------------------------------------------------
        def pterm(name, key, lines):
            return self._ensure('account.payment.term', key, {
                'name': name, 'company_id': company.id,
                'line_ids': [(0, 0, l) for l in lines]})
        pterm('60 Days', 'pterm_60', [
            {'value': 'percent', 'value_amount': 100, 'delay_type': 'days_after', 'nb_days': 60}])
        pterm('30 Days Net', 'pterm_30', [
            {'value': 'percent', 'value_amount': 100, 'delay_type': 'days_after', 'nb_days': 30}])
        pterm('50% Advance, 50% on Delivery', 'pterm_50_50', [
            {'value': 'percent', 'value_amount': 50, 'delay_type': 'days_after', 'nb_days': 0},
            {'value': 'percent', 'value_amount': 50, 'delay_type': 'days_after', 'nb_days': 15}])
        # --- analytic plans ---------------------------------------------------------
        plan_sites = self._ensure('account.analytic.plan', 'plan_sites', {'name': 'Projects / Sites'})
        plan_dept = self._ensure('account.analytic.plan', 'plan_departments', {'name': 'Departments'})
        for key, name, plan in (
                ('aa_site_newcairo', 'New Cairo Residential Compound', plan_sites),
                ('aa_site_capital', 'New Administrative Capital - Tower B', plan_sites),
                ('aa_site_alex', 'Alexandria Coastal Road Project', plan_sites),
                ('aa_dept_plant', 'Production / Plant', plan_dept),
                ('aa_dept_sales', 'Sales', plan_dept),
                ('aa_dept_admin', 'Administration', plan_dept)):
            self._ensure('account.analytic.account', key, {
                'name': name, 'plan_id': plan.id, 'company_id': company.id})
        # --- fiscal positions ---------------------------------------------------------
        FP = env['account.fiscal.position']
        fp_b2b = self._ensure('account.fiscal.position', 'fp_b2b', {
            'name': 'B2B - Registered Taxpayer (VAT 14%)', 'company_id': company.id,
            'country_id': env.ref('base.eg').id, 'vat_required': True, 'auto_apply': True,
            'sequence': 5})
        self._ensure('account.fiscal.position', 'fp_b2c', {
            'name': 'B2C - Retail (VAT 14%)', 'company_id': company.id,
            'country_id': env.ref('base.eg').id, 'sequence': 6})
        fp_exempt = self._ensure('account.fiscal.position', 'fp_exempt', {
            'name': 'Exempt Sales', 'company_id': company.id, 'sequence': 7})
        for src, dest in (('eg_standard_sale_14', 'eg_exempt_sale'),
                          ('eg_standard_purchase_14', 'eg_exempt_purchase')):
            dest_tax = self._tax(dest, company)
            if fp_exempt not in dest_tax.fiscal_position_ids:
                dest_tax.write({'fiscal_position_ids': [(4, fp_exempt.id)],
                                'original_tax_ids': [(4, self._tax(src, company).id)]})
        # --- fixed assets default etc. / inventory valuation --------------------------------
        company.write({'account_stock_valuation_id': self._acc('132100', company).id})
        self._ensure_account_name('132100', 'Inventory - Building Materials', company)

    @api.model
    def _ensure_account_name(self, code, name, company):
        acc = self._acc(code, company)
        if acc and acc.name != name:
            acc.name = name

    @api.model
    def _ensure_xmlid(self, model, name, rec):
        if not self._ref(name):
            self.env['ir.model.data'].create({
                'module': 'eg_building_materials', 'name': name, 'model': model,
                'res_id': rec.id, 'noupdate': True})
