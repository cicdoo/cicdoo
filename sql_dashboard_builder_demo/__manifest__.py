{
    'name': "SQL Dashboard Builder - Sales & Accounting Demo",
    'summary': "Demo SQL Report queries and dashboards over Sales and Accounting",
    'description': """
Ships ready-made SQL Report Builder queries and dashboards covering Sales
(quotations by state, salesperson, monthly trend) and Accounting (invoiced
totals, open invoices), so a fresh install of sql_dashboard_builder has
working examples to look at once Sales and Accounting are installed.
    """,
    'author': "Barameg",
    'category': 'Reporting',
    'version': '18.0.1.0.0',
    'license': 'LGPL-3',
    'depends': ['sql_dashboard_builder', 'sale_management', 'account'],
    'data': [
        'data/sql_dashboard_demo_data.xml',
    ],
    'installable': True,
    'auto_install': True,
    'application': False,
}
