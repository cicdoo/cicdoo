{
    'name': 'Egypt - Building Materials Company',
    'version': '19.0.1.0.0',
    'category': 'Localization',
    'summary': 'Egyptian building-materials company: accounting, HR and payroll setup with sample data',
    'description': """
Sets up Delta Building Materials S.A.E. (fictitious) as an Egyptian company:
company data, EGP currency, Egyptian chart of accounts and taxes, journals,
payment terms, HR structure, leave types, holidays, employees, payroll and
trading / stock / manufacturing / POS sample data.
See README.md for the assumptions.
    """,
    'author': 'CICDoo',
    'license': 'OEEL-1',
    'depends': [
        'l10n_eg', 'account', 'sale_management', 'purchase', 'stock', 'stock_account',
        'mrp', 'point_of_sale', 'hr_expense',
        'hr', 'hr_holidays', 'hr_attendance', 'hr_payroll', 'hr_payroll_account',
        'l10n_eg_hr_payroll', 'l10n_eg_hr_payroll_account',
        'l10n_eg_reports',
    ],
    'data': [
        'data/seed_data.xml',
    ],
    'installable': True,
    'application': False,
}
