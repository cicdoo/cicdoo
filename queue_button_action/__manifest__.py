# -*- coding: utf-8 -*-
{
    'name': "Queue Button Action",
    'summary': "Queue button actions for background processing with user notification",
    'description': """
Allows specific model methods triggered via button clicks to be queued and
processed in the background by a scheduled action.

Features:
- Configure which (model, method) pairs should be queued
- Overrides /web/dataset/call_button to intercept configured methods
- Scheduled action processes the queue automatically
- Notifies users via UI (bus) notification and email when done or failed
    """,
    'author': "Barameg",
    'website': "https://www.barameg.co",
    'category': 'Technical',
    'version': '19.0.1.0.0',
    'license': 'LGPL-3',
    'depends': ['web', 'mail', 'bus'],
    'data': [
        'security/ir.model.access.csv',
        'data/ir_cron_data.xml',
        'data/mail_template_data.xml',
        'views/queue_button_action_method_views.xml',
        'views/queue_button_action_views.xml',
        'views/menu_views.xml',
    ],
    'installable': True,
    'application': False,
    'auto_install': False,
}
