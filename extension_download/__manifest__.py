# -*- coding: utf-8 -*-
{
    'name': 'Extension Download',
    'version': '20.0.1.1.1',
    'summary': 'Public download page and changelog for the Odoo Connect Chrome extension',
    'author': 'CICDoo',
    'license': 'LGPL-3',
    'category': 'Website',
    'depends': ['website'],
    'data': [
        'security/ir.access.csv',
        'views/extension_release_views.xml',
        'views/res_config_settings_views.xml',
        'views/templates.xml',
        'data/release_1_0_0.xml',
        'data/release_1_1_0.xml',
        'data/release_1_1_1.xml',
    ],
    'installable': True,
}
