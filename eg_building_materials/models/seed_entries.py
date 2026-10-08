from datetime import date, timedelta

from odoo import Command, api, fields, models

# code, debit, credit
OPENING_BALANCES = [
    ('101005', 150000, 0), ('101001', 3200000, 0), ('101011', 1400000, 0),
    ('106012', 6000000, 0), ('106013', 9000000, 0), ('106015', 7500000, 0),
    ('106004', 3200000, 0), ('106002', 600000, 0), ('106003', 400000, 0),
    ('106007', 0, 200000), ('106008', 0, 200000), ('106009', 0, 1000000),
    ('106020', 0, 1500000), ('106021', 0, 1200000),
    ('301001', 0, 20000000), ('202004', 0, 4000000),
]

# monthly depreciation: expense code, accumulated code, amount
DEPRECIATION = [
    ('400103', '106020', 62500), ('400066', '106009', 26667), ('400064', '106007', 5000),
    ('400065', '106008', 8333), ('400101', '106021', 37500),
]

# key, supplier, account code, monthly amount (before VAT)
RECURRING_BILLS = [
    ('rent', 's_landlord', '400017', 45000),
    ('power', 's_power', '400018', 38000),
]

# employee, product, label, amount, days ago
EXPENSES = [
    ('khaled_ibrahim', 'expense_product_meal', 'Client lunch - Capital Gate site visit', 1450, 40),
    ('sara_mostafa', 'expense_product_communication', 'Mobile data - sales team', 600, 25),
    ('walid_farag', 'expense_product_travel_accommodation', 'Accommodation - Sharm El-Sheikh delivery trip', 3200, 18),
]

BANK_LINES = [
    # journal, days ago, label, amount, account code
    ('journal_cib', 120, 'Account maintenance fees', -350, '400051'),
    ('journal_cib', 90, 'Account maintenance fees', -350, '400051'),
    ('journal_cib', 60, 'Account maintenance fees', -350, '400051'),
    ('journal_cib', 30, 'Account maintenance fees', -350, '400051'),
    ('journal_cib', 75, 'Interest on current account', 4820, '500009'),
    ('journal_cib', 45, 'Loan interest instalment', -48500, '400072'),
    ('journal_nbe', 80, 'Bank charges - transfer fees', -420, '400051'),
    ('journal_nbe', 20, 'Bank charges - transfer fees', -380, '400051'),
]


class EgBmSeed(models.AbstractModel):
    _inherit = 'eg.bm.seed'

    @api.model
    def _seed_accounting_entries(self, company):
        today = fields.Date.context_today(self)
        year = today.year
        misc = self.env['account.journal'].search(
            [('company_id', '=', company.id), ('code', '=', 'MISC')], limit=1)
        self._seed_opening_balance(company, misc, date(year, 1, 1))
        self._seed_depreciation(company, misc, today)
        self._seed_recurring_bills(company, today)
        self._seed_bank_lines(company, today)
        self._seed_expenses(company, today)

    @api.model
    def _seed_opening_balance(self, company, misc, day):
        if self._ref('move_opening_balance'):
            return
        lines = [Command.create({'account_id': self._acc(code, company).id, 'debit': d, 'credit': c,
                                 'name': 'Opening balance'}) for code, d, c in OPENING_BALANCES]
        diff = sum(d - c for _code, d, c in OPENING_BALANCES)
        lines.append(Command.create({
            'account_id': self._acc('301002', company).id, 'name': 'Opening balance - retained earnings',
            'debit': -diff if diff < 0 else 0, 'credit': diff if diff > 0 else 0}))
        move = self.env['account.move'].create({
            'move_type': 'entry', 'journal_id': misc.id, 'date': day,
            'ref': 'Opening balances', 'line_ids': lines})
        move.action_post()
        self._ensure_xmlid('account.move', 'move_opening_balance', move)

    @api.model
    def _seed_depreciation(self, company, misc, today):
        first = today.replace(day=1)
        for month in range(1, today.month):
            key = f'move_depr_{month:02d}'
            if self._ref(key):
                continue
            end = (date(today.year, month + 1, 1) - timedelta(days=1))
            lines = []
            for exp, acc, amount in DEPRECIATION:
                lines += [Command.create({'account_id': self._acc(exp, company).id, 'debit': amount,
                                          'credit': 0, 'name': 'Monthly depreciation'}),
                          Command.create({'account_id': self._acc(acc, company).id, 'debit': 0,
                                          'credit': amount, 'name': 'Monthly depreciation'})]
            move = self.env['account.move'].create({
                'move_type': 'entry', 'journal_id': misc.id, 'date': end,
                'ref': f'Depreciation {end:%B %Y}', 'line_ids': lines})
            move.action_post()
            self._ensure_xmlid('account.move', key, move)

    @api.model
    def _seed_recurring_bills(self, company, today):
        egypt = self.env.ref('base.eg')
        self._ensure('res.partner', 's_landlord', {
            'name': '10th of Ramadan Industrial Zone Authority', 'is_company': True, 'supplier_rank': 1,
            'country_id': egypt.id, 'state_id': self.env.ref('base.state_eg_shr').id,
            'city': '10th of Ramadan City', 'vat': '310-100-200'})
        self._ensure('res.partner', 's_power', {
            'name': 'North Cairo Electricity Distribution Co.', 'is_company': True, 'supplier_rank': 1,
            'country_id': egypt.id, 'state_id': self.env.ref('base.state_eg_c').id,
            'city': 'Cairo', 'vat': '311-200-300'})
        buy_tax = self._tax('eg_standard_purchase_14', company)
        nbe = self._ref('journal_nbe')
        for month in range(1, today.month):
            bill_date = date(today.year, month, 5)
            for key, supplier, code, amount in RECURRING_BILLS:
                xid = f'bill_{key}_{month:02d}'
                if self._ref(xid):
                    continue
                bill = self.env['account.move'].create({
                    'move_type': 'in_invoice', 'partner_id': self._ref(supplier).id,
                    'invoice_date': bill_date, 'date': bill_date, 'ref': f'{key.upper()}-{today.year}-{month:02d}',
                    'invoice_line_ids': [Command.create({
                        'name': {'rent': 'Warehouse & plant rent', 'power': 'Electricity consumption'}[key]
                        + f' {bill_date:%B %Y}',
                        'account_id': self._acc(code, company).id, 'quantity': 1,
                        'price_unit': amount * (1 + month * 0.01 if key == 'power' else 1),
                        'tax_ids': [Command.set(buy_tax.ids)]})]})
                bill.action_post()
                if month < today.month - 1 or key == 'rent':
                    self._register_payment(bill, 1, nbe, bill_date + timedelta(days=10))
                self._ensure_xmlid('account.move', xid, bill)

    @api.model
    def _seed_bank_lines(self, company, today):
        StLine = self.env['account.bank.statement.line']
        for i, (jkey, ago, label, amount, code) in enumerate(BANK_LINES):
            xid = f'bankline_{i:02d}'
            if self._ref(xid):
                continue
            journal = self._ref(jkey)
            line = StLine.create({'journal_id': journal.id, 'date': today - timedelta(days=ago),
                                  'payment_ref': label, 'amount': amount})
            move = line.move_id
            _liquidity, suspense, _other = line._seek_for_lines()
            if suspense:
                move.button_draft()
                suspense.account_id = self._acc(code, company)
                move.action_post()
            self._ensure_xmlid('account.bank.statement.line', xid, line)

    @api.model
    def _seed_expenses(self, company, today):
        for i, (emp_key, prod_xid, label, amount, ago) in enumerate(EXPENSES):
            xid = f'expense_{i:02d}'
            expense = self._ref(xid, 'hr.expense')
            if not expense:
                product = self.env.ref(f'hr_expense.{prod_xid}')
                expense = self.env['hr.expense'].create({
                    'name': label, 'employee_id': self._ref(f'emp_{emp_key}').id,
                    'product_id': product.id, 'total_amount_currency': amount,
                    'date': today - timedelta(days=ago), 'payment_mode': 'own_account',
                    'company_id': company.id})
                expense.action_submit()
                expense.action_approve()
                self._ensure_xmlid('hr.expense', xid, expense)
            if not expense.account_move_id:
                self.env['hr.expense.post.wizard'].with_context(
                    active_ids=expense.ids, validate_analytic=True).create({
                        'accounting_date': today - timedelta(days=ago)}).action_post_entry()
