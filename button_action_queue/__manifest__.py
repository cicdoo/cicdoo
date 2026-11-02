# -*- coding: utf-8 -*-
{
    'name': "Button Action Queue",
    'summary': "Queue button actions for background processing with user notification",
    'description': """
Allows specific model methods triggered via button clicks to be queued and
processed in the background by a scheduled action.

Features:
- Configure which (model, action) pairs should be queued
- Populates available model actions automatically via dir(model) on model change
- Overrides /web/dataset/call_button to intercept configured methods
- Overrides /web/action/run to intercept configured server actions
- Scheduled action processes the queue automatically
- Notifies users via UI (bus) notification and email when done or failed
    """,
    'author': "Barameg",
    'website': "https://www.barameg.co",
    'category': 'Technical',
    'version': '18.0.1.2.0',
    'license': 'LGPL-3',
    'depends': ['web', 'mail', 'bus'],
    'data': [
        'security/ir.model.access.csv',
        'security/security.xml',
        'data/system_parameters.xml',
        'data/mail_template_data.xml',
        'views/button_action_queue_views.xml',
        'views/menu_views.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'button_action_queue/static/src/queue_notification_service.js',
        ],
    },
    'installable': True,
    'application': False,
    'auto_install': False,
}
