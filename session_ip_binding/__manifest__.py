{
    'name': "Session IP Binding",
    'summary': "Bind user sessions to the IP address they were created from",
    'author': "CICDoo",
    'category': 'Technical',
    'version': '15.0.1.0.0',
    'license': 'LGPL-3',
    'depends': ['base', 'web'],
    'data': [
        'data/ir_config_parameter.xml',
        'views/res_config_settings_views.xml',
    ],
    'installable': True,
    'application': False,
}
