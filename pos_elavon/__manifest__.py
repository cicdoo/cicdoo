{
    'name': 'POS Elavon',
    'version': '19.0.1.0.0',
    'category': 'Sales/Point of Sale',
    'summary': 'Accept card-present payments in the POS with Elavon (Cloud Payments Interface) terminals',
    'description': """
Elavon CPI card-present payments
================================

Connects Odoo Point of Sale to Elavon PIN pads (Ingenico Lane/Link/Move running
Simplify) through the Elavon Cloud Payments Interface (CPI) REST API.

* SALE and REFUND from the POS payment screen
* CANCEL and INQUIRY recovery after timeouts, to avoid double charges
* Device pairing and HEALTHCHECK from the payment method form
""",
    'author': 'CICDoo',
    'license': 'LGPL-3',
    'depends': ['point_of_sale'],
    'external_dependencies': {'python': ['requests']},
    'data': [
        'security/ir.model.access.csv',
        'data/ir_sequence_data.xml',
        'views/pos_payment_method_views.xml',
        'views/pos_payment_views.xml',
        'views/res_config_settings_views.xml',
        'wizard/elavon_pair_wizard_views.xml',
    ],
    'assets': {
        'point_of_sale._assets_pos': [
            'pos_elavon/static/src/**/*',
        ],
    },
    'installable': True,
    'application': False,
}
